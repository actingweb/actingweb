"""Version history for properties, attributes and list elements (4.1).

An application keeps explicit snapshots of an item, lists and reads them, and
writes one back with the item's own write. Nothing here is automatic: a
version exists because the application took it. Versioning is off unless
``ActingWebApp.with_versioning()`` is called.

Storage: every version of an actor lives in the hidden partition
``{actor_id}$ver`` of the properties table, for attributes too. No listing,
HTTP answer, peer answer, diff or reverse lookup reads that partition. Per
item there is one marker row naming the item and its newest version; per
version one head row (timestamp, metadata, position, bytes, digests and,
up to 4 KB, the content) and, for larger content, body rows of 350,000
bytes each::

    vn/<scope>                 marker
    v/<scope>/h/<id>           head
    v/<scope>/c/<id>/<nnnn>    content body
    v/f/floor                  the actor's floor (4.2): every take mints above it

``<scope>`` is ``p/<name>``, ``l/<key>``, ``b/<bucket>/a/<name>`` or
``b/<bucket>/e/<key>``. A name part has ``%``, ``/`` and ``~`` escaped; a part
whose escaped form is over 240 bytes is ``~`` plus the SHA-256 of the name.

The store uses the property backend's ``set``, ``get``, ``get_range``,
``get_last_in_range``, ``get_range_page`` (4.1, bounded listings),
``batch_delete`` and the three conditional writes. The marker is an index kept in step with the heads by
conditional writes only; a lost compare is tried five times, with a pause of
at most 25 ms, and ``all()`` and the next take repair a marker that lags.

See ``docs/guides/version-history.rst``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from . import pacing
from .constants import LIBRARY_BUCKET_PREFIXES
from .db.exceptions import DbContention, DbError
from .property_list_span import (
    GEN_RE,
    gen_age_seconds,
    join_parts,
    new_gen,
    split_parts,
    value_digest,
)

if TYPE_CHECKING:
    from .interface.property_store import PropertyStore as InterfacePropertyStore

logger = logging.getLogger(__name__)

__all__ = [
    "CURRENT",
    "ElementVersions",
    "ItemVersions",
    "NotVersionable",
    "NothingToVersion",
    "Version",
    "VersionInfo",
    "VersionHeadsUnreadable",
    "VersionKeyExists",
    "NewestVersion",
    "VersionNotFound",
    "VersionRenamePending",
    "VersionStore",
    "VersionTooLarge",
    "VersionedItem",
    "VersioningError",
    "VersioningNotConfigured",
    "content_digest",
    "ver_partition",
]

# --- Constants ----------------------------------------------------------------

VER_SUFFIX = "$ver"
HEAD_FORMAT = 1
# Content up to this many bytes (its JSON text, UTF-8) is kept in the head.
INLINE_MAX_BYTES = 4096
# Body rows no head names are swept by remove_all() and rename() only once
# their id is this old: a take writes its bodies before its head, and a
# younger orphan can be a take still in flight.
ORPHAN_BODY_GRACE_SECONDS = 900
# Larger content is split into body rows of at most this many bytes.
BODY_PART_BYTES = 350_000
METADATA_MAX_BYTES = 4096
NAME_MAX_CHARS = 512
# A name part whose escaped form is longer is filed under its SHA-256.
PART_HASH_OVER_BYTES = 240
# Bounded compares (the rule of the callback pending queue, SUB-3).
CONTENTION_TRIES = 5
CONTENTION_PAUSE_MAX = 0.025
# A purge deletes the rows it read in bulk deletes of at most this many
# names, so a PostgreSQL statement stays bounded.
PURGE_CHUNK = 1000
# Room kept for the row's key and the backend's own fields when checking
# whether an item's own row can hold a version's content (AC-60).
_ROW_OVERHEAD_BYTES = 1024

_HASHED_PART_RE = re.compile(r"^~[0-9a-f]{64}\Z")

# The actor's floor (4.2): one row per actor, written by a cut-off mint
# only. Every take reads it once and mints above it, so a take that starts
# after a mint returned is above the cut-off whatever its process clock.
# The name is inside ``v/``..``v0``, which a whole-actor purge (4.1's too)
# deletes, and outside every item scope (``p/``, ``l/``, ``b/``).
FLOOR_NAME = "v/f/floor"
# A mint refuses a stored id this far ahead of its clock: such an id would
# make every later take of the actor mint from it.
CUTOFF_AHEAD_MAX_MS = 86_400_000


class _Current:
    """The default ``content`` of a take: the item's current value."""

    _instance: _Current | None = None

    def __new__(cls) -> _Current:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "CURRENT"


CURRENT: Any = _Current()

# --- Errors -------------------------------------------------------------------


class VersioningError(Exception):
    """Base of every version-history error. ``item`` names the item (a
    tuple of its names) and ``ref`` the version reference, when known.

    A store fault is not one of these: version calls raise ``DbError`` on a
    fault, and ``take``, ``pin``/``unpin`` and ``rename`` raise
    ``DbContention`` (a ``DbError``) when a conditional write keeps losing."""

    def __init__(
        self, message: str, *, item: tuple[str, ...] | None = None, ref: Any = None
    ) -> None:
        super().__init__(message)
        self.item = item
        self.ref = ref


class VersioningNotConfigured(VersioningError):
    """A version call while versioning is not configured."""


class NothingToVersion(VersioningError):
    """A take of the current value of an item that does not exist."""


class VersionNotFound(VersioningError, LookupError):
    """No version with that id, or a ``-x`` past the history."""


class VersionHeadsUnreadable(VersioningError):
    """A bounded read (``all(limit=)``, ``get(-x)``) met a run of malformed
    head rows longer than it reads: it raises rather than answer short.
    ``all()`` without a limit still lists the history."""


class VersionTooLarge(VersioningError, ValueError):
    """Content over ``max_bytes``, or (a property or an attribute) more than
    the item's own row holds."""


class NotVersionable(VersioningError):
    """A replica bucket, a library bucket or a system actor."""


class VersionKeyExists(VersioningError):
    """A rename of a key that holds versions onto a key that has versions."""


class VersionRenamePending(VersioningError):
    """A key whose history is being moved to ``pending_key``."""

    def __init__(
        self,
        message: str,
        *,
        pending_key: str,
        item: tuple[str, ...] | None = None,
    ) -> None:
        super().__init__(message, item=item)
        self.pending_key = pending_key


# --- Values -------------------------------------------------------------------


@dataclass(frozen=True)
class VersionInfo:
    """A version as listed: everything but its content."""

    id: str
    timestamp: datetime
    metadata: dict[str, Any] | None
    position: Any
    list_name: str | None
    bytes: int
    digest: str
    pinned: bool


@dataclass(frozen=True)
class Version(VersionInfo):
    """A version with its content: what the item's normal write takes."""

    content: Any = None


@dataclass(frozen=True)
class NewestVersion:
    """The newest version of an item, as its marker records it."""

    id: str
    timestamp: datetime
    metadata: dict[str, Any] | None


@dataclass(frozen=True)
class VersionedItem:
    """An item with versions: its name (or key), its newest version, and the
    key a pending rename moves it to."""

    name: str
    newest: NewestVersion
    renaming_to: str | None = None


# --- Codec --------------------------------------------------------------------


# A bounded listing reads at most this many heads per page read, and the
# largest limit all() takes.
HEAD_PAGE_MAX = 1000
# Extra page reads a bounded listing may spend past malformed head rows.
HEAD_PAGE_PASSES = 16
# After the first page, a bounded listing reads at least this many rows per
# page, so the pass cap covers HEAD_PAGE_PASSES * HEAD_PAGE_GROW bad rows.
HEAD_PAGE_GROW = 64


def content_digest(value: Any) -> str:
    """The digest a version of ``value`` reports: SHA-256 (hex) of its
    canonical JSON text (sorted keys, compact, UTF-8), after the sanitising a
    write applies. Two contents that differ only in key order have one
    digest; ``1`` and ``1.0`` have two.

    Raises:
        ValueError: JSON cannot encode ``value``.
    """
    from .db.utils import sanitize_json_data

    return _canonical_digest(sanitize_json_data(value, log_source="version"))


def _canonical_digest(sanitized: Any) -> str:
    try:
        text = json.dumps(
            sanitized,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as e:
        raise ValueError(f"Version content is not a JSON value: {e}") from None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _dumps(obj: Any) -> str:
    """A stored row's text: compact, insertion order, non-ASCII as is."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def escape_part(part: str) -> str:
    """One name part as it appears in a row name."""
    escaped = part.replace("%", "%25").replace("/", "%2F").replace("~", "%7E")
    if len(escaped.encode("utf-8")) > PART_HASH_OVER_BYTES:
        return "~" + hashlib.sha256(part.encode("utf-8")).hexdigest()
    return escaped


def ver_partition(actor_id: str) -> str:
    """The partition key of ``actor_id``'s versions.

    Raises:
        ValueError: ``actor_id`` is empty or contains ``$``.
    """
    if not actor_id or "$" in actor_id:
        raise ValueError(
            f"Actor id {actor_id!r} cannot have versions: '$' is reserved "
            f"for the library's side partitions"
        )
    return actor_id + VER_SUFFIX


def _scope(kind: str, names: tuple[str, ...]) -> str:
    if kind == "p":
        return f"p/{escape_part(names[0])}"
    if kind == "l":
        return f"l/{escape_part(names[0])}"
    if kind == "a":
        return f"b/{escape_part(names[0])}/a/{escape_part(names[1])}"
    if kind == "e":
        return f"b/{escape_part(names[0])}/e/{escape_part(names[1])}"
    raise ValueError(f"unknown version kind {kind!r}")


def marker_name(scope: str) -> str:
    return f"vn/{scope}"


def head_prefix(scope: str) -> str:
    return f"v/{scope}/h/"


def head_name(scope: str, version_id: str) -> str:
    return f"{head_prefix(scope)}{version_id}"


def body_prefix(scope: str, version_id: str) -> str:
    return f"v/{scope}/c/{version_id}/"


def body_names(scope: str, version_id: str, parts: int) -> list[str]:
    prefix = body_prefix(scope, version_id)
    return [f"{prefix}{i:04d}" for i in range(parts)]


def item_prefix(scope: str) -> str:
    return f"v/{scope}/"


def upper_of(prefix: str) -> str:
    """The inclusive upper bound of a range read of a ``/``-terminated
    prefix: the same text ending in ``0``, which no row name equals."""
    assert prefix.endswith("/")
    return prefix[:-1] + "0"


def prefix_upper(prefix: str, fallback: str) -> str:
    """The inclusive upper bound for names starting with ``prefix``: its
    last code point plus one (results are filtered by ``startswith``). A
    last code point with no encodable successor falls back to ``fallback``."""
    if not prefix:
        return fallback
    last = ord(prefix[-1])
    if last == 0xD7FF:
        return prefix[:-1] + ""
    if last >= 0x10FFFF:
        return fallback
    return prefix[:-1] + chr(last + 1)


def next_id_above(newest: str | None, candidate: str) -> str:
    """``candidate`` when it sorts above ``newest``, else an id above
    ``newest`` that keeps ``candidate``'s random part: a version just taken
    is always ``-1``, and two takes that read the same newest id (a clock
    behind, or one millisecond) still get two ids."""
    if newest is None or candidate > newest:
        return candidate
    rand = candidate[14:]
    if rand > newest[14:]:
        return f"{newest[:13]}-{rand}"
    return f"{int(newest[:13]) + 1:013d}-{rand}"


def _ms_to_datetime(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _datetime_to_ms(value: Any) -> int:
    if not isinstance(value, datetime):
        raise ValueError("timestamp must be a timezone-aware datetime")
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError("timestamp must be timezone-aware, not naive")
    return int(value.timestamp() * 1000)


@dataclass
class Head:
    """A parsed head row."""

    item: list[str]
    ts: int
    meta: dict[str, Any] | None
    pos: Any
    list: str | None
    bytes: int
    sha256: str
    digest: str
    pin: bool
    content: Any = None
    has_content: bool = False
    parts: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    def info(self, version_id: str) -> VersionInfo:
        return VersionInfo(
            id=version_id,
            timestamp=_ms_to_datetime(self.ts),
            metadata=self.meta,
            position=self.pos,
            list_name=self.list,
            bytes=self.bytes,
            digest=self.digest,
            pinned=self.pin,
        )


_HEAD_KEYS = (
    "v",
    "item",
    "ts",
    "meta",
    "pos",
    "list",
    "bytes",
    "sha256",
    "digest",
    "pin",
)


def encode_head(head: Head) -> str:
    obj: dict[str, Any] = {
        "v": HEAD_FORMAT,
        "item": head.item,
        "ts": head.ts,
        "meta": head.meta,
        "pos": head.pos,
        "list": head.list,
        "bytes": head.bytes,
        "sha256": head.sha256,
        "digest": head.digest,
        "pin": head.pin,
    }
    obj.update(head.extra)
    if head.has_content:
        obj["content"] = head.content
    else:
        obj["parts"] = head.parts
    return _dumps(obj)


def parse_head(raw: str) -> Head:
    """Parse a head row. Fields it does not know are kept (``extra``) and
    written back by ``pin``/``unpin``.

    Raises:
        ValueError: not a head row of a known format.
    """
    obj = json.loads(raw)
    if not isinstance(obj, dict) or obj.get("v") != HEAD_FORMAT:
        raise ValueError("not a version head of a known format")
    extra = {
        k: v
        for k, v in obj.items()
        if k not in _HEAD_KEYS and k not in ("content", "parts")
    }
    has_content = "content" in obj
    return Head(
        item=list(obj["item"]),
        ts=int(obj["ts"]),
        meta=obj.get("meta"),
        pos=obj.get("pos"),
        list=obj.get("list"),
        bytes=int(obj["bytes"]),
        sha256=str(obj["sha256"]),
        digest=str(obj["digest"]),
        pin=bool(obj.get("pin", False)),
        content=obj.get("content"),
        has_content=has_content,
        parts=0 if has_content else int(obj["parts"]),
        extra=extra,
    )


@dataclass
class Marker:
    """A parsed marker row."""

    item: list[str]
    newest: dict[str, Any] | None
    renaming_to: str | None = None


def encode_marker(marker: Marker) -> str:
    obj: dict[str, Any] = {"item": marker.item, "newest": marker.newest}
    if marker.renaming_to is not None:
        obj["renaming_to"] = marker.renaming_to
    return _dumps(obj)


def parse_marker(raw: str) -> Marker:
    obj = json.loads(raw)
    if not isinstance(obj, dict) or not isinstance(obj.get("item"), list):
        raise ValueError("not a version marker")
    newest = obj.get("newest")
    return Marker(
        item=[str(n) for n in obj["item"]],
        newest=newest if isinstance(newest, dict) else None,
        renaming_to=obj.get("renaming_to"),
    )


def encode_floor(version_id: str) -> str:
    return _dumps({"floor": version_id})


def parse_floor(raw: str) -> str:
    """The floor row's version id.

    Raises:
        ValueError: not a floor row.
    """
    obj = json.loads(raw)
    if not isinstance(obj, dict) or not isinstance(obj.get("floor"), str):
        raise ValueError("not a version floor row")
    floor = obj["floor"]
    if not GEN_RE.match(floor):
        raise ValueError("not a version floor row")
    return floor


def _newest_of(head: Head, version_id: str) -> dict[str, Any]:
    return {"id": version_id, "ts": head.ts, "meta": head.meta}


# --- Validation ---------------------------------------------------------------


def _validate_name(value: Any, what: str) -> str:
    """The rule an ``append_once`` key follows, for names and keys."""
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a str")
    if not value:
        raise ValueError(f"{what} must not be empty")
    if len(value) > NAME_MAX_CHARS:
        raise ValueError(f"{what} must be at most {NAME_MAX_CHARS} characters")
    if any(ord(c) < 0x20 or 0x7F <= ord(c) < 0xA0 for c in value):
        raise ValueError(f"{what} must not contain control characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{what} must be valid Unicode text") from None
    return value


def _validate_metadata(metadata: Any) -> dict[str, Any] | None:
    if metadata is None:
        return None
    if not isinstance(metadata, dict):
        raise ValueError("metadata must be a JSON object (a dict) or None")
    from .db.utils import sanitize_json_data

    clean = sanitize_json_data(metadata, log_source="version")
    try:
        text = _dumps(clean)
    except (TypeError, ValueError) as e:
        raise ValueError(f"metadata is not a JSON object: {e}") from None
    if len(text.encode("utf-8")) > METADATA_MAX_BYTES:
        raise ValueError(f"metadata must be at most {METADATA_MAX_BYTES} bytes as JSON")
    return clean


def _validate_limit(max_versions: Any) -> int | None:
    if max_versions is None:
        return None
    if isinstance(max_versions, bool) or not isinstance(max_versions, int):
        raise ValueError("max_versions must be an int of at least 1")
    if max_versions < 1:
        raise ValueError("max_versions must be at least 1")
    return max_versions


def _validate_id(version_id: Any) -> str:
    if isinstance(version_id, bool) or not isinstance(version_id, str):
        raise ValueError(
            "A version is removed or pinned by its id (a str); -x selects "
            "one for reading only"
        )
    if not GEN_RE.match(version_id):
        raise ValueError(f"{version_id!r} is not a version id")
    return version_id


def _old_enough(version_id: str) -> bool:
    """Whether an orphan body's id is past the grace (a malformed id is)."""
    if not GEN_RE.match(version_id):
        return True
    return gen_age_seconds(version_id) > ORPHAN_BODY_GRACE_SECONDS


def _is_head(row_name: str) -> bool:
    """Whether a row of the version partition is a head row."""
    if not row_name.startswith("v/"):
        return False
    _scope_part, sep, vid = row_name.rpartition("/h/")
    return bool(sep) and bool(GEN_RE.match(vid))


def _delete_rows_heads_first(db: Any, partition: str, row_names: Iterable[str]) -> None:
    """Delete version rows: every head row, then the rest. The two never
    share a bulk delete, whose requests (25 rows on DynamoDB) may apply in
    part, so one cut short leaves no listed version whose content is gone."""
    names = sorted(row_names)
    _delete_in_chunks(db, partition, [n for n in names if _is_head(n)])
    _delete_in_chunks(db, partition, [n for n in names if not _is_head(n)])


def _delete_in_chunks(db: Any, partition: str, names: list[str]) -> None:
    """``batch_delete`` of ``names`` in order, ``PURGE_CHUNK`` at a time."""
    for start in range(0, len(names), PURGE_CHUNK):
        db.batch_delete(actor_id=partition, names=names[start : start + PURGE_CHUNK])


def _contention_pause() -> None:
    time.sleep(random.uniform(0.005, CONTENTION_PAUSE_MAX))


_LIBRARY_BUCKET_PREFIXES = (*LIBRARY_BUCKET_PREFIXES, "remote:")


def _bucket_versionable(bucket: str) -> bool:
    from .constants import LIBRARY_BUCKETS

    if bucket in LIBRARY_BUCKETS or "$" in bucket:
        return False
    return not bucket.startswith(_LIBRARY_BUCKET_PREFIXES)


# --- The store ----------------------------------------------------------------


class VersionStore:
    """An actor's version history: ``actor.versions``.

    ``VersionStore(actor_id, config)`` reaches the same store from a hook or
    a background job. ``property_store`` (an ``actor.properties``) is used
    only by ``delete_with_versions``, so a property's delete registers its
    diff as ``del actor.properties[name]`` does.

    Every call but ``purge()`` raises ``VersioningNotConfigured`` while
    versioning is not configured. Version calls fire no hook and register
    no diff.
    """

    def __init__(
        self,
        actor_id: str,
        config: Any,
        *,
        property_store: InterfacePropertyStore | None = None,
    ) -> None:
        self._actor_id = actor_id
        self._config = config
        self._property_store = property_store
        self._partition_checked: str | None = None

    # -- plumbing --

    @property
    def actor_id(self) -> str:
        return self._actor_id

    def _db(self) -> Any:
        from .db import get_property

        return get_property(self._config)

    def _settings(self) -> Any:
        settings = getattr(self._config, "versioning", None)
        if settings is None:
            raise VersioningNotConfigured(
                "Version history is not configured: call ActingWebApp.with_versioning()"
            )
        return settings

    def _refuse_system_actor(self) -> None:
        if not self._actor_id or self._actor_id.startswith("_"):
            raise NotVersionable(
                f"Actor {self._actor_id!r} is a system store and has no versions"
            )

    def _partition(self) -> str:
        """``{actor_id}$ver``, checked once per store not to be a live
        actor's own id (one created before 4.0 refused ``$``)."""
        if self._partition_checked is not None:
            return self._partition_checked
        self._refuse_system_actor()
        try:
            partition = ver_partition(self._actor_id)
        except ValueError as e:
            raise NotVersionable(str(e)) from None
        from .db import get_actor

        if get_actor(self._config).get(actor_id=partition) is not None:
            raise NotVersionable(
                f"Partition {partition!r} is an actor's own id (created before "
                f"4.0 refused '$'); versions of {self._actor_id} cannot be kept"
            )
        self._partition_checked = partition
        return partition

    def _check_bucket(self, bucket: Any) -> str:
        bucket = _validate_name(bucket, "bucket")
        if not _bucket_versionable(bucket):
            raise NotVersionable(
                f"Bucket {bucket!r} is a replica or library bucket and has no versions",
                item=(bucket,),
            )
        return bucket

    # -- items --

    def property(self, name: str) -> ItemVersions:
        """The versions of property ``name``."""
        name = _validate_name(name, "property name")
        if name.startswith("list:"):
            raise ValueError(
                "A list: name is a list; version its elements with list_element()"
            )
        self._refuse_system_actor()
        return ItemVersions(self, "p", (name,))

    def attribute(self, bucket: str, name: str) -> ItemVersions:
        """The versions of attribute ``name`` in ``bucket``."""
        bucket = self._check_bucket(bucket)
        name = _validate_name(name, "attribute name")
        self._refuse_system_actor()
        return ItemVersions(self, "a", (bucket, name))

    def list_element(self, key: str) -> ElementVersions:
        """The versions filed under ``key`` for this actor's property lists
        (one scope for every list of the actor)."""
        key = _validate_name(key, "element key")
        self._refuse_system_actor()
        return ElementVersions(self, "l", (key,))

    def attribute_list_element(self, bucket: str, key: str) -> ElementVersions:
        """The versions filed under ``key`` for the attribute lists of
        ``bucket``."""
        bucket = self._check_bucket(bucket)
        key = _validate_name(key, "element key")
        self._refuse_system_actor()
        return ElementVersions(self, "e", (bucket, key))

    # -- listings --

    def _markers(self, scope_prefix: str, prefix: str) -> list[tuple[str, Marker]]:
        """The markers under ``vn/<scope_prefix>`` whose last name starts
        with ``prefix``: one range read of the escaped names (bounded by the
        prefix) and one of the names filed under their digest."""
        self._settings()
        partition = self._partition()
        db = self._db()
        base = marker_name(scope_prefix)
        rows: dict[str, str] = {}
        if prefix:
            lower = base + escape_part(prefix) if len(escape_part(prefix)) else base
            if _HASHED_PART_RE.match(escape_part(prefix)):
                lower = base  # a prefix that long: only digest-filed names match
            upper = prefix_upper(lower, upper_of(base))
            if lower != base:
                rows.update(
                    db.get_range(actor_id=partition, lower=lower, upper=upper) or {}
                )
            rows.update(
                db.get_range(actor_id=partition, lower=base + "~", upper=base + "~g")
                or {}
            )
        else:
            rows.update(
                db.get_range(actor_id=partition, lower=base, upper=upper_of(base)) or {}
            )
        out: list[tuple[str, Marker]] = []
        for row_name, raw in rows.items():
            if "/" in row_name[len(base) :]:
                continue  # a deeper scope (b/<bucket>/... under b/)
            try:
                marker = parse_marker(raw)
            except ValueError:
                logger.warning("Skipping a malformed version marker %r", row_name)
                continue
            if not marker.item or not marker.item[-1].startswith(prefix):
                continue
            out.append((row_name, marker))
        return out

    @staticmethod
    def _items(markers: list[tuple[str, Marker]]) -> list[VersionedItem]:
        items: list[VersionedItem] = []
        for _row, marker in markers:
            newest = marker.newest
            if not newest or "id" not in newest:
                continue  # an item whose first take has not finished
            items.append(
                VersionedItem(
                    name=marker.item[-1],
                    newest=NewestVersion(
                        id=str(newest["id"]),
                        timestamp=_ms_to_datetime(int(newest["ts"])),
                        metadata=newest.get("meta"),
                    ),
                    renaming_to=marker.renaming_to,
                )
            )
        items.sort(key=lambda i: i.name)
        return items

    def properties(self, prefix: str = "") -> list[VersionedItem]:
        """The property names with versions (deleted properties included),
        each with its newest version; ``prefix`` narrows the read."""
        return self._items(self._markers("p/", prefix))

    def attributes(self, bucket: str, prefix: str = "") -> list[VersionedItem]:
        """The attribute names of ``bucket`` with versions."""
        bucket = self._check_bucket(bucket)
        return self._items(self._markers(f"b/{escape_part(bucket)}/a/", prefix))

    def list_elements(self, prefix: str = "") -> list[VersionedItem]:
        """The property-list element keys with versions."""
        return self._items(self._markers("l/", prefix))

    def attribute_list_elements(
        self, bucket: str, prefix: str = ""
    ) -> list[VersionedItem]:
        """The attribute-list element keys of ``bucket`` with versions."""
        bucket = self._check_bucket(bucket)
        return self._items(self._markers(f"b/{escape_part(bucket)}/e/", prefix))

    def buckets(self) -> list[str]:
        """The buckets that hold attribute or element versions."""
        self._settings()
        partition = self._partition()
        rows = (
            self._db().get_range(
                actor_id=partition, lower="vn/b/", upper=upper_of("vn/b/")
            )
            or {}
        )
        found: set[str] = set()
        for row_name, raw in rows.items():
            try:
                marker = parse_marker(raw)
            except ValueError:
                logger.warning("Skipping a malformed version marker %r", row_name)
                continue
            if marker.newest and len(marker.item) == 2:
                found.add(marker.item[0])
        return sorted(found)

    def remove_list_elements(self, prefix: str, *, up_to: str | None = None) -> int:
        """Remove every property-list element history whose key starts with
        ``prefix``; return how many versions went. With ``up_to`` (a value
        ``mint_list_elements_cutoff`` returned), only the versions at or
        below it, as ``remove_all(up_to=)`` does per key.

        Raises:
            ValueError: an empty prefix, or ``up_to`` that is no cut-off
                (malformed, above the actor's floor, or no floor minted).
            VersionRenamePending: a key under the prefix is being renamed;
                the keys before it are done.
        """
        return self._remove_by_prefix("l", (), prefix, up_to)

    def remove_attribute_list_elements(
        self, bucket: str, prefix: str, *, up_to: str | None = None
    ) -> int:
        """Remove every element history of ``bucket`` whose key starts with
        ``prefix``; return how many versions went. ``up_to`` as for
        ``remove_list_elements``."""
        bucket = self._check_bucket(bucket)
        return self._remove_by_prefix("e", (bucket,), prefix, up_to)

    def _remove_by_prefix(
        self,
        kind: str,
        outer: tuple[str, ...],
        prefix: str,
        up_to: str | None = None,
    ) -> int:
        if not isinstance(prefix, str) or not prefix:
            raise ValueError("A removal by prefix needs a non-empty prefix")
        scope_prefix = "l/" if kind == "l" else f"b/{escape_part(outer[0])}/e/"
        if up_to is not None:
            self._settings()
            up_to = self._check_cutoff(up_to)  # once for the whole prefix
        removed = 0
        # In key order on both backends, so a stop (a pending rename, a
        # caller's progress hook) leaves the keys before it done.
        for _row, marker in sorted(
            self._markers(scope_prefix, prefix), key=lambda pair: pair[0]
        ):
            names = tuple(marker.item)
            history = ElementVersions(self, kind, names)
            if up_to is None:
                removed += history.remove_all()
            else:
                removed += history._remove_checked_cutoff(up_to)
            pacing.report_progress()
        return removed

    # -- cut-offs (4.2) --

    def mint_list_elements_cutoff(self, prefix: str) -> str:
        """A cut-off for every property-list element history whose key
        starts with ``prefix``: at or above every version stored under those
        keys now, and below every version a take that starts after this
        call returns gets, whatever its process clock (a take reads the
        floor this raises). One read per key.

        Raises:
            ValueError: an empty prefix.
            VersioningError: the actor is gone, or a stored id is more than
                a day ahead of the clock.
            DbContention: the floor kept changing (five lost compares);
                nothing is returned, repeat the call.
            DbError: a store fault; no cut-off is returned.
        """
        return self._mint_by_prefix("l", (), prefix)

    def mint_attribute_list_elements_cutoff(self, bucket: str, prefix: str) -> str:
        """As ``mint_list_elements_cutoff``, for the element histories of
        ``bucket``'s attribute lists."""
        bucket = self._check_bucket(bucket)
        return self._mint_by_prefix("e", (bucket,), prefix)

    def _mint_by_prefix(self, kind: str, outer: tuple[str, ...], prefix: str) -> str:
        if not isinstance(prefix, str) or not prefix:
            raise ValueError("A cut-off by prefix needs a non-empty prefix")
        scope_prefix = "l/" if kind == "l" else f"b/{escape_part(outer[0])}/e/"
        markers = self._markers(scope_prefix, prefix)
        db = self._db()
        partition = self._partition()
        found: list[tuple[tuple[str, ...], str | None]] = []
        for _row, marker in markers:
            history = ElementVersions(self, kind, tuple(marker.item))
            found.append((history.item, history._newest_valid_id(db, partition)))
        return self._mint(found)

    def _mint(self, found: list[tuple[tuple[str, ...], str | None]]) -> str:
        """The cut-off for the newest ids ``found`` (per item), with the
        floor raised to it."""
        from .db import get_actor

        if get_actor(self._config).get(actor_id=self._actor_id) is None:
            raise VersioningError(
                f"Actor {self._actor_id} is gone: no cut-off is minted for it"
            )
        highest: str | None = None
        now = _now_ms()
        for item, vid in found:
            if vid is None:
                continue
            if int(vid[:13]) - now > CUTOFF_AHEAD_MAX_MS:
                raise VersioningError(
                    f"Version {vid} of {item!r} is more than a day ahead of "
                    f"this process's clock; no cut-off is minted above it",
                    item=item,
                )
            if highest is None or vid > highest:
                highest = vid
        return self._raise_floor(highest)

    def _read_floor(self) -> str | None:
        """The actor's floor, read through a fresh backend handle (a
        repeated read on one DynamoDB handle is not consistent); ``None``
        when no cut-off was minted.

        Raises:
            DbError: a read fault, or a floor row that does not parse.
        """
        partition = self._partition()
        raw = self._db().get(actor_id=partition, name=FLOOR_NAME)
        if raw is None:
            return None
        try:
            return parse_floor(raw)
        except ValueError:
            logger.error(
                "The version floor of actor %s does not parse; every take of "
                "the actor fails until the row is repaired or removed "
                "(actingweb-versions purge)",
                self._actor_id,
            )
            raise DbError(
                "version floor read (unparseable floor row)", self._actor_id
            ) from None

    def _raise_floor(self, value: str | None) -> str:
        """Raise the floor to ``value`` (never lower it) and return the
        cut-off: ``value``, or with nothing stored the current floor or an
        id from the clock. The write does not wait for a throttled table."""
        partition = self._partition()
        with pacing.impatient():
            for attempt in range(CONTENTION_TRIES):
                if attempt:
                    _contention_pause()
                db = self._db()
                raw = db.get(actor_id=partition, name=FLOOR_NAME)
                current: str | None = None
                if raw is not None:
                    try:
                        current = parse_floor(raw)
                    except ValueError:
                        raise DbError(
                            "version floor read (unparseable floor row)",
                            self._actor_id,
                        ) from None
                target = value
                if target is None:
                    target = current if current is not None else new_gen()
                if current is not None and current >= target:
                    return target
                encoded = encode_floor(target)
                if raw is None:
                    ok = db.create_if_not_exists(
                        actor_id=partition, name=FLOOR_NAME, value=encoded
                    )
                else:
                    ok = db.set_if_value_equals(
                        actor_id=partition,
                        name=FLOOR_NAME,
                        expected=raw,
                        value=encoded,
                    )
                if ok:
                    return target
        raise DbContention("version cut-off mint", self._actor_id)

    def _check_cutoff(self, up_to: Any) -> str:
        """``up_to`` as a cut-off: a version id at or below the floor.

        Raises:
            ValueError: malformed, no floor minted, or above the floor.
        """
        if isinstance(up_to, bool) or not isinstance(up_to, str):
            raise ValueError("up_to is a cut-off a mint returned (a str)")
        if not GEN_RE.match(up_to):
            raise ValueError(
                f"{up_to!r} is not a cut-off: pass a value a cut-off mint returned"
            )
        floor = self._read_floor()
        if floor is None:
            raise ValueError(
                f"No cut-off was minted for actor {self._actor_id} (it has no "
                f"floor row, or a purge removed it): mint one, then remove up "
                f"to it"
            )
        if up_to > floor:
            raise ValueError(
                f"{up_to!r} is above the actor's floor: it is no cut-off a "
                f"mint returned; mint again"
            )
        return up_to

    # -- erasure --

    def purge(self, *, keep_floor: bool = False) -> int:
        """Remove every version of the actor, with versioning on or off;
        return how many versions went. ``keep_floor=True`` (4.2) leaves the
        cut-off floor (``v/f/floor``): a purge of a live actor keeps it, so a
        cut-off minted before the purge stays below every later take and a
        later mint cannot make an older cut-off valid over takes made while
        no floor was stored. A floor row that does not parse is removed
        anyway (it stops every take). The account wipe removes it. The scope's rows are read once and
        deleted across items in chunks, every head before any body row, the
        item markers last, then what a racing take wrote is swept: an
        interrupted purge keeps the marker of every item that still has rows
        and leaves no listed version without its content, and a repeat
        finishes. (A take racing the purge's last sweep can still leave its
        version listed without its content, or rows without a marker; the
        next purge removes them.) A system
        store or a partition that is an actor's own id is skipped without a
        write."""
        if (
            not self._actor_id
            or self._actor_id.startswith("_")
            or "$" in self._actor_id
        ):
            return 0
        keep = None
        if keep_floor and self._floor_parses():
            keep = frozenset({FLOOR_NAME})
        return self._purge_scope("", keep=keep)

    def _floor_parses(self) -> bool:
        """Whether the floor row exists and parses: a purge keeps only such a
        floor, so ``purge --live`` repairs an unparseable one (which stops
        every take). A read fault raises ``DbError``."""
        raw = self._db().get(actor_id=ver_partition(self._actor_id), name=FLOOR_NAME)
        if raw is None:
            return False
        try:
            parse_floor(raw)
        except ValueError:
            return False
        return True

    def purge_bucket(self, bucket: str) -> int:
        """Remove every version of ``bucket``'s attributes and its lists'
        elements (with versioning on or off). A replica or library bucket is
        skipped without a read."""
        if (
            not self._actor_id
            or self._actor_id.startswith("_")
            or "$" in self._actor_id
        ):
            return 0
        if not isinstance(bucket, str) or not bucket or not _bucket_versionable(bucket):
            return 0
        return self._purge_scope(f"b/{escape_part(bucket)}/")

    def purge_buckets(self) -> int:
        """Remove the versions of every bucket (attributes and their lists'
        elements), with versioning on or off."""
        if (
            not self._actor_id
            or self._actor_id.startswith("_")
            or "$" in self._actor_id
        ):
            return 0
        return self._purge_scope("b/")

    def _purge_scope(
        self, scope_prefix: str, keep: frozenset[str] | None = None
    ) -> int:
        partition = ver_partition(self._actor_id)
        db = self._db()
        marker_base = marker_name(scope_prefix) if scope_prefix else "vn/"
        row_base = item_prefix(scope_prefix.rstrip("/")) if scope_prefix else "v/"
        markers = (
            db.get_range(
                actor_id=partition,
                lower=marker_base,
                upper=upper_of(marker_base),
                keys_only=True,
            )
            or {}
        )
        rows_base_probe = (
            db.get_range(
                actor_id=partition,
                lower=row_base,
                upper=upper_of(row_base),
                keys_only=True,
            )
            if not markers
            else None
        )
        if keep and rows_base_probe:
            rows_base_probe = {
                n: v for n, v in rows_base_probe.items() if n not in keep
            }
        if not markers and not rows_base_probe:
            return 0  # the common case: two range reads, nothing to do
        from .db import get_actor

        if get_actor(self._config).get(actor_id=partition) is not None:
            logger.error(
                "Not purging partition %r: an actor with that id exists (created "
                "before 4.0 refused '$')",
                partition,
            )
            return 0
        # One read of the scope's rows (the probe is that read when there were
        # no markers), deleted across items in chunks, every head before any
        # body (as everywhere else: a listed version stays readable); the
        # markers go last, so an interrupted purge leaves the marker of every
        # item that still has rows and a repeat finds it.
        rows = (
            rows_base_probe
            if rows_base_probe is not None
            else db.get_range(
                actor_id=partition,
                lower=row_base,
                upper=upper_of(row_base),
                keys_only=True,
            )
        ) or {}
        if keep:
            rows = {n: v for n, v in rows.items() if n not in keep}
        removed = sum(1 for n in rows if _is_head(n))
        _delete_rows_heads_first(db, partition, rows)
        _delete_in_chunks(db, partition, sorted(markers))
        # What is left: what a take racing the purge wrote meanwhile.
        for base in (row_base, marker_base):
            left = (
                db.get_range(
                    actor_id=partition,
                    lower=base,
                    upper=upper_of(base),
                    keys_only=True,
                )
                or {}
            )
            if keep:
                left = {n: v for n, v in left.items() if n not in keep}
            if left:
                removed += sum(1 for n in left if _is_head(n))
                _delete_rows_heads_first(db, partition, left)
        return removed

    def report(self) -> dict[str, int]:
        """Rows of the actor's version partition, counted without reading a
        body: ``items`` (markers), ``versions`` (heads), ``bytes`` (content
        bytes the heads record), ``orphan_bodies`` (body rows no head names)
        and ``floor`` (1 when a cut-off mint wrote the actor's floor row).
        Works with versioning on or off."""
        result = {"items": 0, "versions": 0, "bytes": 0, "orphan_bodies": 0, "floor": 0}
        if (
            not self._actor_id
            or self._actor_id.startswith("_")
            or "$" in self._actor_id
        ):
            return result
        partition = ver_partition(self._actor_id)
        db = self._db()
        markers = (
            db.get_range(actor_id=partition, lower="vn/", upper="vn0", keys_only=True)
            or {}
        )
        result["items"] = len(markers)
        rows = (
            db.get_range(actor_id=partition, lower="v/", upper="v0", keys_only=True)
            or {}
        )
        heads: dict[str, str] = {}
        bodies: list[str] = []
        for name in rows:
            if name == FLOOR_NAME:
                result["floor"] = 1
                continue
            scope, sep, rest = name[2:].rpartition("/h/")
            if sep and GEN_RE.match(rest):
                heads[f"{scope}/{rest}"] = name
                continue
            bodies.append(name)
        result["versions"] = len(heads)
        parts_named: set[str] = set()
        for key, name in heads.items():
            raw = db.get(actor_id=partition, name=name)
            if raw is None:
                continue
            try:
                head = parse_head(raw)
            except ValueError:
                continue
            result["bytes"] += head.bytes
            scope, _sep, vid = key.rpartition("/")
            parts_named.update(body_names(scope, vid, head.parts))
        result["orphan_bodies"] = sum(1 for b in bodies if b not in parts_named)
        return result


class _History:
    """What item and element histories share."""

    def __init__(self, store: VersionStore, kind: str, names: tuple[str, ...]) -> None:
        self._store = store
        self._kind = kind
        self._names = names
        self._scope = _scope(kind, names)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self._kind} {self._names!r}>"

    @property
    def item(self) -> tuple[str, ...]:
        return self._names

    # -- plumbing --

    def _ready(self) -> tuple[Any, Any, str]:
        settings = self._store._settings()
        partition = self._store._partition()
        return settings, self._store._db(), partition

    def _marker_name(self) -> str:
        return marker_name(self._scope)

    def _head_ids(self, db: Any, partition: str) -> list[str]:
        """Every stored version id of the item, oldest first."""
        prefix = head_prefix(self._scope)
        rows = (
            db.get_range(
                actor_id=partition, lower=prefix, upper=upper_of(prefix), keys_only=True
            )
            or {}
        )
        ids = [n[len(prefix) :] for n in rows if GEN_RE.match(n[len(prefix) :])]
        ids.sort()
        return ids

    def _last_and_count(self, db: Any, partition: str) -> tuple[str | None, int]:
        """One keys-only read of the item's head names: the last raw id (what
        a new id is minted above, a malformed one included, as
        ``get_last_in_range`` gives it) and how many valid ids there are."""
        prefix = head_prefix(self._scope)
        rows = (
            db.get_range(
                actor_id=partition, lower=prefix, upper=upper_of(prefix), keys_only=True
            )
            or {}
        )
        tails = [n[len(prefix) :] for n in rows if n.startswith(prefix)]
        last = max(tails) if tails else None
        return last, sum(1 for t in tails if GEN_RE.match(t))

    def _newest_valid_id(self, db: Any, partition: str) -> str | None:
        """The newest stored version id of the item: one read (as a take
        makes), or, when the last head name is malformed, one keys-only read
        of the item's head names and the highest valid id among them. Head
        values are not read: a head whose value does not parse still holds
        its id (a mint must be at or above it)."""
        prefix = head_prefix(self._scope)
        name = db.get_last_in_range(
            actor_id=partition, lower=prefix, upper=upper_of(prefix)
        )
        if name is None:
            return None
        tail = name[len(prefix) :]
        if GEN_RE.match(tail):
            return tail
        names = (
            db.get_range(
                actor_id=partition,
                lower=prefix,
                upper=upper_of(prefix),
                keys_only=True,
            )
            or {}
        )
        valid = [n[len(prefix) :] for n in names if GEN_RE.match(n[len(prefix) :])]
        return max(valid) if valid else None

    def mint_cutoff(self) -> str:
        """A cut-off for this item (4.2): a value at or above every version
        stored now (also when the listed newest lags what is stored), and
        below the id of every take that starts after this call returns,
        whatever its process clock. Store it with the job that removes the
        history, then ``remove_all(up_to=cutoff)``.

        Holds on a fleet where every process runs 4.2: a 4.1 take reads no
        floor. With nothing stored, the cut-off is the actor's floor or an
        id from the clock.

        Raises:
            VersioningNotConfigured: versioning is off.
            VersioningError: the actor is gone, or a stored id is more than
                a day ahead of the clock.
            DbContention: the floor kept changing (five lost compares).
            DbError: a store fault; no cut-off is returned.
        """
        _settings, db, partition = self._ready()
        return self._store._mint([(self._names, self._newest_valid_id(db, partition))])

    def _newest_heads(
        self, db: Any, partition: str, count: int, before: str | None = None
    ) -> list[tuple[str, Head]]:
        """Up to ``count`` valid heads, newest first, older than ``before``
        when given (see ``_newest_heads_bounded``).

        Raises:
            VersionHeadsUnreadable: the pass cap stopped the read short of
                ``count`` (never an answer that reads as the end).
        """
        heads, capped = self._newest_heads_bounded(db, partition, count, before)
        if capped:
            raise VersionHeadsUnreadable(
                f"The history of {self._names!r} has a run of malformed head "
                f"rows longer than a bounded read covers; list it with all() "
                f"or remove the malformed rows",
                item=self._names,
            )
        return heads

    def _newest_heads_bounded(
        self, db: Any, partition: str, count: int, before: str | None = None
    ) -> tuple[list[tuple[str, Head]], bool]:
        """``(heads, capped)``: up to ``count`` valid heads, newest first,
        read backward a page at a time. Rows that are not a valid head are
        skipped and the read goes on, with pages of at least
        ``HEAD_PAGE_GROW`` rows after the first. A short answer with
        ``capped`` false is the end of the history; ``capped`` true means
        the pass cap stopped the read (logged), so the answer may be short
        with more heads stored: the read stays bounded either way."""
        prefix = head_prefix(self._scope)
        upper = upper_of(prefix)
        start = head_name(self._scope, before) if before is not None else None
        out: list[tuple[str, Head]] = []
        passes = HEAD_PAGE_PASSES + -(-count // HEAD_PAGE_MAX)
        for n in range(passes):
            want = min(HEAD_PAGE_MAX, count - len(out))
            if n:
                want = min(HEAD_PAGE_MAX, max(want, HEAD_PAGE_GROW))
            rows, _continuation = db.get_range_page(
                partition,
                prefix,
                upper,
                limit=want,
                reverse=True,
                exclusive_start=start,
            )
            for name, raw in rows:
                vid = name[len(prefix) :]
                if not GEN_RE.match(vid):
                    continue
                try:
                    out.append((vid, parse_head(raw)))
                except ValueError:
                    logger.warning("Skipping a malformed version head %r", name)
            if len(out) >= count or len(rows) < want:
                return out[:count], False
            start = rows[-1][0]
        logger.warning(
            "A listing of %r stopped after %d pages of malformed heads; it may "
            "be short",
            self._names,
            passes,
        )
        return out, True

    def _heads(self, db: Any, partition: str) -> list[tuple[str, Head]]:
        """Every head of the item, oldest first, with its inline content."""
        prefix = head_prefix(self._scope)
        rows = (
            db.get_range(actor_id=partition, lower=prefix, upper=upper_of(prefix)) or {}
        )
        out: list[tuple[str, Head]] = []
        for name, raw in rows.items():
            vid = name[len(prefix) :]
            if not GEN_RE.match(vid):
                continue
            try:
                out.append((vid, parse_head(raw)))
            except ValueError:
                logger.warning("Skipping a malformed version head %r", name)
        out.sort(key=lambda p: p[0])
        return out

    def _content_present(self, db: Any, partition: str, vid: str, head: Head) -> bool:
        """Whether every body row ``head`` names is stored."""
        if not head.parts:
            return True
        prefix = body_prefix(self._scope, vid)
        rows = (
            db.get_range(
                actor_id=partition, lower=prefix, upper=upper_of(prefix), keys_only=True
            )
            or {}
        )
        return all(n in rows for n in body_names(self._scope, vid, head.parts))

    def _read_head(
        self, db: Any, partition: str, version_id: str
    ) -> tuple[str, Head] | None:
        raw = db.get(actor_id=partition, name=head_name(self._scope, version_id))
        if raw is None:
            return None
        try:
            return raw, parse_head(raw)
        except ValueError:
            return None

    def _not_found(self, ref: Any) -> VersionNotFound:
        return VersionNotFound(
            f"No version {ref!r} of {self._names!r}", item=self._names, ref=ref
        )

    def _resolve(self, db: Any, partition: str, ref: Any) -> str:
        if isinstance(ref, bool):
            raise ValueError("A version reference is an id (str) or -x (int)")
        if isinstance(ref, int):
            if ref >= 0:
                raise ValueError("A version index is negative: -1 is the newest")
            heads = self._newest_heads(db, partition, -ref)
            if len(heads) < -ref:
                raise self._not_found(ref)
            return heads[-1][0]
        return _validate_id(ref)

    def _content(self, db: Any, partition: str, version_id: str, head: Head) -> Any:
        if head.has_content:
            return head.content
        prefix = body_prefix(self._scope, version_id)
        rows = (
            db.get_range(actor_id=partition, lower=prefix, upper=upper_of(prefix)) or {}
        )
        joined = join_parts(
            rows,
            body_names(self._scope, version_id, head.parts),
            head.bytes,
            head.sha256,
        )
        if joined is None:
            raise self._not_found(version_id)
        return json.loads(joined)

    # -- taking --

    def _prepare_content(self, content: Any) -> tuple[Any, str]:
        """The sanitised content and its stored JSON text."""
        from .db.utils import sanitize_json_data

        clean = sanitize_json_data(content, log_source="version")
        try:
            text = _dumps(clean)
        except (TypeError, ValueError) as e:
            raise ValueError(f"Version content is not a JSON value: {e}") from None
        return clean, text

    def _check_size(self, settings: Any, text: str) -> int:
        size = len(text.encode("utf-8"))
        if size > settings.max_bytes:
            raise VersionTooLarge(
                f"Version content of {self._names!r} is {size} bytes, over "
                f"max_bytes ({settings.max_bytes})",
                item=self._names,
            )
        return size

    def _take(
        self,
        clean: Any,
        text: str,
        *,
        metadata: Any,
        position: Any,
        list_name: str | None,
        max_versions: Any,
        timestamp: Any,
        pinned: Any,
    ) -> VersionInfo:
        settings, db, partition = self._ready()
        size = self._check_size(settings, text)
        if not isinstance(pinned, bool):
            raise ValueError("pinned must be a bool")
        meta = _validate_metadata(metadata)
        limit = _validate_limit(max_versions)
        if limit is None:
            limit = settings.max_versions
        ts = _datetime_to_ms(timestamp) if timestamp is not None else _now_ms()
        self._refuse_pending_rename(db, partition)
        # Once per take, before anything is written: a fault or a row that
        # does not parse raises and stores nothing (4.2).
        floor = self._store._read_floor()
        head = Head(
            item=list(self._names),
            ts=ts,
            meta=meta,
            pos=position,
            list=list_name,
            bytes=size,
            sha256=value_digest(text),
            digest=_canonical_digest(clean),
            pin=pinned,
        )
        if size <= INLINE_MAX_BYTES:
            head.content = clean
            head.has_content = True
            parts: list[str] = []
        else:
            try:
                parts = split_parts(text, BODY_PART_BYTES)
            except ValueError:
                # More body rows than a version can have: only content near
                # the ``max_bytes`` ceiling with multi-byte characters.
                raise VersionTooLarge(
                    f"Version content of {self._names!r} needs more body "
                    f"rows than a version can have",
                    item=self._names,
                ) from None
            head.parts = len(parts)
        marker = self._marker_name()
        db.create_if_not_exists(
            actor_id=partition,
            name=marker,
            value=encode_marker(Marker(item=list(self._names), newest=None)),
        )
        version_id = ""
        held = 0  # valid head ids the last read saw (with a limit only)
        for _attempt in range(CONTENTION_TRIES):
            if limit is None:
                newest_name = db.get_last_in_range(
                    actor_id=partition,
                    lower=head_prefix(self._scope),
                    upper=upper_of(head_prefix(self._scope)),
                )
                newest = (
                    newest_name[len(head_prefix(self._scope)) :]
                    if newest_name
                    else None
                )
            else:
                # One read of the head names tells both the id to mint above
                # and whether this take brings the item over its limit.
                newest, held = self._last_and_count(db, partition)
            if floor is not None and (newest is None or newest < floor):
                newest = floor
            version_id = next_id_above(newest, new_gen())
            for name, part in zip(
                body_names(self._scope, version_id, len(parts)), parts, strict=True
            ):
                db.set(actor_id=partition, name=name, value=part)
            # Created, never overwritten. A False whose head holds our bytes
            # is our own create whose answer was lost (an SDK retry). Another
            # take that minted the same id (two equal 64-bit random parts) has
            # had its bodies overwritten by ours; that is accepted as
            # impossible in practice, and this take mints again.
            encoded = encode_head(head)
            name = head_name(self._scope, version_id)
            if db.create_if_not_exists(actor_id=partition, name=name, value=encoded):
                break
            if db.get(actor_id=partition, name=name) == encoded:
                break
        else:
            raise DbContention("version take", self._store.actor_id)
        try:
            self._advance_marker(db, partition, _newest_of(head, version_id))
        except DbError as e:  # folds DbError: stored; all() repairs
            logger.error(
                "Version %s of %r is stored; its marker could not be advanced "
                "(%s). all() and the next take repair it.",
                version_id,
                self._names,
                e,
            )
        # Below the limit as read, nothing to trim. Takes that overlap below
        # it can leave more than ``limit`` until the next take (VHS-5).
        if limit is not None and held + 1 > limit:
            try:
                self._trim(db, partition, limit, keep=version_id)
            except DbError as e:  # folds DbError: stored; next take trims
                logger.error(
                    "Trimming the versions of %r failed (%s); the next take trims again.",
                    self._names,
                    e,
                )
        return head.info(version_id)

    def _refuse_pending_rename(self, db: Any, partition: str) -> None:
        """Element histories only: a take under a key being renamed."""

    def _advance_marker(self, db: Any, partition: str, newest: dict[str, Any]) -> None:
        """Move the marker to ``newest`` unless it already names a higher id.
        Bounded: after the fifth lost compare a WARNING and return."""
        marker = self._marker_name()
        for attempt in range(CONTENTION_TRIES):
            if attempt:
                _contention_pause()
            raw = db.get(actor_id=partition, name=marker)
            if raw is None:
                if db.create_if_not_exists(
                    actor_id=partition,
                    name=marker,
                    value=encode_marker(Marker(item=list(self._names), newest=newest)),
                ):
                    return
                continue
            try:
                current = parse_marker(raw)
            except ValueError:
                current = Marker(item=list(self._names), newest=None)
            if current.newest and str(current.newest.get("id", "")) >= newest["id"]:
                return
            current.newest = newest
            current.item = list(self._names)
            if db.set_if_value_equals(
                actor_id=partition,
                name=marker,
                expected=raw,
                value=encode_marker(current),
            ):
                return
        logger.warning(
            "VERSION_MARKER_CONTENTION: the marker of %r lost %d compares; the "
            "version is stored and listed by all(), which repairs the marker.",
            self._names,
            CONTENTION_TRIES,
        )

    def _sync_marker(self, db: Any, partition: str) -> None:
        """Make the marker name the newest stored head, or delete it when
        there is none. Conditional writes only; bounded as above."""
        marker = self._marker_name()
        for attempt in range(CONTENTION_TRIES):
            if attempt:
                _contention_pause()
            raw = db.get(actor_id=partition, name=marker)
            newest, capped = self._newest_heads_bounded(db, partition, 1)
            ids = [vid for vid, _head in newest]
            if not ids and capped:
                return  # heads may exist past the cap: never delete on it
            if not ids:
                if raw is None:
                    return
                try:
                    if parse_marker(raw).renaming_to is not None:
                        return  # a rename's record outlives the old key's heads
                except ValueError:
                    pass
                if db.delete_if_value_equals(
                    actor_id=partition, name=marker, value=raw
                ):
                    return
                continue
            found = self._read_head(db, partition, ids[-1])
            if found is None:
                continue  # removed meanwhile: read again
            desired_newest = _newest_of(found[1], ids[-1])
            if raw is None:
                if db.create_if_not_exists(
                    actor_id=partition,
                    name=marker,
                    value=encode_marker(
                        Marker(item=list(self._names), newest=desired_newest)
                    ),
                ):
                    return
                continue
            try:
                current = parse_marker(raw)
            except ValueError:
                current = Marker(item=list(self._names), newest=None)
            if current.newest == desired_newest:
                return
            current.newest = desired_newest
            if db.set_if_value_equals(
                actor_id=partition,
                name=marker,
                expected=raw,
                value=encode_marker(current),
            ):
                return
        logger.warning(
            "VERSION_MARKER_CONTENTION: repairing the marker of %r lost %d "
            "compares; all() and the next take repair it.",
            self._names,
            CONTENTION_TRIES,
        )

    def _upkeep(self, db: Any, partition: str) -> None:
        try:
            self._sync_marker(db, partition)
        except DbError as e:  # folds DbError: upkeep; repaired on read
            logger.error(
                "The marker of %r could not be kept in step (%s); all() and "
                "the next take repair it.",
                self._names,
                e,
            )

    def _trim(self, db: Any, partition: str, limit: int, *, keep: str) -> None:
        ids = self._head_ids(db, partition)
        older = ids[: max(0, len(ids) - limit)]
        for vid in older:
            if vid == keep:
                continue
            found = self._read_head(db, partition, vid)
            if found is None:
                continue
            raw, head = found
            if head.pin:
                continue
            # Only the head as read: a pin that landed since keeps it.
            if (
                db.delete_if_value_equals(
                    actor_id=partition, name=head_name(self._scope, vid), value=raw
                )
                and head.parts
            ):
                db.batch_delete(
                    actor_id=partition, names=body_names(self._scope, vid, head.parts)
                )

    def _delete_version(
        self, db: Any, partition: str, version_id: str, head: Head
    ) -> None:
        """Head first, then bodies: a reader racing it sees no version, or
        one whose join fails its length or digest check."""
        db.batch_delete(actor_id=partition, names=[head_name(self._scope, version_id)])
        if head.parts:
            db.batch_delete(
                actor_id=partition,
                names=body_names(self._scope, version_id, head.parts),
            )

    # -- reading --

    def all(
        self, limit: int | None = None, *, before: str | None = None
    ) -> list[VersionInfo]:
        """Versions newest first, without content and without reading a
        body row.

        Without ``limit``, every version. With ``limit`` (1 to 1,000), at
        most that many, reading about that many head rows; with ``before``
        (a version id, also one removed since), those older than it. Ids
        follow take order, so ``before=page[-1].id`` pages back; a page
        shorter than ``limit`` is the end. A listing without ``before``
        repairs a marker that lags the heads; one with it never writes.

        Raises:
            ValueError: ``limit`` not an int from 1 to 1,000, ``before``
                malformed, or ``before`` without ``limit``.
            VersionHeadsUnreadable: a run of malformed head rows longer
                than a bounded read covers (at least about 1,000) stopped it.
        """
        if limit is not None and (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= HEAD_PAGE_MAX
        ):
            raise ValueError(f"limit is an int from 1 to {HEAD_PAGE_MAX}")
        if before is not None:
            if limit is None:
                raise ValueError("before= pages a limited listing: pass limit=")
            before = _validate_id(before)
        _settings, db, partition = self._ready()
        if limit is None:
            heads = self._heads(db, partition)
            self._repair_if_lagging(db, partition, heads[-1] if heads else None)
            return [head.info(vid) for vid, head in reversed(heads)]
        page = self._newest_heads(db, partition, limit, before)
        if before is None:
            self._repair_if_lagging(db, partition, page[0] if page else None)
        return [head.info(vid) for vid, head in page]

    def _repair_if_lagging(
        self, db: Any, partition: str, newest: tuple[str, Head] | None
    ) -> None:
        """Repair the marker when it does not name ``newest`` (the newest
        stored head, or None)."""
        raw = db.get(actor_id=partition, name=self._marker_name())
        marker = None
        if raw is not None:
            try:
                marker = parse_marker(raw)
            except ValueError:
                marker = None
        expected = _newest_of(newest[1], newest[0]) if newest else None
        lags = (marker is None and newest is not None) or (
            marker is not None
            and marker.newest != expected
            and (newest or marker.renaming_to is None)
        )
        if lags:
            self._upkeep(db, partition)

    def get(self, ref: str | int) -> Version:
        """A version with its content, by id or by ``-x`` (``-1`` is the
        newest). ``-x`` reads about ``x`` heads, so a large ``x`` from
        outside should be capped by the caller.

        Raises:
            ValueError: ``0``, a positive number, a bool or a malformed id.
            VersionNotFound: no such version.
            VersionHeadsUnreadable: ``-x`` met a run of malformed head rows
                longer than a bounded read covers. Not a ``LookupError``
                on purpose: the version may exist but could not be reached.
        """
        _settings, db, partition = self._ready()
        version_id = self._resolve(db, partition, ref)
        found = self._read_head(db, partition, version_id)
        if found is None:
            raise self._not_found(ref)
        head = found[1]
        content = self._content(db, partition, version_id, head)
        info = head.info(version_id)
        return Version(**info.__dict__, content=content)

    def __iter__(self) -> Iterator[Version]:
        """Every version with its content, newest first, one content in
        memory at a time (a full listing: ``all()`` without a limit). A
        version removed meanwhile is skipped."""
        for info in self.all():
            try:
                yield self.get(info.id)
            except VersionNotFound:
                continue

    # -- removing --

    def remove(self, version_id: str) -> None:
        """Remove one version by its id; the others keep their ids, and
        ``-x`` closes the gap.

        Raises:
            ValueError: ``-x`` or a malformed id.
            VersionNotFound: no such version.
        """
        _settings, db, partition = self._ready()
        version_id = _validate_id(version_id)
        found = self._read_head(db, partition, version_id)
        if found is None:
            name = head_name(self._scope, version_id)
            if db.get(actor_id=partition, name=name) is None:
                raise self._not_found(version_id)
            # A head that does not parse: removed by its id, with whatever
            # body rows carry that id.
            prefix = body_prefix(self._scope, version_id)
            bodies = (
                db.get_range(
                    actor_id=partition,
                    lower=prefix,
                    upper=upper_of(prefix),
                    keys_only=True,
                )
                or {}
            )
            db.batch_delete(actor_id=partition, names=[name, *sorted(bodies)])
        else:
            self._delete_version(db, partition, version_id, found[1])
        self._upkeep(db, partition)

    def remove_all(self, *, up_to: str | None = None) -> int:
        """Remove every version of the item (pinned ones too) and leave its
        current value; return how many versions went. Body rows no head
        names go too once they are 15 minutes old (a take in flight). The
        marker goes last, conditionally, so a take that landed meanwhile
        stays listed.

        With ``up_to`` (4.2; a value ``mint_cutoff`` returned): only the
        versions whose id is at or below it, pinned ones too, and every
        body row at or below it whatever its age; the versions above stay,
        the marker names the newest of them or goes when none remains, and
        only the rows at or below are read. Heads go before bodies, so a
        removal cut short lists no version without its content and a repeat
        finishes.

        Raises:
            ValueError: ``up_to`` is no cut-off: malformed, above the
                actor's floor, or no cut-off was minted for the actor.
        """
        _settings, db, partition = self._ready()
        if up_to is None:
            return self._remove_all(db, partition)
        up_to = self._store._check_cutoff(up_to)
        return self._remove_up_to(db, partition, up_to)

    def _remove_up_to(self, db: Any, partition: str, up_to: str) -> int:
        """Every row of the item at or below ``up_to`` (checked), by id."""
        hp = head_prefix(self._scope)
        heads = (
            db.get_range(
                actor_id=partition,
                lower=hp,
                upper=head_name(self._scope, up_to),
                keys_only=True,
            )
            or {}
        )
        bodies = (
            db.get_range(
                actor_id=partition,
                lower=f"v/{self._scope}/c/",
                upper=upper_of(body_prefix(self._scope, up_to)),
                keys_only=True,
            )
            or {}
        )
        removed = sum(1 for n in heads if GEN_RE.match(n[len(hp) :]))
        _delete_rows_heads_first(db, partition, [*heads, *bodies])
        self._sync_marker(db, partition)
        return removed

    def _remove_all(self, db: Any, partition: str) -> int:
        raw = db.get(actor_id=partition, name=self._marker_name())
        prefix = item_prefix(self._scope)
        names = list(
            (
                db.get_range(
                    actor_id=partition,
                    lower=prefix,
                    upper=upper_of(prefix),
                    keys_only=True,
                )
                or {}
            ).keys()
        )
        heads = [n for n in names if n.startswith(head_prefix(self._scope))]
        doomed = self._rows_to_sweep(
            names, {n[len(head_prefix(self._scope)) :] for n in heads}
        )
        if doomed:
            db.batch_delete(actor_id=partition, names=doomed)
        if raw is not None:
            if not db.delete_if_value_equals(
                actor_id=partition, name=self._marker_name(), value=raw
            ):
                self._upkeep(db, partition)
        return len(heads)

    def _rows_to_sweep(self, names: Any, versions: set[str]) -> list[str]:
        """Of the item's row ``names``: the heads and bodies of ``versions``,
        and body rows no head names whose id is older than the grace."""
        prefix = item_prefix(self._scope)
        heads = {
            n[len(head_prefix(self._scope)) :]
            for n in names
            if n.startswith(head_prefix(self._scope))
        }
        doomed_heads: list[str] = []
        doomed_bodies: list[str] = []
        for name in names:
            kind, _sep, tail = name[len(prefix) :].partition("/")
            vid = tail.split("/", 1)[0]
            if vid in versions:
                (doomed_heads if kind == "h" else doomed_bodies).append(name)
            elif kind == "c" and vid not in heads and _old_enough(vid):
                doomed_bodies.append(name)
        # Heads first, then bodies (as _delete_version): a reader racing it,
        # or a fault between the two, sees no version rather than a head
        # whose join fails.
        return sorted(doomed_heads) + sorted(doomed_bodies)

    # -- pins --

    def pin(self, version_id: str) -> None:
        """Keep a version past every trim, until ``unpin``, ``remove`` or a
        purge.

        Raises:
            ValueError: ``-x`` or a malformed id.
            VersionNotFound: no such version.
            DbContention: the head kept changing (five lost compares);
                nothing changed, repeat the call.
        """
        self._set_pin(version_id, True)

    def unpin(self, version_id: str) -> None:
        """Let the limit trim a version again. Raises as ``pin``."""
        self._set_pin(version_id, False)

    def _set_pin(self, version_id: str, pinned: bool) -> None:
        _settings, db, partition = self._ready()
        version_id = _validate_id(version_id)
        name = head_name(self._scope, version_id)
        for attempt in range(CONTENTION_TRIES):
            if attempt:
                _contention_pause()
            found = self._read_head(db, partition, version_id)
            if found is None:
                raise self._not_found(version_id)
            raw, head = found
            if head.pin == pinned:
                return
            head.pin = pinned
            if db.set_if_value_equals(
                actor_id=partition, name=name, expected=raw, value=encode_head(head)
            ):
                return
        raise DbContention(
            f"version {'pin' if pinned else 'unpin'}", self._store.actor_id
        )


class ItemVersions(_History):
    """The versions of a property or an attribute."""

    def take(
        self,
        content: Any = CURRENT,
        *,
        metadata: dict[str, Any] | None = None,
        max_versions: int | None = None,
        timestamp: datetime | None = None,
        pinned: bool = False,
    ) -> VersionInfo:
        """Store a version: ``content``, or the item's current value read
        from the store when none is passed.

        ``max_versions`` replaces the app-wide limit for this take. When the
        versions the take read before storing its own were at or over the
        limit, it then removes the unpinned versions older than the newest N,
        never the one it wrote (a trim that fails is logged and the next take
        trims); takes that overlap below the limit can leave more than
        N until the next take. ``timestamp`` (timezone-aware) is the time the content
        is from; order is still the order of the takes. ``pinned`` keeps the
        version past every trim.

        Raises:
            VersioningNotConfigured: versioning is off.
            NothingToVersion: no content passed and the item does not exist.
            ValueError: content a write would store as a delete (any falsy
                value for an attribute, ``None`` and ``""`` for a property),
                content that is not a JSON value, metadata that is not a JSON
                object of at most 4 KB, a ``max_versions`` below 1 or a bool,
                a naive timestamp.
            VersionTooLarge: content over ``max_bytes``, or more than the
                item's own row can hold on this backend.
            DbError: a store fault before the version was stored.
        """
        settings, db, _partition = self._ready()
        if content is CURRENT:
            content = self._current(db)
            if content is None:
                raise NothingToVersion(
                    f"{self._names!r} has no current value to version",
                    item=self._names,
                )
        self._check_content(content)
        clean, text = self._prepare_content(content)
        self._check_row_fits(db, settings, clean)
        return self._take(
            clean,
            text,
            metadata=metadata,
            position=None,
            list_name=None,
            max_versions=max_versions,
            timestamp=timestamp,
            pinned=pinned,
        )

    def _current(self, db: Any) -> Any:
        """The current value, from the store (never an instance cache). An
        expired attribute is absent."""
        if self._kind == "p":
            return db.get(actor_id=self._store.actor_id, name=self._names[0])
        from .db import get_attribute

        row = get_attribute(self._store._config).get_attr_strict(
            actor_id=self._store.actor_id, bucket=self._names[0], name=self._names[1]
        )
        if not row:
            return None
        data = row.get("data")
        return data if data else None

    def _check_content(self, content: Any) -> None:
        if self._kind == "p":
            if content is None or content == "":
                raise ValueError(
                    f"A version of property {self._names[0]!r} cannot hold "
                    f"{content!r}: written back, it would delete the property"
                )
            return
        if not content:
            raise ValueError(
                f"A version of attribute {self._names!r} cannot hold "
                f"{content!r}: written back, it would delete the attribute"
            )

    def _check_row_fits(self, db: Any, settings: Any, clean: Any) -> None:
        cap = getattr(type(db), "MAX_ROW_BYTES", None)
        if not isinstance(cap, int):
            return
        if self._kind == "p":
            from .db.utils import serialize_property_value

            encoded = serialize_property_value(clean) or ""
            size = len(encoded.encode("utf-8")) + len(self._names[0].encode("utf-8"))
        else:
            size = len(json.dumps(clean).encode("utf-8")) + sum(
                len(n.encode("utf-8")) for n in self._names
            )
        if size + _ROW_OVERHEAD_BYTES > cap:
            raise VersionTooLarge(
                f"Version content of {self._names!r} is more than the item's "
                f"row holds on this backend ({cap} bytes)",
                item=self._names,
            )

    def delete_with_versions(self) -> None:
        """Delete the item and every version of it. The item's delete is
        sent only when the store holds a value, so a repeat after a fault
        finishes and sends no second delete diff."""
        _settings, db, partition = self._ready()
        if self._current(db) is not None:
            if self._kind == "p":
                if self._store._property_store is not None:
                    del self._store._property_store[self._names[0]]
                else:
                    from .property import PropertyStore as CoreStore

                    CoreStore(
                        actor_id=self._store.actor_id, config=self._store._config
                    )[self._names[0]] = None
            else:
                from .attribute import Attributes

                Attributes(
                    actor_id=self._store.actor_id,
                    bucket=self._names[0],
                    config=self._store._config,
                ).delete_attr(self._names[1])
        self._remove_all(db, partition)


class ElementVersions(_History):
    """The versions filed under a list element's key."""

    def take(
        self,
        content: Any,
        *,
        metadata: dict[str, Any] | None = None,
        position: int | None = None,
        list_name: str | None = None,
        max_versions: int | None = None,
        timestamp: datetime | None = None,
        pinned: bool = False,
    ) -> VersionInfo:
        """Store ``content`` (the element as the application passes it) with
        the ``position`` and ``list_name`` it had. Limits, timestamp and pins
        as for ``ItemVersions.take``.

        Raises:
            VersionRenamePending: the key's history is being renamed.
            VersionTooLarge: content over ``max_bytes``. An element version
                is not held to a row's size: the list spans a large element.
            ValueError, DbError: as ``ItemVersions.take``.
        """
        if position is not None and (
            isinstance(position, bool) or not isinstance(position, int)
        ):
            raise ValueError("position must be an int or None")
        if list_name is not None:
            _validate_name(list_name, "list_name")
        clean, text = self._prepare_content(content)
        return self._take(
            clean,
            text,
            metadata=metadata,
            position=position,
            list_name=list_name,
            max_versions=max_versions,
            timestamp=timestamp,
            pinned=pinned,
        )

    def remove(self, version_id: str) -> None:
        """As ``ItemVersions.remove``; refused while the key's history is
        being renamed (``VersionRenamePending``): the version may already be
        copied to the new key."""
        _settings, db, partition = self._ready()
        self._refuse_pending_rename(db, partition)
        super().remove(version_id)

    def _set_pin(self, version_id: str, pinned: bool) -> None:
        _settings, db, partition = self._ready()
        self._refuse_pending_rename(db, partition)
        super()._set_pin(version_id, pinned)

    def remove_all(self, *, up_to: str | None = None) -> int:
        """As ``ItemVersions.remove_all``, ``up_to`` included.

        Raises:
            VersionRenamePending: the key's history is being renamed; finish
                the rename (repeat it), then remove under the new key.
            ValueError: ``up_to`` is no cut-off.
        """
        _settings, db, partition = self._ready()
        if up_to is not None:
            up_to = self._store._check_cutoff(up_to)
        self._refuse_pending_rename(db, partition)
        if up_to is None:
            return self._remove_all(db, partition)
        return self._remove_up_to(db, partition, up_to)

    def _remove_checked_cutoff(self, up_to: str) -> int:
        """A removal by prefix: ``up_to`` was checked once for the call."""
        _settings, db, partition = self._ready()
        self._refuse_pending_rename(db, partition)
        return self._remove_up_to(db, partition, up_to)

    def _refuse_pending_rename(self, db: Any, partition: str) -> None:
        raw = db.get(actor_id=partition, name=self._marker_name())
        if raw is None:
            return
        try:
            pending = parse_marker(raw).renaming_to
        except ValueError:
            return
        if pending is not None:
            raise VersionRenamePending(
                f"The history of {self._names!r} is being renamed to "
                f"{pending!r}; repeat rename() to finish it",
                pending_key=pending,
                item=self._names,
            )

    def rename(self, new_key: str) -> int:
        """Move every version to ``new_key``, with its id, timestamp, digest
        and pin; return how many moved.

        The new key is first recorded in the old key's marker, so a repeat
        after a fault resumes; each version is copied (bodies, head) before
        the old key's rows go, so every version is under at least one key at
        any time.

        A key that holds no versions returns 0, also when ``new_key`` has
        versions: a repeat of a rename that finished is not an error. A
        pending rename to another key is refused first.

        Raises:
            ValueError: an invalid key, or the key itself.
            VersionKeyExists: ``new_key`` has versions and this key holds
                some too.
            VersionRenamePending: a rename to another key is pending.
            DbContention: the record lost five compares; nothing copied.
        """
        _settings, db, partition = self._ready()
        new_key = _validate_name(new_key, "element key")
        if new_key == self._names[-1]:
            raise ValueError("rename() needs a key other than the current one")
        target = ElementVersions(self._store, self._kind, (*self._names[:-1], new_key))
        marker = self._marker_name()
        # 1. The record.
        fresh = False
        for attempt in range(CONTENTION_TRIES + 1):
            if attempt == CONTENTION_TRIES:
                raise DbContention("version rename", self._store.actor_id)
            if attempt:
                _contention_pause()
            raw = db.get(actor_id=partition, name=marker)
            current = parse_marker(raw) if raw is not None else None
            if current is not None and current.renaming_to is not None:
                if current.renaming_to != new_key:
                    raise VersionRenamePending(
                        f"The history of {self._names!r} is being renamed to "
                        f"{current.renaming_to!r}",
                        pending_key=current.renaming_to,
                        item=self._names,
                    )
                break  # resume
            if not self._head_ids(db, partition):
                # Nothing to move, whatever the new key holds: a repeat of a
                # rename that finished, or a key never versioned. A marker
                # left without heads goes.
                if current is not None:
                    self._upkeep(db, partition)
                return 0
            if target._head_ids(db, partition):
                raise VersionKeyExists(
                    f"Key {new_key!r} already has versions", item=target.item
                )
            if current is None:
                record = Marker(
                    item=list(self._names), newest=None, renaming_to=new_key
                )
                if db.create_if_not_exists(
                    actor_id=partition, name=marker, value=encode_marker(record)
                ):
                    fresh = True
                    break
                continue
            current.renaming_to = new_key
            if db.set_if_value_equals(
                actor_id=partition,
                name=marker,
                expected=raw,
                value=encode_marker(current),
            ):
                fresh = True
                break
        if fresh and target._head_ids(db, partition):
            # A take on the target landed between the check above and the
            # record: refuse, and take the record back.
            self._withdraw_record(db, partition, new_key)
            raise VersionKeyExists(
                f"Key {new_key!r} already has versions", item=target.item
            )
        # 2 and 3. Copy each version (bodies, head), then remove only what
        # was copied; read the old key again until it holds no head that
        # was not copied (a take that slipped past the record). The old
        # marker goes last, conditionally: a take that lands after it is
        # gone stays under the old key, listed.
        moved: set[str] = set()
        copied = 0
        for round_number in range(CONTENTION_TRIES):
            if round_number:
                _contention_pause()
            pending = [vid for vid in self._head_ids(db, partition) if vid not in moved]
            for vid in pending:
                outcome = self._copy_to(db, partition, target, vid)
                if outcome == "copied":
                    copied += 1
                if outcome != "wait":
                    moved.add(vid)  # copied, or removed meanwhile
            target._upkeep(db, partition)
            self._remove_copied(db, partition, moved)
            if any(vid not in moved for vid in self._head_ids(db, partition)):
                continue
            raw = db.get(actor_id=partition, name=marker)
            if raw is None or db.delete_if_value_equals(
                actor_id=partition, name=marker, value=raw
            ):
                return copied
        logger.warning(
            "VERSION_MARKER_CONTENTION: the rename of %r to %r is unfinished "
            "(%d copied; versions still arriving or the old marker kept "
            "changing); repeat rename() to finish it.",
            self._names,
            new_key,
            copied,
        )
        raise DbContention("version rename", self._store.actor_id)

    def _remove_copied(self, db: Any, partition: str, moved: set[str]) -> None:
        """Delete the old key's rows of the versions in ``moved``, and body
        rows no head names once they are past the grace (a take in flight
        writes its bodies first)."""
        prefix = item_prefix(self._scope)
        names = (
            db.get_range(
                actor_id=partition, lower=prefix, upper=upper_of(prefix), keys_only=True
            )
            or {}
        )
        doomed = self._rows_to_sweep(list(names), moved)
        if doomed:
            db.batch_delete(actor_id=partition, names=doomed)

    def _withdraw_record(self, db: Any, partition: str, new_key: str) -> None:
        """Take a rename's record back, within the contention budget."""
        marker = self._marker_name()
        for attempt in range(CONTENTION_TRIES):
            if attempt:
                _contention_pause()
            raw = db.get(actor_id=partition, name=marker)
            if raw is None:
                return
            current = parse_marker(raw)
            if current.renaming_to != new_key:
                return
            if current.newest is None and not self._head_ids(db, partition):
                if db.delete_if_value_equals(
                    actor_id=partition, name=marker, value=raw
                ):
                    return
                continue
            current.renaming_to = None
            if db.set_if_value_equals(
                actor_id=partition,
                name=marker,
                expected=raw,
                value=encode_marker(current),
            ):
                return
        logger.warning(
            "VERSION_MARKER_CONTENTION: the rename record of %r to %r could not "
            "be taken back; takes under %r raise VersionRenamePending until it "
            "is. Do not repeat the rename while %r holds versions of its own: "
            "remove them first, or repeat it to merge the two histories.",
            self._names,
            new_key,
            self._names[-1],
            new_key,
        )

    def _copy_to(
        self, db: Any, partition: str, target: ElementVersions, vid: str
    ) -> str:
        """Copy one version to ``target``: ``"copied"``; ``"gone"`` when its
        head was removed meanwhile; ``"wait"`` when its bodies are not all
        there yet and its id is within the grace (a take in flight). A head
        that does not parse, or one whose bodies are missing past the grace,
        is copied as it is: it was already unreadable."""
        name = head_name(self._scope, vid)
        raw = db.get(actor_id=partition, name=name)
        if raw is None:
            return "gone"
        try:
            head = parse_head(raw)
        except ValueError:
            db.set(actor_id=partition, name=head_name(target._scope, vid), value=raw)
            return "copied"
        copied_head = Head(**{**head.__dict__, "item": list(target.item)})
        if db.get(
            actor_id=partition, name=head_name(target._scope, vid)
        ) == encode_head(copied_head) and target._content_present(
            db, partition, vid, copied_head
        ):
            return "copied"  # an earlier call copied it (a repeat after a fault)
        if head.parts:
            prefix = body_prefix(self._scope, vid)
            rows = (
                db.get_range(actor_id=partition, lower=prefix, upper=upper_of(prefix))
                or {}
            )
            names = body_names(self._scope, vid, head.parts)
            if any(n not in rows for n in names) and not _old_enough(vid):
                return "wait"
            for source, dest in zip(
                names, body_names(target._scope, vid, head.parts), strict=True
            ):
                if source in rows:
                    db.set(actor_id=partition, name=dest, value=rows[source])
        head.item = list(target.item)
        db.set(
            actor_id=partition,
            name=head_name(target._scope, vid),
            value=encode_head(head),
        )
        return "copied"


def library_bucket_check() -> Callable[[str], bool]:
    """Whether a bucket can have versions (tests and operator tooling)."""
    return _bucket_versionable
