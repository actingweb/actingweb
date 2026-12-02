"""
Performance benchmarks comparing DynamoDB and PostgreSQL backends.

These tests measure and compare performance characteristics of both backends
to help with capacity planning and optimization decisions.

Run with:
    # Test PostgreSQL performance
    DATABASE_BACKEND=postgresql pytest tests/performance/ -v

    # Test DynamoDB performance
    DATABASE_BACKEND=dynamodb pytest tests/performance/ -v

    # Compare both (run twice with different backends)
    DATABASE_BACKEND=postgresql pytest tests/performance/ --benchmark-json=pg_results.json
    DATABASE_BACKEND=dynamodb pytest tests/performance/ --benchmark-json=db_results.json
"""

import os
import time
from collections.abc import Iterator
from typing import Any

import pytest


@pytest.fixture(scope="module")
def backend_name() -> str:
    """Get current backend name from environment."""
    return os.environ.get("DATABASE_BACKEND", "dynamodb")


@pytest.fixture
def sample_actor_id() -> Iterator[str]:
    """Create a sample actor for testing."""
    from actingweb.config import Config

    config = Config()
    actor_id = f"perf_test_actor_{int(time.time() * 1000)}"

    # Create actor
    db_actor = config.DbActor.DbActor()  # type: ignore[misc]
    db_actor.create(actor_id=actor_id, creator="perf@test.com", passphrase="test123")

    yield actor_id

    # Cleanup
    db_actor.get(actor_id=actor_id)
    if db_actor.handle:
        db_actor.delete()


@pytest.mark.benchmark
class TestActorPerformance:
    """Benchmark actor operations."""

    def test_actor_create_performance(self, benchmark: Any, backend_name: str) -> None:
        """Measure actor creation time."""
        from actingweb.config import Config

        config = Config()

        def create_actor() -> bool:
            actor_id = f"perf_create_{int(time.time() * 1000000)}"
            db_actor = config.DbActor.DbActor()  # type: ignore[misc]
            result = db_actor.create(
                actor_id=actor_id, creator="perf@test.com", passphrase="test123"
            )

            # Cleanup
            db_actor.get(actor_id=actor_id)
            if db_actor.handle:
                db_actor.delete()

            return result

        result = benchmark(create_actor)
        assert result is True

        # Print summary (only in non-parallel mode)
        if benchmark.stats:
            print(
                f"\n{backend_name} actor create: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )

    def test_actor_read_performance(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure actor read time."""
        from actingweb.config import Config

        config = Config()

        def read_actor() -> dict[str, Any] | None:
            db_actor = config.DbActor.DbActor()  # type: ignore[misc]
            return db_actor.get(actor_id=sample_actor_id)

        result = benchmark(read_actor)
        assert result is not None
        assert result["id"] == sample_actor_id

        if benchmark.stats:
            print(
                f"\n{backend_name} actor read: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )

    def test_actor_update_performance(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure actor update time."""
        from actingweb.config import Config

        config = Config()

        def update_actor() -> bool:
            db_actor = config.DbActor.DbActor()  # type: ignore[misc]
            db_actor.get(actor_id=sample_actor_id)
            return db_actor.modify(creator="updated@test.com")

        result = benchmark(update_actor)
        assert result is True

        if benchmark.stats:
            print(
                f"\n{backend_name} actor update: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )

    def test_actor_delete_performance(self, benchmark: Any, backend_name: str) -> None:
        """Measure actor deletion time."""
        from actingweb.config import Config

        config = Config()

        def delete_actor() -> bool:
            # Create actor
            actor_id = f"perf_delete_{int(time.time() * 1000000)}"
            db_actor = config.DbActor.DbActor()  # type: ignore[misc]
            db_actor.create(
                actor_id=actor_id, creator="perf@test.com", passphrase="test123"
            )

            # Delete actor
            db_actor.get(actor_id=actor_id)
            return db_actor.delete()

        result = benchmark(delete_actor)
        assert result is True

        if benchmark.stats:
            print(
                f"\n{backend_name} actor delete: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )


@pytest.mark.benchmark
class TestPropertyPerformance:
    """Benchmark property operations."""

    def test_property_write_performance(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure property write time."""
        from actingweb.config import Config

        config = Config()

        prop_counter = [0]

        def write_property() -> bool:
            prop_name = f"perf_prop_{prop_counter[0]}"
            prop_counter[0] += 1

            db_property = config.DbProperty.DbProperty(
                indexed_properties=["oauthId", "email", "externalUserId"]
            )  # type: ignore[misc]
            return db_property.set(
                actor_id=sample_actor_id, name=prop_name, value="test_value"
            )

        result = benchmark(write_property)
        assert result is True

        if benchmark.stats:
            print(
                f"\n{backend_name} property write: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )

    def test_property_read_performance(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure property read time."""
        from actingweb.config import Config

        config = Config()

        # Create test property
        prop_name = f"perf_read_prop_{int(time.time())}"
        db_property = config.DbProperty.DbProperty(
            indexed_properties=["oauthId", "email", "externalUserId"]
        )  # type: ignore[misc]
        db_property.set(actor_id=sample_actor_id, name=prop_name, value="test_value")

        def read_property() -> str | None:
            db_property = config.DbProperty.DbProperty(
                indexed_properties=["oauthId", "email", "externalUserId"]
            )  # type: ignore[misc]
            return db_property.get(actor_id=sample_actor_id, name=prop_name)

        result = benchmark(read_property)
        assert result == "test_value"

        if benchmark.stats:
            print(
                f"\n{backend_name} property read: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )

    def test_property_list_performance(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure property list time."""
        from actingweb.config import Config

        config = Config()

        # Create 10 test properties
        for i in range(10):
            db_property = config.DbProperty.DbProperty(
                indexed_properties=["oauthId", "email", "externalUserId"]
            )  # type: ignore[misc]
            db_property.set(
                actor_id=sample_actor_id, name=f"list_prop_{i}", value=f"value_{i}"
            )

        def list_properties() -> dict[str, Any]:
            db_property_list = config.DbProperty.DbPropertyList(
                indexed_properties=["oauthId", "email", "externalUserId"]
            )  # type: ignore[misc]
            result = db_property_list.fetch(actor_id=sample_actor_id)
            return result if result else {}

        result = benchmark(list_properties)
        assert len(result) >= 10

        if benchmark.stats:
            print(
                f"\n{backend_name} property list: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )


@pytest.mark.benchmark
class TestTrustPerformance:
    """Benchmark trust operations."""

    def test_trust_create_performance(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure trust creation time."""
        from actingweb.config import Config

        config = Config()
        trust_counter = [0]

        def create_trust() -> bool:
            peerid = f"peer_{trust_counter[0]}"
            trust_counter[0] += 1

            db_trust = config.DbTrust.DbTrust()  # type: ignore[misc]
            return db_trust.create(
                actor_id=sample_actor_id,
                peerid=peerid,
                baseuri="https://peer.example.com",
                peer_type="inbox",
                relationship="friend",
                secret=f"secret_{trust_counter[0]}",
            )

        result = benchmark(create_trust)
        assert result is True

        if benchmark.stats:
            print(
                f"\n{backend_name} trust create: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )

    def test_trust_read_performance(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure trust read time."""
        from actingweb.config import Config

        config = Config()

        # Create test trust
        peerid = f"peer_read_{int(time.time())}"
        db_trust = config.DbTrust.DbTrust()  # type: ignore[misc]
        db_trust.create(
            actor_id=sample_actor_id,
            peerid=peerid,
            baseuri="https://peer.example.com",
            peer_type="inbox",
            relationship="friend",
            secret=f"secret_{peerid}",
        )

        def read_trust() -> dict[str, Any] | None:
            db_trust = config.DbTrust.DbTrust()  # type: ignore[misc]
            return db_trust.get(actor_id=sample_actor_id, peerid=peerid)

        result = benchmark(read_trust)
        assert result is not None
        assert result["peerid"] == peerid

        if benchmark.stats:
            print(
                f"\n{backend_name} trust read: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )

    def test_trust_list_performance(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure trust list time."""
        from actingweb.config import Config

        config = Config()

        # Create 5 test trusts
        for i in range(5):
            db_trust = config.DbTrust.DbTrust()  # type: ignore[misc]
            db_trust.create(
                actor_id=sample_actor_id,
                peerid=f"list_peer_{i}",
                baseuri=f"https://peer{i}.example.com",
                peer_type="inbox",
                relationship="friend",
                secret=f"secret_list_{i}",
            )

        def list_trusts() -> list[dict[str, Any]]:
            db_trust_list = config.DbTrust.DbTrustList()  # type: ignore[misc]
            return db_trust_list.fetch(actor_id=sample_actor_id)

        result = benchmark(list_trusts)
        assert len(result) >= 5

        if benchmark.stats:
            print(
                f"\n{backend_name} trust list: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )


@pytest.mark.benchmark
class TestSubscriptionPerformance:
    """Benchmark subscription operations."""

    def test_subscription_create_performance(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure subscription creation time."""
        from actingweb.config import Config

        config = Config()
        sub_counter = [0]

        def create_subscription() -> bool:
            peerid = f"subpeer_{sub_counter[0]}"
            subid = f"sub_{sub_counter[0]}"
            sub_counter[0] += 1

            db_subscription = config.DbSubscription.DbSubscription()  # type: ignore[misc]
            return db_subscription.create(
                actor_id=sample_actor_id,
                peerid=peerid,
                subid=subid,
                granularity="default",
                callback=True,
            )

        result = benchmark(create_subscription)
        assert result is True

        if benchmark.stats:
            print(
                f"\n{backend_name} subscription create: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )

    def test_subscription_read_performance(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure subscription read time."""
        from actingweb.config import Config

        config = Config()

        # Create test subscription
        peerid = f"subpeer_read_{int(time.time())}"
        subid = f"sub_read_{int(time.time())}"
        db_subscription = config.DbSubscription.DbSubscription()  # type: ignore[misc]
        db_subscription.create(
            actor_id=sample_actor_id,
            peerid=peerid,
            subid=subid,
            granularity="default",
            callback=True,
        )

        def read_subscription() -> dict[str, Any] | None:
            db_subscription = config.DbSubscription.DbSubscription()  # type: ignore[misc]
            return db_subscription.get(
                actor_id=sample_actor_id, peerid=peerid, subid=subid
            )

        result = benchmark(read_subscription)
        assert result is not None
        assert result["subscriptionid"] == subid

        if benchmark.stats:
            print(
                f"\n{backend_name} subscription read: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )


@pytest.mark.benchmark
class TestAttributePerformance:
    """Benchmark attribute operations (internal storage)."""

    def test_attribute_write_performance(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure attribute write time."""
        from actingweb.config import Config

        config = Config()
        attr_counter = [0]

        def write_attribute() -> bool:
            attr_name = f"attr_{attr_counter[0]}"
            attr_counter[0] += 1

            return config.DbAttribute.DbAttribute.set_attr(  # type: ignore[misc]
                actor_id=sample_actor_id,
                bucket="test_bucket",
                name=attr_name,
                data={"key": "value", "number": 123},
            )

        result = benchmark(write_attribute)
        assert result is True

        if benchmark.stats:
            print(
                f"\n{backend_name} attribute write: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )

    def test_attribute_read_performance(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure attribute read time."""
        from actingweb.config import Config

        config = Config()

        # Create test attribute
        attr_name = f"attr_read_{int(time.time())}"
        config.DbAttribute.DbAttribute.set_attr(  # type: ignore[misc]
            actor_id=sample_actor_id,
            bucket="test_bucket",
            name=attr_name,
            data={"key": "value", "number": 123},
        )

        def read_attribute() -> dict[str, Any] | None:
            return config.DbAttribute.DbAttribute.get_attr(  # type: ignore[misc]
                actor_id=sample_actor_id, bucket="test_bucket", name=attr_name
            )

        result = benchmark(read_attribute)
        assert result is not None
        assert result["data"]["key"] == "value"

        if benchmark.stats:
            print(
                f"\n{backend_name} attribute read: {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )


@pytest.mark.benchmark
class TestBulkOperations:
    """Benchmark bulk operations."""

    def test_bulk_property_write(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure bulk property writes (100 properties)."""
        from actingweb.config import Config

        config = Config()

        def bulk_write_properties() -> int:
            count = 0
            for i in range(100):
                db_property = config.DbProperty.DbProperty(
                    indexed_properties=["oauthId", "email", "externalUserId"]
                )  # type: ignore[misc]
                if db_property.set(
                    actor_id=sample_actor_id, name=f"bulk_{i}", value=f"value_{i}"
                ):
                    count += 1
            return count

        result = benchmark(bulk_write_properties)
        assert result == 100

        if benchmark.stats:
            total_time = benchmark.stats.stats.mean
            per_write = total_time / 100
            print(
                f"\n{backend_name} bulk write (100 props): {total_time * 1000:.2f}ms total, {per_write * 1000:.2f}ms per write"
            )

    def test_bulk_property_read(
        self, benchmark: Any, backend_name: str, sample_actor_id: str
    ) -> None:
        """Measure bulk property reads (100 properties)."""
        from actingweb.config import Config

        config = Config()

        # Create test properties
        for i in range(100):
            db_property = config.DbProperty.DbProperty(
                indexed_properties=["oauthId", "email", "externalUserId"]
            )  # type: ignore[misc]
            db_property.set(
                actor_id=sample_actor_id, name=f"bulk_read_{i}", value=f"value_{i}"
            )

        def bulk_read_properties() -> int:
            count = 0
            for i in range(100):
                db_property = config.DbProperty.DbProperty(
                    indexed_properties=["oauthId", "email", "externalUserId"]
                )  # type: ignore[misc]
                value = db_property.get(actor_id=sample_actor_id, name=f"bulk_read_{i}")
                if value:
                    count += 1
            return count

        result = benchmark(bulk_read_properties)
        assert result == 100

        if benchmark.stats:
            total_time = benchmark.stats.stats.mean
            per_read = total_time / 100
            print(
                f"\n{backend_name} bulk read (100 props): {total_time * 1000:.2f}ms total, {per_read * 1000:.2f}ms per read"
            )


@pytest.fixture(scope="module")
def v2_list_1000() -> Iterator[Any]:
    """A plain (no spanned items) 1,000-item v2 list, built once per module.

    The baseline the spanned-list-items plan
    (thoughts/plans/2026-10-30-spanned-list-items.md) measures Phase 2
    against: reads of a list with no spanned items must stay within 5% of
    it.
    """
    from actingweb.config import Config
    from actingweb.property_list import ListProperty

    config = Config()
    actor_id = f"perf_list_actor_{int(time.time() * 1000)}"
    db_actor = config.DbActor.DbActor()  # type: ignore[misc]
    db_actor.create(actor_id=actor_id, creator="perf@test.com", passphrase="test123")
    lst = ListProperty(actor_id, "perf_items", config)
    lst.extend(
        [{"id": i, "title": f"item {i}", "body": "x" * 200} for i in range(1000)]
    )

    yield lst

    lst.delete()
    db_actor.get(actor_id=actor_id)
    if db_actor.handle:
        db_actor.delete()


@pytest.mark.benchmark
class TestListPropertyPerformance:
    """Benchmark v2 list reads and single-item writes on a 1,000-item list."""

    def test_list_property_to_list(
        self, benchmark: Any, backend_name: str, v2_list_1000: Any
    ) -> None:
        result = benchmark(v2_list_1000.to_list)
        assert len(result) == 1000
        if benchmark.stats:
            print(
                f"\n{backend_name} list to_list (1000): {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )

    def test_list_property_items_with_handles(
        self, benchmark: Any, backend_name: str, v2_list_1000: Any
    ) -> None:
        result = benchmark(v2_list_1000.items_with_handles)
        assert len(result) == 1000
        if benchmark.stats:
            print(
                f"\n{backend_name} list items_with_handles (1000): {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )

    def test_list_property_append_remove(
        self, benchmark: Any, backend_name: str, v2_list_1000: Any
    ) -> None:
        """One append followed by one remove of the same value, so the list
        stays at 1,000 items across rounds. remove() is a whole-list scan."""
        counter = [0]

        def append_then_remove() -> None:
            counter[0] += 1
            marker = {"id": f"bench-{counter[0]}"}
            v2_list_1000.append(marker)
            v2_list_1000.remove(marker)

        benchmark(append_then_remove)
        if benchmark.stats:
            print(
                f"\n{backend_name} list append+remove (1000): {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )


@pytest.fixture(scope="module")
def paged_lists() -> Iterator[tuple[Any, Any]]:
    """A 10,000-item and a 20-item v2 list (bounded read plan, Phase 2):
    ``page(20)`` on the long one should cost about what it costs on the
    short one."""
    from actingweb.config import Config
    from actingweb.property_list import ListProperty

    config = Config()
    actor_id = f"perf_page_actor_{int(time.time() * 1000)}"
    long = ListProperty(actor_id, "long", config)
    long.extend([{"id": i, "body": "x" * 200} for i in range(10_000)])
    short = ListProperty(actor_id, "short", config)
    short.extend([{"id": i, "body": "x" * 200} for i in range(20)])
    yield long, short
    long.delete()
    short.delete()


@pytest.mark.benchmark
class TestListPagePerformance:
    """``page(20)`` beside ``to_list()`` on a 10,000-item list."""

    def test_page_of_a_long_list(
        self,
        benchmark: Any,
        backend_name: str,
        paged_lists: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        long, short = paged_lists
        if backend_name == "dynamodb":
            from tests._read_counters import count_dynamodb_operations

            counts = count_dynamodb_operations(monkeypatch)
            long.page(20)
            print(f"\ndynamodb page(20) of 10,000: {counts.scanned} rows scanned")
            assert counts.scanned <= 22
            monkeypatch.undo()
        start = time.perf_counter()
        for _ in range(20):
            assert len(short.page(20).items) == 20
        short_mean = (time.perf_counter() - start) / 20
        result = benchmark(lambda: long.page(20))
        assert len(result.items) == 20
        if benchmark.stats:
            mean = benchmark.stats.stats.mean
            print(
                f"\n{backend_name} page(20): 10,000 items {mean * 1000:.2f}ms, "
                f"20 items {short_mean * 1000:.2f}ms"
            )
            assert mean <= 1.5 * short_mean + 0.005

    def test_to_list_of_a_long_list(
        self, benchmark: Any, backend_name: str, paged_lists: Any
    ) -> None:
        long, _short = paged_lists
        result = benchmark.pedantic(long.to_list, rounds=3, iterations=1)
        assert len(result) == 10_000
        if benchmark.stats:
            print(
                f"\n{backend_name} to_list (10,000): "
                f"{benchmark.stats.stats.mean * 1000:.2f}ms"
            )


@pytest.fixture(scope="module")
def attribute_list_1000() -> Iterator[Any]:
    """The same 1,000-item list as ``v2_list_1000``, as an attribute list
    in a replica bucket (thoughts/plans/2026-11-13-attribute-list-v2-port.md,
    Phase 2)."""
    from actingweb.attribute_list import ListAttribute
    from actingweb.config import Config

    config = Config()
    actor_id = f"perf_attr_list_actor_{int(time.time() * 1000)}"
    lst = ListAttribute(actor_id, "remote:" + "e" * 32, "perf_items", config)
    lst.extend(
        [{"id": i, "title": f"item {i}", "body": "x" * 200} for i in range(1000)]
    )

    yield lst

    lst.delete()


@pytest.mark.benchmark
class TestListAttributePerformance:
    """``TestListPropertyPerformance``'s operations on an attribute list."""

    def test_list_attribute_to_list(
        self, benchmark: Any, backend_name: str, attribute_list_1000: Any
    ) -> None:
        result = benchmark(attribute_list_1000.to_list)
        assert len(result) == 1000
        if benchmark.stats:
            print(
                f"\n{backend_name} attribute list to_list (1000): {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )

    def test_list_attribute_items_with_handles(
        self, benchmark: Any, backend_name: str, attribute_list_1000: Any
    ) -> None:
        result = benchmark(attribute_list_1000.items_with_handles)
        assert len(result) == 1000
        if benchmark.stats:
            print(
                f"\n{backend_name} attribute list items_with_handles (1000): {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )

    def test_list_attribute_append_remove(
        self, benchmark: Any, backend_name: str, attribute_list_1000: Any
    ) -> None:
        counter = [0]

        def append_then_remove() -> None:
            counter[0] += 1
            marker = {"id": f"bench-{counter[0]}"}
            attribute_list_1000.append(marker)
            attribute_list_1000.remove(marker)

        benchmark(append_then_remove)
        if benchmark.stats:
            print(
                f"\n{backend_name} attribute list append+remove (1000): {benchmark.stats.stats.mean * 1000:.2f}ms avg"
            )


@pytest.fixture(scope="module")
def v2_list_1000_20_spanned() -> Iterator[Any]:
    """1,000 items of which 20 span body rows. Recorded, not gated: the
    threshold is lowered to 5,000 bytes so the 20 spanned items (about
    10 KB each, two body rows) stay cheap to build on DynamoDB Local."""
    from actingweb.config import Config
    from actingweb.property_list import ListProperty

    config = Config(list_item_span_threshold=5_000, list_item_max_bytes=4 * 2**20)
    actor_id = f"perf_span_actor_{int(time.time() * 1000)}"
    db_actor = config.DbActor.DbActor()  # type: ignore[misc]
    db_actor.create(actor_id=actor_id, creator="perf@test.com", passphrase="test123")
    lst = ListProperty(actor_id, "perf_spanned", config)
    items: list[Any] = [
        {"id": i, "title": f"item {i}", "body": "x" * 200} for i in range(1000)
    ]
    for i in range(0, 1000, 50):
        items[i] = {"id": i, "title": f"big {i}", "body": "y" * 10_000}
    lst.extend(items)

    yield lst

    lst.delete()
    db_actor.get(actor_id=actor_id)
    if db_actor.handle:
        db_actor.delete()


@pytest.mark.benchmark
class TestSpannedListPropertyPerformance:
    """The same reads on a list with 20 spanned items, resolved and not."""

    def test_list_property_spanned_to_list(
        self, benchmark: Any, backend_name: str, v2_list_1000_20_spanned: Any
    ) -> None:
        result = benchmark(v2_list_1000_20_spanned.to_list)
        assert len(result) == 1000

    def test_list_property_spanned_items_with_handles_resolve(
        self, benchmark: Any, backend_name: str, v2_list_1000_20_spanned: Any
    ) -> None:
        result = benchmark(v2_list_1000_20_spanned.items_with_handles)
        assert len(result) == 1000

    def test_list_property_spanned_items_with_handles_no_resolve(
        self, benchmark: Any, backend_name: str, v2_list_1000_20_spanned: Any
    ) -> None:
        result = benchmark(
            lambda: v2_list_1000_20_spanned.items_with_handles(resolve=False)
        )
        assert len(result) == 1000


# Performance comparison summary
@pytest.mark.benchmark
def test_performance_summary(backend_name: str) -> None:
    """
    Print performance summary for the current backend.

    To compare backends:
        1. Run with DATABASE_BACKEND=postgresql
        2. Run with DATABASE_BACKEND=dynamodb
        3. Compare output
    """
    print(f"\n{'=' * 60}")
    print(f"Performance benchmarks for {backend_name} backend")
    print(f"{'=' * 60}")
    print("\nRun pytest with -v flag to see detailed timing for each test")
    print("\nFor JSON output with statistics:")
    print(
        f"  DATABASE_BACKEND={backend_name} pytest tests/performance/ --benchmark-json={backend_name}_results.json"
    )
    print("\nFor side-by-side comparison:")
    print("  poetry add pytest-benchmark")
    print("  pytest tests/performance/ --benchmark-compare")
    print(f"{'=' * 60}\n")
