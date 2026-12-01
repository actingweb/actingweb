"""Size limits and the envelope codec for property-list items.

Pure: nothing here imports ``actingweb.db`` or ``actingweb.property_list``,
so ``actingweb.config`` can read the defaults without pulling in a backend,
and the codec is list-agnostic (row-name prefixes are arguments).

**The envelope.** A v2 list item's raw stored value is either the item's
JSON (every row written before 4.0, and every item at or under the span
threshold) or an *envelope*: a JSON object whose **first** key is
``"__aw_env": 1``, with optional ``key`` and ``tok`` (the keyed-append hash
and writer token), ``span`` (``{"gen", "parts", "bytes", "sha256"}``, and
``head`` when the list declares head fields: the item's encoded value lives
in body rows), ``v`` (the item, absent when ``span`` is present) and
``need`` (the features a later version stored the item with; see below).
Fields this version does not know are kept in ``Envelope.extra`` and
carried across a rewrite. ``span`` is rebuilt from its own fields on every
body write: a member of it this version does not know is dropped, never
carried. ``span.head`` (4.0.0) holds the declared scalar fields of the item
as hints (see "Head fields" below); a head that carries it is written with
``ensure_ascii=False``, every other head as 4.0.0rc4 writes it.

**Stored-format rule (4.0).** A later 4.x that changes how an item is
stored names the change in ``need`` (a list of 1 to 8 names, each
``[a-z0-9_-]{1,32}``). This version implements none
(``IMPLEMENTED_NEEDS``), so an item with any ``need`` raises
``NewerFormatError``: it is not malformed and is never removed or
rewritten by this version. ``need`` is checked first, before any other
field, so a later version may change any other field's shape under it.
A later version never reuses a field this one ignores for something a
writer must maintain. A member of the envelope's ``span`` object is not
such a field: every 4.0 process rebuilds ``span`` on a body write and drops
members it does not know (which is why ``span.head`` needs no ``need``).

**The side partition.** Body rows (and, from the keyed append, key rows)
live under the partition key ``aux_partition(actor_id)`` =
``f"{actor_id}$aux"``, named ``list:{name}-$span-{gen}-p{part:04d}`` and
``list:{name}-$key-{hash}``. Every per-actor read the library makes is
scoped to the actor's own partition, so no dump or range read of it ever
returns a body byte.
"""

import hashlib
import json
import math
import re
import secrets
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

# The largest encoded item, in bytes, that is stored as one row on a backend
# with a row cap. DynamoDB counts attribute names plus values against
# 409,600 bytes; the actor id, the row name (``list:`` + list name + ``-#`` +
# a rank of up to 180 characters) and the three attribute names leave more
# than 19 KB of headroom at 390,000 for any list name under about 19,000
# characters. This is also the upper bound a configured threshold may take.
SPAN_THRESHOLD_DEFAULT = 390_000

# The largest piece of an encoded item written to one body row (Phase 2).
SPAN_PART_BYTES = 390_000

# The default ceiling on one item's encoded size where a row cap exists:
# 2 MiB (4.0; 4 MiB in 4.0.0rc1). Derived from what the library itself does
# per item (about 6 body rows to write, about half the 1,056 strongly
# consistent read units a 4 MiB item costs to resolve on DynamoDB, roughly
# four copies of the value in memory while a request handles it), never from
# a platform's payload limit. Raising it later strands nothing; lowering it
# later would leave stored items over the ceiling.
ITEM_MAX_BYTES_DEFAULT = 2 * 2**20


def encoded_size(value_str: str) -> int:
    """The size, in bytes, that ``value_str`` occupies in storage.

    Items are encoded with ``json.dumps`` and its default
    ``ensure_ascii=True``, so the value is ASCII and this equals
    ``len(value_str)``; non-ASCII text costs up to six bytes per character
    (``\\uXXXX``). The ``str(item)`` fallback for a value ``json`` cannot
    encode may hold non-ASCII text, which is why this measures UTF-8 bytes
    rather than characters.
    """
    return len(value_str.encode("utf-8", "surrogatepass"))


def default_limits(max_row_bytes: Any) -> tuple[int | None, int | None]:
    """The ``(span_threshold, max_bytes)`` defaults for a backend whose
    ``DbProperty.MAX_ROW_BYTES`` is ``max_row_bytes``.

    An ``int`` (a backend with a row cap) gives ``(390_000, 2 MiB)``;
    anything else, including ``None`` and an absent attribute, gives
    ``(None, None)``: never span, no ceiling.
    """
    if isinstance(max_row_bytes, int) and not isinstance(max_row_bytes, bool):
        return SPAN_THRESHOLD_DEFAULT, ITEM_MAX_BYTES_DEFAULT
    return None, None


def validate_span_threshold(value: Any) -> int | None:
    """Return ``value`` if it is a valid span threshold, else raise.

    ``None`` turns spanning off. Otherwise an ``int`` with
    ``0 < value <= 390_000`` (a ``bool`` is refused).
    """
    if value is None:
        return None
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 0 < value <= SPAN_THRESHOLD_DEFAULT
    ):
        raise ValueError(
            f"list_item_span_threshold must be None or an integer from 1 to "
            f"{SPAN_THRESHOLD_DEFAULT}, got {value!r}"
        )
    return value


def validate_max_bytes(value: Any) -> int | None:
    """Return ``value`` if it is a valid item ceiling, else raise.

    ``None`` removes the ceiling. Otherwise a positive ``int`` (a ``bool``
    is refused).
    """
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(
            f"list_item_max_bytes must be None or a positive integer, got {value!r}"
        )
    return value


def validate_limit_pair(span_threshold: int | None, max_bytes: int | None) -> None:
    """Raise unless ``span_threshold <= max_bytes <= span_threshold * 9999``
    when both are set: an item at the ceiling must fit in the 9,999 body
    rows a span can name (each at most the threshold)."""
    if span_threshold is not None and max_bytes is not None:
        if max_bytes < span_threshold:
            raise ValueError(
                f"list_item_max_bytes ({max_bytes}) must be at least "
                f"list_item_span_threshold ({span_threshold})"
            )
        if max_bytes > span_threshold * MAX_PARTS:
            raise ValueError(
                f"list_item_max_bytes ({max_bytes}) is more than {MAX_PARTS} "
                f"body rows of list_item_span_threshold ({span_threshold}); "
                f"raise the threshold or lower the ceiling"
            )


# --- The envelope ---------------------------------------------------------

ENVELOPE_MARKER = "__aw_env"
# What every envelope's raw value starts with: json.dumps() of a dict whose
# first key is the marker. parse() and the encode refusal pin the same rule.
_ENVELOPE_PREFIX = '{"' + ENVELOPE_MARKER + '"'

# The side partition and its row shapes.
AUX_SUFFIX = "$aux"
GEN_RE = re.compile(r"^\d{13}-[0-9a-f]{16}\Z")
SPAN_ROW_RE = re.compile(r"^\d{13}-[0-9a-f]{16}-p\d{4}\Z")
KEY_ROW_RE = re.compile(r"^[0-9a-f]{64}\Z")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")


def value_digest(value_str: str) -> str:
    """The SHA-256 (hex) a span records for its joined body value."""
    return hashlib.sha256(value_str.encode("utf-8", "surrogatepass")).hexdigest()


MAX_PARTS = 9999

# The fields parse() understands; anything else rides in Envelope.extra.
_KNOWN_FIELDS = frozenset({ENVELOPE_MARKER, "key", "tok", "span", "v", "need"})

# The ``need`` names this version implements: none (4.0).
IMPLEMENTED_NEEDS: frozenset[str] = frozenset()
_NEED_NAME_RE = re.compile(r"^[a-z0-9_-]{1,32}\Z")
_MAX_NEEDS = 8


class EnvelopeError(ValueError):
    """A stored value starts like an envelope but is not a valid one.
    ``property_list`` maps it to ``ListItemSpanError`` before any read."""


class NewerFormatError(Exception):
    """A stored envelope names, in ``need``, a feature this version does not
    implement: a later 4.x wrote it. Not an ``EnvelopeError``: the item is
    not malformed, and nothing that removes or repairs malformed heads may
    touch it. ``needs`` holds the names this version lacks."""

    def __init__(self, needs: tuple[str, ...]) -> None:
        self.needs = needs
        super().__init__(
            f"stored by a later version (needs {', '.join(needs)}); upgrade "
            "the library to read it"
        )


@dataclass(frozen=True)
class SpanInfo:
    """Where a spanned item's encoded value lives: ``parts`` body rows of
    generation ``gen``, ``bytes`` bytes in all, whose SHA-256 is ``sha256``
    (hex; ``None`` on an envelope written without one).

    ``head`` holds the item's declared head fields as ``(name, value)``
    pairs (``None``: the span carries no head; ``()``: a head with no field
    stored), ``head_absent`` the declared names the item did not have and
    ``head_cut`` the names cut for the bound (see ``head_view()``)."""

    gen: str
    parts: int
    bytes: int
    sha256: str | None = None
    head: tuple[tuple[str, Any], ...] | None = None
    head_absent: tuple[str, ...] = ()
    head_cut: tuple[str, ...] = ()


_NO_VALUE: Any = object()


@dataclass(frozen=True)
class Envelope:
    """A parsed envelope. ``value`` is the item itself (``_NO_VALUE`` when
    the item spans: read it through ``span``)."""

    key: str | None = None
    tok: str | None = None
    span: SpanInfo | None = None
    value: Any = _NO_VALUE
    extra: dict[str, Any] = field(default_factory=dict)
    need: tuple[str, ...] = ()

    @property
    def has_value(self) -> bool:
        return self.value is not _NO_VALUE


def looks_like_envelope(raw: Any) -> bool:
    """True if ``raw`` begins the way every envelope does. A plain item can
    only begin this way if it predates 4.0 (encoding refuses it since)."""
    return isinstance(raw, str) and raw.startswith(_ENVELOPE_PREFIX)


def _envelope_obj(raw: Any) -> dict[str, Any] | None:
    """Decode ``raw`` once and classify it.

    ``None``: a plain item. That is anything not starting with the marker,
    and a valid JSON object whose marker value is anything but the int
    ``1`` (a pre-4.0 user item such as ``{"__aw_env": "x", ...}`` or
    ``{"__aw_env": 2, ...}``, which reads as itself: no other envelope
    format exists). A dict: an envelope with the marker ``1``, to validate
    further.

    Raises:
        EnvelopeError: The value starts with the marker but is not valid
            JSON. A stored user item is always valid JSON, so this is a
            damaged library envelope, reported as malformed rather than
            served as an item.
    """
    if not looks_like_envelope(raw):
        return None
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as e:
        raise EnvelopeError(f"envelope is not valid JSON: {e.msg}") from None
    if not isinstance(obj, dict) or not obj or next(iter(obj)) != ENVELOPE_MARKER:
        return None
    marker = obj[ENVELOPE_MARKER]
    if not isinstance(marker, int) or isinstance(marker, bool) or marker != 1:
        return None
    return obj


def carries_library_marker(raw: Any) -> bool:
    """True if ``raw`` is a valid JSON object whose first key is the
    envelope marker with exactly the value ``1``: something this library
    wrote as an envelope (even if a later field is now damaged), and so
    safe for the span sweep to remove when it is malformed. A head that is
    not valid JSON is reported but never removed."""
    try:
        return _envelope_obj(raw) is not None
    except EnvelopeError:
        return False


# A body generation named anywhere in a raw head, for heads that do not
# parse: their bodies are kept by the orphan sweep so a repair can recover
# them.
GEN_IN_RAW_RE = re.compile(r'"gen"\s*:\s*"(\d{13}-[0-9a-f]{16})"')


def parse(raw: Any) -> Envelope | None:
    """Parse a raw stored value. ``None`` means a plain item (decode it as
    JSON); an ``Envelope`` means read the item through it.

    See ``_envelope_obj`` for what is plain: a pre-4.0 user item that
    merely starts like an envelope (a marker other than the int ``1``)
    reads as that item.

    Raises:
        EnvelopeError: ``raw`` starts like an envelope but is damaged
            (invalid JSON), or carries the marker ``1`` and is malformed: ``span`` with ``parts`` not an int from 1
            to 9999, ``gen`` not of the gen shape, ``bytes`` not a
            non-negative int or ``sha256`` not 64 hex characters,
            ``key``/``tok`` not strings, or neither ``v`` nor ``span``.
    """
    obj = _envelope_obj(raw)
    if obj is None:
        return None
    # First, before any other field: a later version may change another
    # field's shape under a need this one does not implement.
    need = _parse_need(obj)
    missing = tuple(n for n in need if n not in IMPLEMENTED_NEEDS)
    if missing:
        raise NewerFormatError(missing)
    key = obj.get("key")
    tok = obj.get("tok")
    if key is not None and not isinstance(key, str):
        raise EnvelopeError("envelope key is not a string")
    if tok is not None and not isinstance(tok, str):
        raise EnvelopeError("envelope tok is not a string")
    span: SpanInfo | None = None
    if "span" in obj:
        raw_span = obj["span"]
        if not isinstance(raw_span, dict):
            raise EnvelopeError("envelope span is not an object")
        gen = raw_span.get("gen")
        parts = raw_span.get("parts")
        size = raw_span.get("bytes")
        if not isinstance(gen, str) or not GEN_RE.match(gen):
            raise EnvelopeError("envelope span gen has the wrong shape")
        if (
            not isinstance(parts, int)
            or isinstance(parts, bool)
            or not 1 <= parts <= MAX_PARTS
        ):
            raise EnvelopeError("envelope span parts is not an int from 1 to 9999")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise EnvelopeError("envelope span bytes is not a non-negative int")
        digest = raw_span.get("sha256")
        if digest is not None and (
            not isinstance(digest, str) or not _SHA256_RE.match(digest)
        ):
            raise EnvelopeError("envelope span sha256 is not 64 hex characters")
        head, head_absent, head_cut = _parse_span_head(raw_span.get("head"))
        span = SpanInfo(
            gen=gen,
            parts=parts,
            bytes=size,
            sha256=digest,
            head=head,
            head_absent=head_absent,
            head_cut=head_cut,
        )
    if span is None and "v" not in obj:
        raise EnvelopeError("envelope carries neither v nor span")
    extra = {k: v for k, v in obj.items() if k not in _KNOWN_FIELDS}
    return Envelope(
        key=key,
        tok=tok,
        span=span,
        value=obj["v"] if ("v" in obj and span is None) else _NO_VALUE,
        extra=extra,
        need=need,
    )


def _parse_need(obj: dict[str, Any]) -> tuple[str, ...]:
    """The envelope's ``need``: ``()`` when absent.

    Raises:
        EnvelopeError: ``need`` is not a list of 1 to 8 names matching
            ``[a-z0-9_-]{1,32}`` (malformed, and so removable as such).
    """
    if "need" not in obj:
        return ()
    need = obj["need"]
    if (
        not isinstance(need, list)
        or not 1 <= len(need) <= _MAX_NEEDS
        or not all(isinstance(n, str) and _NEED_NAME_RE.match(n) for n in need)
    ):
        raise EnvelopeError("envelope need is not a list of 1 to 8 names")
    return tuple(need)


def wrap(
    *,
    value: Any = _NO_VALUE,
    key: str | None = None,
    tok: str | None = None,
    span: SpanInfo | None = None,
    extra: dict[str, Any] | None = None,
    need: tuple[str, ...] = (),
) -> str:
    """Encode an envelope, marker first. Exactly one of ``value`` and
    ``span`` is given. ``need``: for a later version's writer (and tests)."""
    if (value is _NO_VALUE) == (span is None):
        raise ValueError("an envelope carries exactly one of value and span")
    obj: dict[str, Any] = {ENVELOPE_MARKER: 1}
    if need:
        obj["need"] = list(need)
    for k, v in (extra or {}).items():
        if k not in _KNOWN_FIELDS:
            obj[k] = v
    if key is not None:
        obj["key"] = key
    if tok is not None:
        obj["tok"] = tok
    if span is not None:
        obj["span"] = {"gen": span.gen, "parts": span.parts, "bytes": span.bytes}
        if span.sha256 is not None:
            obj["span"]["sha256"] = span.sha256
        if span.head is not None:
            obj["span"]["head"] = _head_obj(span.head, span.head_absent, span.head_cut)
            # A head with fields is stored as UTF-8 (its bound counts UTF-8
            # bytes); a span without one is written exactly as 4.0.0rc4
            # writes it.
            return json.dumps(obj, ensure_ascii=False)
    else:
        obj["v"] = value
    return json.dumps(obj)


def _sanitize(text: str) -> str:
    """Replace lone surrogates the way the backends do before storing
    (``actingweb.db.utils.sanitize_json_data``), so a value is measured and
    split as it will be stored."""
    try:
        text.encode("utf-8", errors="strict")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", errors="replace").decode("utf-8", errors="replace")


def encode_item(item: Any) -> str:
    """Encode a list item for storage: ``json.dumps(item)``, or ``str(item)``
    (sanitised) for a value JSON cannot encode.

    Raises:
        ValueError: The item is a dict carrying the reserved key
            ``__aw_env``, or its encoding starts the way an envelope does
            (the ``str(item)`` fallback can produce that). Raised before any
            write, the way ``#`` is refused in list names.
    """
    return encode_item_checked(item)[0]


def encode_item_checked(item: Any) -> tuple[str, bool]:
    """``encode_item()``, and whether the encoding is the item's JSON
    (``False``: the ``str(item)`` fallback, which reads back as a string,
    so the item gets no head fields).

    Raises:
        ValueError: As ``encode_item()``.
    """
    if isinstance(item, dict) and ENVELOPE_MARKER in item:
        raise ValueError(
            f"List items may not carry the reserved key '{ENVELOPE_MARKER}' "
            f"(it marks the library's own storage envelope)"
        )
    is_json = True
    try:
        encoded = json.dumps(item)
    except (TypeError, ValueError):
        encoded = _sanitize(str(item))
        is_json = False
    if looks_like_envelope(encoded):
        raise ValueError(
            f"List item encodes to a value starting with the reserved "
            f"envelope marker '{ENVELOPE_MARKER}'"
        )
    return encoded, is_json


def split_parts(value_str: str, part_bytes: int) -> list[str]:
    """Split ``value_str`` into non-empty parts of at most ``part_bytes``
    UTF-8 bytes each, on character boundaries. ``"".join()`` of the result
    is ``value_str``.

    Raises:
        ValueError: ``part_bytes`` is below 4 (a character could not fit),
            the split would produce an empty part, or more than 9999 parts.
    """
    if part_bytes < 4:
        raise ValueError("part_bytes must be at least 4")
    if not value_str:
        raise ValueError("cannot split an empty value")
    parts: list[str] = []
    if value_str.isascii():
        parts = [
            value_str[i : i + part_bytes] for i in range(0, len(value_str), part_bytes)
        ]
    else:
        start = 0
        size = 0
        for i, ch in enumerate(value_str):
            ch_bytes = len(ch.encode("utf-8", "surrogatepass"))
            if size + ch_bytes > part_bytes:
                parts.append(value_str[start:i])
                start = i
                size = 0
            size += ch_bytes
        parts.append(value_str[start:])
    if any(not part for part in parts):
        raise ValueError("split produced an empty part")
    if len(parts) > MAX_PARTS:
        raise ValueError(f"an item may span at most {MAX_PARTS} parts")
    return parts


def join_parts(
    rows: dict[str, str], expected: list[str], size: int, sha256: str | None
) -> str | None:
    """Join body rows in the order ``expected`` names them, or ``None`` when
    a row is missing, the join is not ``size`` bytes, or (when ``sha256`` is
    given) its digest differs: a short or foreign body is never returned.
    Rows beyond ``expected`` are the caller's to judge."""
    if any(name not in rows for name in expected):
        return None
    joined = "".join(rows[name] for name in expected)
    if encoded_size(joined) != size:
        return None
    if sha256 is not None and value_digest(joined) != sha256:
        return None
    return joined


def new_gen() -> str:
    """A fresh body generation: ``{unix_ms:013d}-{16 hex}``. The timestamp
    lets the orphan sweep age a generation without reading it."""
    return f"{int(time.time() * 1000):013d}-{secrets.token_hex(8)}"


def gen_age_seconds(gen: str, now: float | None = None) -> float:
    """Seconds since ``gen`` was minted (from its timestamp)."""
    minted_ms = int(gen[:13])
    current = time.time() if now is None else now
    return current - minted_ms / 1000.0


def span_prefix(list_name: str, gen: str | None = None) -> str:
    """Row-name prefix of a list's body rows, or of one generation's."""
    base = f"list:{list_name}-$span-"
    return base if gen is None else f"{base}{gen}-"


def part_names(list_name: str, gen: str, parts: int) -> list[str]:
    """The body row names of one generation, in order."""
    prefix = span_prefix(list_name, gen)
    return [f"{prefix}p{i:04d}" for i in range(parts)]


def key_prefix(list_name: str) -> str:
    """Row-name prefix of a list's key rows."""
    return f"list:{list_name}-$key-"


def key_row_name(list_name: str, key_hash: str) -> str:
    return f"{key_prefix(list_name)}{key_hash}"


def aux_partition(actor_id: str) -> str:
    """The side partition key for ``actor_id``'s body and key rows.

    Raises:
        ValueError: ``actor_id`` contains ``$``, which would make two
            actors' side partitions indistinguishable from an actor id.
    """
    if "$" in actor_id:
        raise ValueError(
            f"Actor id {actor_id!r} contains '$', which is reserved for the "
            f"property-list side partition"
        )
    return actor_id + AUX_SUFFIX


# --- Head fields (4.0.0) ------------------------------------------------------
#
# A list can declare small top-level fields of its items
# (``ActingWebApp.with_list_head_fields()``). When such an item spans, the
# declared fields it has are stored in its head row, inside ``span``:
# ``"head": {"f": {name: scalar, ...}, "no": [absent names], "cut": [names
# cut for the bound]}`` (``no`` and ``cut`` only when non-empty). A body-free
# read returns them on the item's handle. They are hints: not covered by
# ``sha256``, never proof that the body exists, never used for identity or
# authorisation. Every 4.0 process rebuilds ``span`` from its own fields on a
# body write, so a process that does not know ``head`` (or has no
# declaration for the list) drops it and never carries a stale one.

# The bound on one head object, as UTF-8 bytes: the default and the most a
# declaration (and a reader) accepts.
HEAD_FIELDS_DEFAULT_BYTES = 1024
HEAD_FIELDS_MAX_BYTES = 4096
# The most names one declaration (and one stored head, ``f``, ``no`` and
# ``cut`` together) holds, and the longest name.
HEAD_FIELDS_MAX_NAMES = 32
HEAD_FIELD_NAME_MAX_CHARS = 64
# ``gen`` is refused as a field name: ``GEN_IN_RAW_RE`` finds a body
# generation by ``"gen": "<gen>"`` in a raw head that does not parse.
_RESERVED_FIELD_NAMES = frozenset({"gen"})


def _strict_utf8(text: str) -> bool:
    """Whether ``text`` encodes as UTF-8 without a lone surrogate (which
    the backends replace on store, so a head carrying one would not be
    stored as written)."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _is_head_scalar(value: Any) -> bool:
    """A value a head may carry: a JSON scalar (string, finite number,
    boolean, null)."""
    if value is None or isinstance(value, bool | int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, str):
        return _strict_utf8(value)
    return False


def _valid_field_name(name: Any) -> bool:
    return (
        isinstance(name, str)
        and 0 < len(name) <= HEAD_FIELD_NAME_MAX_CHARS
        and name not in _RESERVED_FIELD_NAMES
        and _strict_utf8(name)
    )


class HeadFields(dict[str, Any]):
    """A handle's head fields: a ``dict`` whose mutators raise
    ``TypeError``. A ``dict`` subclass (not ``MappingProxyType``) so a
    handle still copies, deep-copies, pickles and ``dataclasses.asdict()``s
    as before."""

    def _read_only(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise TypeError("head_fields is read-only")

    __setitem__ = _read_only
    __delitem__ = _read_only
    __ior__ = _read_only  # pyright: ignore[reportAssignmentType]
    clear = _read_only
    pop = _read_only  # pyright: ignore[reportAssignmentType]
    popitem = _read_only
    setdefault = _read_only  # pyright: ignore[reportAssignmentType]
    update = _read_only  # pyright: ignore[reportAssignmentType]

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (dict(self),))

    def __copy__(self) -> "HeadFields":
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> "HeadFields":
        del memo
        return self


# --- Declarations -------------------------------------------------------------


class _PatternTable:
    """Exact names and ``*``-terminated prefixes mapped to a value: an exact
    name wins, then the longest prefix."""

    __slots__ = ("_exact", "_prefixes")

    def __init__(self) -> None:
        self._exact: dict[str, Any] = {}
        self._prefixes: list[tuple[str, Any]] = []

    def add(self, pattern: str, value: Any) -> None:
        if pattern.endswith("*"):
            self._prefixes.append((pattern[:-1], value))
            self._prefixes.sort(key=lambda entry: len(entry[0]), reverse=True)
        else:
            self._exact[pattern] = value

    def get_or_add(self, pattern: str, factory: Any) -> Any:
        if pattern.endswith("*"):
            for prefix, value in self._prefixes:
                if prefix == pattern[:-1]:
                    return value
        elif pattern in self._exact:
            return self._exact[pattern]
        value = factory()
        self.add(pattern, value)
        return value

    def lookup(self, name: str) -> Any:
        if name in self._exact:
            return self._exact[name]
        for prefix, value in self._prefixes:
            if name.startswith(prefix):
                return value
        return None


def _check_pattern(pattern: Any, what: str) -> str:
    if not isinstance(pattern, str):
        raise ValueError(f"{what}: the pattern {pattern!r} is not a string")
    if "*" in pattern[:-1]:
        raise ValueError(
            f"{what}: the pattern {pattern!r} has '*' before its end; a "
            f"pattern is an exact name or a prefix ending in '*'"
        )
    return pattern


def _check_names(names: Any, where: str) -> tuple[str, ...]:
    if isinstance(names, str | bytes) or not isinstance(names, Sequence):
        raise ValueError(f"{where}: the fields must be a list of names, not {names!r}")
    checked = tuple(names)
    if not 0 < len(checked) <= HEAD_FIELDS_MAX_NAMES:
        raise ValueError(
            f"{where}: declare 1 to {HEAD_FIELDS_MAX_NAMES} fields, got {len(checked)}"
        )
    for name in checked:
        if not _valid_field_name(name):
            raise ValueError(
                f"{where}: the field name {name!r} is not a non-empty string "
                f"of at most {HEAD_FIELD_NAME_MAX_CHARS} characters other "
                f"than 'gen'"
            )
    if len(set(checked)) != len(checked):
        raise ValueError(f"{where}: a field name is repeated in {list(checked)!r}")
    return checked


def _check_fits(names: tuple[str, ...], max_bytes: int, where: str) -> None:
    """Refuse names whose head could never fit ``max_bytes``: the head of
    an item that has none of them (or has every one cut) names them all, at
    worst split between ``no`` and ``cut`` (both keys present: measured
    without ``no`` before the verification, N6, so a declaration at the
    bound could still store no head)."""
    shapes: list[dict[str, Any]] = [{"f": {}, "cut": list(names)}]
    if len(names) > 1:
        shapes.append({"f": {}, "no": [names[0]], "cut": list(names[1:])})
    skeleton = max(head_bytes(shape) for shape in shapes)
    if skeleton > max_bytes:
        raise ValueError(
            f"{where}: the names alone take {skeleton} bytes of a head, over "
            f"max_bytes ({max_bytes}); declare fewer or shorter names, or "
            f"raise max_bytes"
        )


def validate_head_field_max_bytes(value: Any) -> int:
    """Return ``value`` if it is a valid head bound (an ``int`` from 1 to
    4,096; a ``bool`` is refused), else raise ``ValueError``."""
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 0 < value <= HEAD_FIELDS_MAX_BYTES
    ):
        raise ValueError(
            f"with_list_head_fields: max_bytes must be an integer from 1 to "
            f"{HEAD_FIELDS_MAX_BYTES}, got {value!r}"
        )
    return value


class HeadFieldDeclarations:
    """Compiled head-field declarations (``with_list_head_fields()``).

    Patterns are compiled once, here: a lookup is a dict probe and a scan of
    the prefixes, longest first, with no per-name cache.
    """

    __slots__ = ("_property", "_attribute", "max_bytes")

    def __init__(self, max_bytes: int = HEAD_FIELDS_DEFAULT_BYTES) -> None:
        self._property = _PatternTable()
        self._attribute = _PatternTable()
        self.max_bytes = validate_head_field_max_bytes(max_bytes)

    @classmethod
    def compile(
        cls,
        *,
        property_lists: Mapping[str, Sequence[str]] | None = None,
        attribute_lists: Mapping[tuple[str, str], Sequence[str]] | None = None,
        max_bytes: int = HEAD_FIELDS_DEFAULT_BYTES,
    ) -> "HeadFieldDeclarations":
        """Validate and compile a declaration.

        Raises:
            ValueError: A pattern has ``*`` anywhere but at its end, an
                attribute key is not a ``(bucket, name)`` pair, the fields
                are not a list of 1 to 32 distinct valid names, or
                ``max_bytes`` is not from 1 to 4,096. The message names the
                pattern.
        """
        compiled = cls(max_bytes)
        for pattern, names in (property_lists or {}).items():
            _check_pattern(pattern, "with_list_head_fields(property_lists)")
            where = f"property list pattern {pattern!r}"
            checked = _check_names(names, where)
            _check_fits(checked, compiled.max_bytes, where)
            compiled._property.add(pattern, checked)
        for key, names in (attribute_lists or {}).items():
            if (
                not isinstance(key, tuple) or len(key) != 2  # pyright: ignore[reportUnknownArgumentType]
            ):
                raise ValueError(
                    f"with_list_head_fields(attribute_lists): the key {key!r} "
                    f"is not a (bucket pattern, name pattern) pair"
                )
            bucket, name = key  # pyright: ignore[reportUnknownVariableType]
            what = "with_list_head_fields(attribute_lists)"
            _check_pattern(bucket, what)
            _check_pattern(name, what)
            where = f"attribute list pattern {(bucket, name)!r}"
            checked = _check_names(names, where)
            _check_fits(checked, compiled.max_bytes, where)
            table = compiled._attribute.get_or_add(bucket, _PatternTable)
            table.add(name, checked)
        return compiled

    def for_property_list(self, name: str) -> tuple[str, ...] | None:
        """The fields declared for property list ``name``, or ``None``."""
        return self._property.lookup(name)

    def for_attribute_list(self, bucket: str, name: str) -> tuple[str, ...] | None:
        """The fields declared for attribute list ``name`` in ``bucket``:
        the bucket pattern decides first (exact, then longest prefix), then
        the name pattern within it. ``None`` when nothing matches."""
        table = self._attribute.lookup(bucket)
        return None if table is None else table.lookup(name)


def coerce_head_field_declarations(value: Any) -> HeadFieldDeclarations | None:
    """``Config.list_head_fields``'s setter: ``None`` and a compiled
    ``HeadFieldDeclarations`` as they are; a mapping with the keywords of
    ``with_list_head_fields()`` compiled.

    Raises:
        ValueError: An invalid declaration, or a mapping with another key.
    """
    if value is None or isinstance(value, HeadFieldDeclarations):
        return value
    if not isinstance(value, Mapping):
        raise ValueError(
            f"list_head_fields must be None, a HeadFieldDeclarations or a "
            f"mapping of with_list_head_fields() keywords, got {value!r}"
        )
    spec: dict[str, Any] = dict(value)  # pyright: ignore[reportUnknownArgumentType]
    unknown = set(spec) - {"property_lists", "attribute_lists", "max_bytes"}
    if unknown:
        raise ValueError(f"list_head_fields: unknown keys {sorted(unknown)!r}")
    return HeadFieldDeclarations.compile(**spec)


# --- Building and reading a head ----------------------------------------------


@dataclass(frozen=True)
class HeadDraft:
    """An item's declared fields before the bound: the scalar fields it
    has, in declaration order, and the declared names it does not have."""

    fields: tuple[tuple[str, Any], ...]
    absent: tuple[str, ...]


def head_draft(item: Any, names: Sequence[str]) -> HeadDraft | None:
    """The draft head of ``item`` under the declared ``names``, or ``None``
    when the item gets no head: it is not a dict, or a declared field it has
    is not a JSON scalar."""
    if not isinstance(item, dict):
        return None
    fields: list[tuple[str, Any]] = []
    absent: list[str] = []
    for name in names:
        if name not in item:
            absent.append(name)
            continue
        value = item[name]
        if not _is_head_scalar(value):
            return None
        fields.append((name, value))
    return HeadDraft(fields=tuple(fields), absent=tuple(absent))


def _head_obj(
    fields: Sequence[tuple[str, Any]], absent: Sequence[str], cut: Sequence[str]
) -> dict[str, Any]:
    obj: dict[str, Any] = {"f": dict(fields)}
    if absent:
        obj["no"] = list(absent)
    if cut:
        obj["cut"] = list(cut)
    return obj


def head_bytes(head: Any) -> int:
    """The stored size of a head object, as UTF-8 bytes: a head is written
    with ``ensure_ascii=False``. The writer's bound and the reader's check
    both measure with this."""
    return encoded_size(json.dumps(head, ensure_ascii=False))


@dataclass(frozen=True)
class FinishedHead:
    """A draft under a bound: the fields kept, in declaration order, the
    names cut, and the size the whole draft would have had. ``stored`` is
    ``False`` when not even the head's own bookkeeping fits: no head."""

    fields: tuple[tuple[str, Any], ...]
    absent: tuple[str, ...]
    cut: tuple[str, ...]
    full_bytes: int
    stored: bool = True


def finish_head(draft: HeadDraft, bound: int) -> FinishedHead:
    """Fit ``draft`` under ``bound`` bytes: each field is added in
    declaration order while the whole head object stays under the bound; a
    field that would pass it is cut (and named in ``cut``) and the next one
    is tried."""
    full = head_bytes(_head_obj(draft.fields, draft.absent, ()))
    order = {name: i for i, (name, _) in enumerate(draft.fields)}
    kept: list[tuple[str, Any]] = []
    cut: list[str] = []
    for name, value in draft.fields:
        if head_bytes(_head_obj([*kept, (name, value)], draft.absent, cut)) <= bound:
            kept.append((name, value))
        else:
            cut.append(name)
    # A cut name costs bytes too: drop kept fields from the end until the
    # head with every cut name fits.
    while kept and head_bytes(_head_obj(kept, draft.absent, cut)) > bound:
        cut.append(kept.pop()[0])
        cut.sort(key=order.__getitem__)
    stored = head_bytes(_head_obj(kept, draft.absent, cut)) <= bound
    return FinishedHead(
        fields=tuple(kept) if stored else (),
        absent=draft.absent if stored else (),
        cut=tuple(cut) if stored else tuple(n for n, _ in draft.fields),
        full_bytes=full,
        stored=stored,
    )


def _parse_span_head(
    raw: Any,
) -> tuple[tuple[tuple[str, Any], ...] | None, tuple[str, ...], tuple[str, ...]]:
    """``span.head`` as ``(fields, absent, cut)``; ``(None, (), ())`` when
    absent or malformed. Bounded as the writer bounds it (at most 32 names
    in all, 4,096 bytes, scalar values, valid names): a malformed head is
    not a malformed envelope, it reads as no head fields."""
    none: tuple[None, tuple[str, ...], tuple[str, ...]] = (None, (), ())
    if not isinstance(raw, dict) or not isinstance(raw.get("f"), dict):
        return none
    head: dict[str, Any] = raw  # pyright: ignore[reportUnknownVariableType]
    fields_obj: dict[str, Any] = head["f"]
    no_list: Any = head.get("no", [])
    cut_list: Any = head.get("cut", [])
    if not isinstance(no_list, list) or not isinstance(cut_list, list):
        return none
    # Lengths first: a forged list is never iterated past the bound.
    if (
        len(fields_obj) + len(no_list) + len(cut_list)  # pyright: ignore[reportUnknownArgumentType]
        > HEAD_FIELDS_MAX_NAMES
    ):
        return none
    absent: tuple[str, ...] = tuple(no_list)  # pyright: ignore[reportUnknownArgumentType]
    cut: tuple[str, ...] = tuple(cut_list)  # pyright: ignore[reportUnknownArgumentType]
    if not all(_valid_field_name(n) for n in (*absent, *cut)):
        return none
    # One name is stored, absent or cut, never two of them (or twice).
    every = [*fields_obj, *absent, *cut]
    if len(set(every)) != len(every):
        return none
    if not all(
        _valid_field_name(k) and _is_head_scalar(v) for k, v in fields_obj.items()
    ):
        return none
    if head_bytes(head) > HEAD_FIELDS_MAX_BYTES:
        return none
    return tuple(fields_obj.items()), absent, cut


def head_view(
    span: SpanInfo | None, declared: Sequence[str] | None
) -> tuple[Mapping[str, Any] | None, frozenset[str]]:
    """What a handle carries for ``span`` in a process whose declaration
    for the list is ``declared``: ``(head_fields, head_fields_cut)``.

    No head: ``(None, frozenset())``. No declaration: every stored field and
    cut name. Otherwise ``None`` unless the head covers every declared name
    (stored, recorded absent or recorded cut), and then only the declared
    ones. The one rule a reader relies on: ``None`` means read the body.
    """
    if span is None or span.head is None:
        return None, frozenset()
    if declared is None:
        return HeadFields(span.head), frozenset(span.head_cut)
    covered = (
        {name for name, _ in span.head} | set(span.head_absent) | set(span.head_cut)
    )
    if any(name not in covered for name in declared):
        return None, frozenset()
    wanted = set(declared)
    return (
        HeadFields({k: v for k, v in span.head if k in wanted}),
        frozenset(name for name in span.head_cut if name in wanted),
    )
