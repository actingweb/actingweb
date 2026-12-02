"""In-memory attribute store for MCP OAuth2 server and token-manager tests.

Copied from the SPA rotation double (``test_oauth2_spa_refresh_rotation.py``)
and extended so it behaves like a real backend where the MCP code depends on
it:

- ``get_attr`` and ``get_bucket`` return **deep copies**, so a caller mutating
  what it loaded never changes storage (the real backends deserialise);
- ``conditional_update_attr`` compares against the stored value, and a test
  can force the next one to lose (``store.cas_hook``);
- ``set_attr(ttl_seconds=)`` is recorded (not enforced) in ``store.ttls``;
- ``delete_by_chain`` and ``delete_expired`` are implemented; the latter is
  recorded in ``store.purges`` and deletes nothing, like DynamoDB;
- ``get_attr_strict`` is implemented, and a bucket named in
  ``store.faulty_buckets`` faults: ``get_bucket`` returns None (a caught
  backend fault, the PostgreSQL shape) and ``get_attr_strict`` raises;
- a bucket named in ``store.raising_buckets`` makes ``get_bucket`` raise
  (the DynamoDB shape: a throttle mid-page propagates);
- ``store.chain_delete_fault`` makes ``delete_by_chain`` return 0 without
  deleting (``"zero"``, the PostgreSQL shape), raise (``"raise"``, the
  DynamoDB shape), or delete every row but the last and then raise
  (``"partial"``, a DynamoDB fault part-way through its row-by-row delete;
  ``defer_name`` puts that row last, so it is the one that survives);
- ``store.chain_delete_hook`` runs inside ``delete_by_chain`` before any row is
  touched (the ``cas_hook`` shape), so a test can change the store between a
  caller's read and its delete: fault the anchor's bucket, pop the anchor row;
- ``store.enforce_ttl = True`` makes the double behave like the real backends
  for expiry: ``get_attr_strict`` treats a row whose deadline has passed as
  absent while ``get_bucket`` still lists it (the row is only reaped later).
  ``store.ttls`` keeps recording *relative* seconds; ``store.deadlines`` holds
  the absolute stamp (``ttl + TTL_CLOCK_SKEW_BUFFER``, as the backends store
  it) and ``store.advance(seconds)`` moves the double's clock;
- ``store.cas_fault`` makes ``conditional_update_attr`` answer False without
  writing, the shape both backends give a throttle or a dropped connection;
  ``store.cas_lost_response`` makes it write and still answer False (the
  write landed, the response was lost);
  ``conditional_update_attr(ttl_seconds=)`` is recorded in ``store.ttls``;
- ``store.delete_faults`` names ``(actor_id, bucket, name)`` rows whose
  deletes fail: ``delete_attr_conditional`` answers False and ``delete_attr``
  answers True (DynamoDB swallows a failed delete), and the row stays.

``make_config()`` returns a real :class:`~actingweb.config.Config` whose
``DbAttribute`` module is swapped for the double, so everything that reaches
storage through ``actingweb.attribute.Attributes`` or ``get_attribute`` lands
here.
"""

import copy
import time
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

from actingweb.config import Config
from actingweb.constants import OAUTH2_SYSTEM_ACTOR, TTL_CLOCK_SKEW_BUFFER
from actingweb.db.exceptions import DbError


class MemoryStore:
    """Rows keyed ``"{actor_id}:{bucket}" -> {name: {"data": ...}}``."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, dict[str, Any]]] = {}
        self.ttls: dict[tuple[str, str, str], int | None] = {}
        self.purges: list[list[str] | None] = []
        # Called as cas_hook(actor_id, bucket, name) before a compare-and-swap;
        # returning False makes that CAS lose.
        self.cas_hook: Callable[[str, str, str], bool] | None = None
        # Buckets whose reads fault: get_bucket returns None (a caught backend
        # fault) and get_attr_strict raises.
        self.faulty_buckets: set[str] = set()
        # Buckets whose get_bucket raises (DynamoDB mid-page throttle).
        self.raising_buckets: set[str] = set()
        # "zero", "raise" or "partial": how delete_by_chain faults, when set.
        self.chain_delete_fault: str | None = None
        # When True, a compare-and-swap answers False without writing.
        self.cas_fault = False
        # When True, a compare-and-swap writes and then answers False.
        self.cas_lost_response = False
        # Rows whose deletes fail (the row stays).
        self.delete_faults: set[tuple[str, str, str]] = set()
        # Buckets whose set_attr answers False without writing.
        self.write_faults: set[str] = set()
        # Runs inside delete_by_chain before rows are touched.
        self.chain_delete_hook: Callable[[], object] | None = None
        # Real-backend expiry: a strict read of a row past its deadline is
        # None, while get_bucket still lists it.
        self.enforce_ttl = False
        self.deadlines: dict[tuple[str, str, str], float] = {}
        self._clock_offset = 0.0

    def now(self) -> float:
        """The double's clock: wall time plus whatever the test advanced."""
        return time.time() + self._clock_offset

    def advance(self, seconds: float) -> None:
        self._clock_offset += seconds

    def record_ttl(
        self, actor_id: str, bucket: str, name: str, ttl_seconds: int | None
    ) -> None:
        self.ttls[(actor_id, bucket, name)] = ttl_seconds
        if ttl_seconds is None:
            self.deadlines.pop((actor_id, bucket, name), None)
        else:
            self.deadlines[(actor_id, bucket, name)] = (
                self.now() + ttl_seconds + TTL_CLOCK_SKEW_BUFFER
            )

    def expired(self, actor_id: str, bucket: str, name: str) -> bool:
        deadline = self.deadlines.get((actor_id, bucket, name))
        return self.enforce_ttl and deadline is not None and self.now() > deadline

    def bucket(self, actor_id: str, bucket: str) -> dict[str, dict[str, Any]]:
        return self.rows.setdefault(f"{actor_id}:{bucket}", {})

    def data(self, actor_id: str, bucket: str, name: str) -> Any:
        row = self.rows.get(f"{actor_id}:{bucket}", {}).get(name)
        return None if row is None else row.get("data")

    def names(self, actor_id: str, bucket: str) -> set[str]:
        return set(self.rows.get(f"{actor_id}:{bucket}", {}))


class MemoryDbAttribute:
    """The attribute backend over a ``MemoryStore`` (``store``, bound per
    config by ``make_config()``). Implements the list primitives the list
    core needs; each bucket is its own dict, so the composite-key collision
    of the real backends does not arise here."""

    store: MemoryStore
    MAX_ROW_BYTES: int | None = None

    def get_bucket(self, actor_id: str, bucket: str) -> dict[str, Any] | None:
        if bucket in self.store.raising_buckets:
            raise DbError(f"throttled reading {bucket}")
        if bucket in self.store.faulty_buckets:
            return None
        return copy.deepcopy(self.store.rows.get(f"{actor_id}:{bucket}", {}))

    def get_attr_strict(self, actor_id: str, bucket: str, name: str) -> Any:
        if bucket in self.store.faulty_buckets:
            raise DbError(f"backend fault reading {bucket}")
        if self.store.expired(actor_id, bucket, name):
            return None
        return copy.deepcopy(self.store.rows.get(f"{actor_id}:{bucket}", {}).get(name))

    def get_attr(self, actor_id: str, bucket: str, name: str) -> Any:
        return copy.deepcopy(self.store.rows.get(f"{actor_id}:{bucket}", {}).get(name))

    def set_attr(
        self,
        actor_id: str,
        bucket: str,
        name: str,
        data: Any,
        timestamp: Any = None,
        ttl_seconds: int | None = None,
    ) -> bool:
        if bucket in self.store.write_faults:
            return False
        if not data:
            self.store.rows.get(f"{actor_id}:{bucket}", {}).pop(name, None)
            return True
        self.store.bucket(actor_id, bucket)[name] = {"data": copy.deepcopy(data)}
        self.store.record_ttl(actor_id, bucket, name, ttl_seconds)
        return True

    def delete_attr(self, actor_id: str, bucket: str, name: str) -> bool:
        if (actor_id, bucket, name) in self.store.delete_faults:
            return True
        self.store.rows.get(f"{actor_id}:{bucket}", {}).pop(name, None)
        return True

    def delete_attr_conditional(self, actor_id: str, bucket: str, name: str) -> bool:
        if (actor_id, bucket, name) in self.store.delete_faults:
            return False
        return (
            self.store.rows.get(f"{actor_id}:{bucket}", {}).pop(name, None) is not None
        )

    def conditional_update_attr(
        self,
        actor_id: str,
        bucket: str,
        name: str,
        old_data: Any,
        new_data: Any,
        timestamp: Any = None,
        ttl_seconds: int | None = None,
        *,
        clear_ttl: bool = False,
    ) -> bool:
        if self.store.cas_fault:
            return False
        if self.store.cas_hook is not None and not self.store.cas_hook(
            actor_id, bucket, name
        ):
            return False
        current = self.store.rows.get(f"{actor_id}:{bucket}", {}).get(name)
        if current is None or current.get("data") != old_data:
            return False
        self.store.bucket(actor_id, bucket)[name] = {"data": copy.deepcopy(new_data)}
        if ttl_seconds is not None:
            self.store.record_ttl(actor_id, bucket, name, ttl_seconds)
        return not self.store.cas_lost_response

    def delete_bucket(self, actor_id: str, bucket: str) -> bool:
        return self.store.rows.pop(f"{actor_id}:{bucket}", None) is not None

    def delete_by_chain(
        self,
        actor_id: str | None = None,
        buckets: list[str] | None = None,
        chain_id: str | None = None,
        defer_name: str | None = None,
    ) -> int:
        if self.store.chain_delete_hook is not None:
            self.store.chain_delete_hook()
        if self.store.chain_delete_fault == "raise":
            raise RuntimeError("throttled deleting chain")
        if self.store.chain_delete_fault == "zero":
            return 0
        if not actor_id or not chain_id or not buckets:
            return 0
        matches: list[tuple[dict[str, Any], str]] = []
        deferred: list[tuple[dict[str, Any], str]] = []
        for bucket in buckets:
            items = self.store.rows.get(f"{actor_id}:{bucket}", {})
            for name, rec in list(items.items()):
                data = rec.get("data") or {}
                if isinstance(data, dict) and data.get("chain_id") == chain_id:
                    (deferred if name == defer_name else matches).append((items, name))
        deleted = 0
        ordered = matches + deferred
        for i, (items, name) in enumerate(ordered):
            if self.store.chain_delete_fault == "partial" and i == len(ordered) - 1:
                raise RuntimeError("throttled part-way through the chain")
            del items[name]
            deleted += 1
        return deleted

    def delete_expired(
        self, now_epoch: int | None = None, buckets: list[str] | None = None
    ) -> int:
        self.store.purges.append(list(buckets) if buckets else None)
        return 0

    # -- list primitives ---------------------------------------------------

    def _rows(self, actor_id: str, bucket: str) -> dict[str, dict[str, Any]]:
        return self.store.rows.get(f"{actor_id}:{bucket}", {})

    def get_attr_range(
        self,
        actor_id: str,
        bucket: str,
        lower: str,
        upper: str,
        *,
        keys_only: bool = False,
        consistent_read: bool = True,
    ) -> dict[str, Any]:
        if bucket in self.store.raising_buckets:
            raise DbError(f"throttled reading {bucket}")
        return {
            name: "" if keys_only else row["data"]
            for name, row in sorted(self._rows(actor_id, bucket).items())
            if lower <= name <= upper
        }

    def get_attr_range_page(
        self,
        actor_id: str,
        bucket: str,
        lower: str,
        upper: str,
        *,
        limit: int,
        reverse: bool = False,
        exclusive_start: str | None = None,
    ) -> tuple[list[tuple[str, Any]], str | None]:
        from tests._range_page import range_page

        if bucket in self.store.raising_buckets:
            raise DbError(f"throttled reading {bucket}")
        rows = {n: r["data"] for n, r in self._rows(actor_id, bucket).items()}
        return range_page(
            rows,
            lower,
            upper,
            limit=limit,
            reverse=reverse,
            exclusive_start=exclusive_start,
        )

    def get_attr_prefix(
        self,
        actor_id: str,
        bucket: str,
        prefix: str,
        *,
        keys_only: bool = False,
        consistent_read: bool = True,
    ) -> dict[str, Any]:
        if bucket in self.store.raising_buckets:
            raise DbError(f"throttled reading {bucket}")
        return {
            name: "" if keys_only else row["data"]
            for name, row in sorted(self._rows(actor_id, bucket).items())
            if name.startswith(prefix)
        }

    def get_last_attr_in_range(
        self, actor_id: str, bucket: str, lower: str, upper: str
    ) -> str | None:
        names = [n for n in self._rows(actor_id, bucket) if lower <= n <= upper]
        return max(names) if names else None

    def create_attr_if_not_exists(
        self, actor_id: str, bucket: str, name: str, data: Any
    ) -> bool:
        if bucket in self.store.write_faults:
            raise DbError(f"backend fault writing {bucket}")
        rows = self.store.bucket(actor_id, bucket)
        if name in rows:
            return False
        rows[name] = {"data": copy.deepcopy(data)}
        return True

    def create_attr_if_absent(
        self,
        actor_id: str | None = None,
        bucket: str | None = None,
        name: str | None = None,
        data: Any = None,
        timestamp: Any = None,
        ttl_seconds: int | None = None,
    ) -> bool:
        assert actor_id and bucket and name
        if ttl_seconds is not None:
            self.store.ttls[(actor_id, bucket, name)] = ttl_seconds
        return self.create_attr_if_not_exists(actor_id, bucket, name, data)

    def create_attrs_if_not_exist(
        self, actor_id: str, bucket: str, rows: dict[str, Any]
    ) -> set[str]:
        return {
            name
            for name, data in rows.items()
            if self.create_attr_if_not_exists(actor_id, bucket, name, data)
        }

    def set_attr_if_data_equals(
        self, actor_id: str, bucket: str, name: str, expected: str, data: Any
    ) -> bool:
        row = self._rows(actor_id, bucket).get(name)
        if row is None or row.get("data") != expected:
            return False
        row["data"] = copy.deepcopy(data)
        return True

    def delete_attr_if_data_equals(
        self, actor_id: str, bucket: str, name: str, expected: str
    ) -> bool:
        rows = self._rows(actor_id, bucket)
        row = rows.get(name)
        if row is None or row.get("data") != expected:
            return False
        del rows[name]
        return True

    def delete_attrs(self, actor_id: str, bucket: str, names: list[str]) -> None:
        rows = self._rows(actor_id, bucket)
        for name in names:
            rows.pop(name, None)

    def put_attr(self, actor_id: str, bucket: str, name: str, data: Any) -> None:
        if not data:
            raise ValueError("put_attr does not store falsy data")
        if bucket in self.store.write_faults:
            raise DbError(f"backend fault writing {bucket}")
        self.store.bucket(actor_id, bucket)[name] = {"data": copy.deepcopy(data)}


def make_config() -> tuple[Config, MemoryStore]:
    """A real Config whose attribute storage is an in-memory MemoryStore."""
    store = MemoryStore()

    db_mod = MagicMock()
    db_mod.DbAttribute = type(
        "BoundMemoryDbAttribute", (MemoryDbAttribute,), {"store": store}
    )
    config = Config(fqdn="test.example.com", proto="https://", database="dynamodb")
    config.DbAttribute = db_mod
    return config, store


def index_actor(store: MemoryStore, bucket: str, name: str) -> Any:
    """The actor id a global index row points at, or None."""
    return store.data(OAUTH2_SYSTEM_ACTOR, bucket, name)


#: A PKCE verifier for codes the tests create directly. PKCE is required from
#: every client (4.0), so such a code carries it as a ``plain`` challenge and
#: its exchange sends it back.
PKCE_VERIFIER = "pkce-test-verifier-" + "v" * 40
