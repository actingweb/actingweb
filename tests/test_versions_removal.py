"""Versions survive a normal delete and go with ``remove_all``,
``delete_with_versions``, ``purge``, the bucket, the actor and an adoption
clean (thoughts/plans/2026-11-26-version-history-and-restore.md: AC-33,
AC-37 to AC-40, AC-64, AC-71, AC-73).

Runs on the backend ``DATABASE_BACKEND`` selects.
"""

from __future__ import annotations

import ast
import pathlib
import re
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from actingweb import constants
from actingweb import versions as versions_module
from actingweb.actor import Actor
from actingweb.attribute import Attributes, Buckets
from actingweb.db import get_property
from actingweb.db.exceptions import DbError
from actingweb.interface.actor_interface import ActorInterface
from actingweb.versions import NotVersionable, VersionStore
from tests._adoption_helpers import aid, create_core_actor, uuid_email
from tests._read_counters import count_dynamodb_operations
from tests._versions_helpers import (
    BACKEND,
    diff_blobs,
    new_actor,
    property_fault,
    record_partitions,
    stored,
    subscribe,
    versions_config,
)

pytestmark = pytest.mark.integration
dynamodb_only = pytest.mark.skipif(BACKEND != "dynamodb", reason="DynamoDB call counts")
BUCKET = "notes"


@pytest.fixture
def config() -> Any:
    return versions_config()


@pytest.fixture
def actor(config: Any) -> Iterator[Any]:
    actor = new_actor(config)
    yield actor
    VersionStore(aid(actor), config).purge()
    actor.delete()


def _v(actor: Any) -> Any:
    return ActorInterface(actor).versions


def _rows(config: Any, actor_id: str) -> dict[str, str]:
    return dict(
        get_property(config).get_range(
            actor_id=versions_module.ver_partition(actor_id),
            lower="!",
            upper="\U0010ffff",
        )
        or {}
    )


def _scope_of(row_name: str) -> str:
    """The item scope of a ``v/`` row: what precedes its ``/h/`` or ``/c/``."""
    body = row_name[len("v/") :]
    for sep in ("/h/", "/c/"):
        scope, found, _rest = body.rpartition(sep)
        if found:
            return scope
    return body


def _attrs(config: Any, actor: Any, bucket: str = BUCKET) -> Attributes:
    return Attributes(actor_id=aid(actor), bucket=bucket, config=config)


def _versioned_everything(config: Any, actor: Any) -> None:
    iface = ActorInterface(actor)
    iface.properties["p"] = "v"
    _attrs(config, actor).set_attr("a", "x")
    _attrs(config, actor, "other").set_attr("b", "y")
    _v(actor).property("p").take()
    _v(actor).property("p").take("x" * 6000)
    _v(actor).attribute(BUCKET, "a").take()
    _v(actor).attribute("other", "b").take()


class TestNormalDeletesKeepHistory:
    def test_versions_survive_a_normal_delete(self, config: Any, actor: Any) -> None:
        """AC-33"""
        _versioned_everything(config, actor)
        del ActorInterface(actor).properties["p"]
        _attrs(config, actor).delete_attr("a")
        assert len(_v(actor).property("p").all()) == 2
        assert len(_v(actor).attribute(BUCKET, "a").all()) == 1

    def test_versions_survive_delete_properties_and_clear(
        self, config: Any, actor: Any
    ) -> None:
        """AC-33"""
        _versioned_everything(config, actor)
        ActorInterface(actor).properties["q"] = "w"
        _v(actor).property("q").take()
        ActorInterface(actor).properties.clear()
        actor.delete_properties()
        assert stored(config, aid(actor), "p") is None
        assert len(_v(actor).property("p").all()) == 2
        assert len(_v(actor).property("q").all()) == 1


class TestDeleteWithVersions:
    def test_delete_with_versions_removes_both(self, config: Any, actor: Any) -> None:
        """AC-37"""
        _versioned_everything(config, actor)
        _v(actor).property("p").delete_with_versions()
        _v(actor).attribute(BUCKET, "a").delete_with_versions()
        assert stored(config, aid(actor), "p") is None
        assert _attrs(config, actor).get_attr("a") is None
        assert _v(actor).property("p").all() == []
        assert _v(actor).attribute(BUCKET, "a").all() == []
        assert len(_v(actor).attribute("other", "b").all()) == 1

    def test_delete_with_versions_finishes_after_a_fault(
        self, config: Any, actor: Any
    ) -> None:
        _versioned_everything(config, actor)
        item = _v(actor).property("p")
        with property_fault(config, "batch_delete"), pytest.raises(DbError):
            item.delete_with_versions()
        assert stored(config, aid(actor), "p") is None
        assert len(item.all()) == 2  # as after a normal delete
        item.delete_with_versions()
        assert item.all() == []

    def test_delete_with_versions_of_a_property_registers_the_delete_diff(
        self, config: Any, actor: Any
    ) -> None:
        subscribe(config, actor)
        ActorInterface(actor).properties["p"] = "v"
        _v(actor).property("p").take()
        _v(actor).property("p").delete_with_versions()
        assert [b for _s, b in diff_blobs(config, actor)] == [{"p": "v"}, {"p": ""}]

    def test_a_repeated_delete_with_versions_registers_no_second_diff(
        self, config: Any, actor: Any
    ) -> None:
        subscribe(config, actor)
        ActorInterface(actor).properties["p"] = "v"
        _v(actor).property("p").take()
        _v(actor).property("p").delete_with_versions()
        _v(actor).property("p").delete_with_versions()
        assert len(diff_blobs(config, actor)) == 2

    def test_delete_with_versions_of_an_attribute_deletes_the_row(
        self, config: Any, actor: Any
    ) -> None:
        from actingweb.db import get_attribute

        _attrs(config, actor).set_attr("a", {"d": 1})
        _v(actor).attribute(BUCKET, "a").take()
        _v(actor).attribute(BUCKET, "a").delete_with_versions()
        assert (
            get_attribute(config).get_attr(actor_id=aid(actor), bucket=BUCKET, name="a")
            is None
        )


class TestActorAndBucket:
    @pytest.mark.parametrize("versioning", [True, False])
    def test_actor_delete_removes_versions_on_and_off(self, versioning: bool) -> None:
        """AC-38"""
        on = versions_config()
        actor = new_actor(on)
        _versioned_everything(on, actor)
        assert _rows(on, aid(actor))
        Actor(
            actor_id=aid(actor), config=versions_config(versioning=versioning)
        ).delete()
        assert _rows(on, aid(actor)) == {}

    def test_bucket_delete_removes_attribute_versions(
        self, config: Any, actor: Any
    ) -> None:
        """AC-39"""
        _versioned_everything(config, actor)
        _attrs(config, actor).delete_bucket()
        assert _v(actor).attribute(BUCKET, "a").all() == []
        assert len(_v(actor).attribute("other", "b").all()) == 1
        assert len(_v(actor).property("p").all()) == 2

    def test_buckets_delete_removes_all_bucket_versions(
        self, config: Any, actor: Any
    ) -> None:
        """AC-39"""
        _versioned_everything(config, actor)
        Buckets(actor_id=aid(actor), config=config).delete()
        assert _v(actor).buckets() == []
        assert len(_v(actor).property("p").all()) == 2

    def test_a_recreated_bucket_has_no_history(self, config: Any, actor: Any) -> None:
        _versioned_everything(config, actor)
        _attrs(config, actor).delete_bucket()
        _attrs(config, actor).set_attr("a", "new")
        assert _v(actor).attribute(BUCKET, "a").all() == []

    def test_a_bucket_purge_fault_keeps_the_bucket(
        self, config: Any, actor: Any
    ) -> None:
        _versioned_everything(config, actor)
        with property_fault(config, "batch_delete"), pytest.raises(DbError):
            _attrs(config, actor).delete_bucket()
        row = _attrs(config, actor).get_attr("a")
        assert row is not None and row["data"] == "x"
        with property_fault(config, "batch_delete"), pytest.raises(DbError):
            Buckets(actor_id=aid(actor), config=config).delete()
        assert _attrs(config, actor, "other").get_attr("b") is not None

    def test_a_bucket_purge_removes_rows_without_a_marker(
        self, config: Any, actor: Any
    ) -> None:
        _versioned_everything(config, actor)
        db = get_property(config)
        markers = [n for n in _rows(config, aid(actor)) if n.startswith("vn/b/")]
        db.batch_delete(actor_id=aid(actor) + "$ver", names=markers)
        _attrs(config, actor).delete_bucket()
        _attrs(config, actor, "other").delete_bucket()
        assert not [n for n in _rows(config, aid(actor)) if "/b/" in n]

    def test_a_replica_bucket_delete_reads_no_version_row(
        self, config: Any, actor: Any
    ) -> None:
        _attrs(config, actor, "remote:peer1").set_attr("x", "y")
        _attrs(config, actor, "_internal_test").set_attr("x", "y")
        with record_partitions(config) as seen:
            _attrs(config, actor, "remote:peer1").delete_bucket()
            _attrs(config, actor, "_internal_test").delete_bucket()
        assert not [p for p in seen if p.endswith("$ver")]
        with record_partitions(config) as seen:
            _attrs(config, actor).delete_bucket()
        assert [p for p in seen if p.endswith("$ver")]  # control


class TestScope:
    def test_replica_library_and_system_scopes_are_refused(
        self, config: Any, actor: Any
    ) -> None:
        """AC-40"""
        v = _v(actor)
        for bucket in (
            "remote:peer",
            "_internal",
            "mcp_tokens",
            "spa_access_tokens",
            "mcp_anything",
        ):
            with pytest.raises(NotVersionable):
                v.attribute(bucket, "a")
        for system in (constants.ACTINGWEB_SYSTEM_ACTOR, constants.OAUTH2_SYSTEM_ACTOR):
            with pytest.raises(NotVersionable):
                VersionStore(system, config).property("p")
            assert VersionStore(system, config).purge() == 0
        assert _rows(config, aid(actor)) == {}

    def test_every_bucket_literal_in_the_package_is_refused(self) -> None:
        """AC-40: every bucket name the library itself writes, found in its
        source: ``*BUCKET* = "..."`` assignments and ``bucket="..."``
        keywords."""
        from actingweb.versions import library_bucket_check

        versionable = library_bucket_check()
        root = pathlib.Path(constants.__file__).parent
        found: set[str] = set()
        for path in root.rglob("*.py"):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and isinstance(
                    node.value, ast.Constant
                ):
                    names = [
                        t.id if isinstance(t, ast.Name) else getattr(t, "attr", "")
                        for t in node.targets
                    ]
                    if any(re.search("bucket", n, re.I) for n in names) and isinstance(
                        node.value.value, str
                    ):
                        found.add(node.value.value)
                if isinstance(node, ast.keyword) and node.arg == "bucket":
                    if isinstance(node.value, ast.Constant) and isinstance(
                        node.value.value, str
                    ):
                        found.add(node.value.value)
        found.discard("")
        assert len(found) > 10
        assert sorted(b for b in found if versionable(b)) == []

    def test_an_actor_whose_id_ends_in_ver_is_never_written_to(
        self, config: Any
    ) -> None:
        """A pre-4.0 actor whose id is another actor's ``{id}$ver``."""
        base = "vershadow" + uuid_email().split("@")[0].replace("-", "")[:12]
        from actingweb.db import get_actor

        # Planted through the backend: 4.0 refuses '$' in a new id.
        assert get_actor(config).create(
            creator=uuid_email(), passphrase="pw", actor_id=base + "$ver"
        )
        get_property(config).set(actor_id=base + "$ver", name="own", value="kept")
        owner = Actor(config=config)
        assert owner.create(
            url="https://test.example.com/",
            creator=uuid_email(),
            passphrase="pw",
            actor_id=base,
        )
        try:
            with pytest.raises(NotVersionable):
                VersionStore(base, config).property("p").take("x")
            assert VersionStore(base, config).purge() == 0
            assert stored(config, base + "$ver", "own") == "kept"
        finally:
            owner.delete()
            get_property(config).set(actor_id=base + "$ver", name="own", value=None)
            shadow = get_actor(config)
            if shadow.get(actor_id=base + "$ver") is not None:
                shadow.delete()


class TestPurge:
    @pytest.mark.parametrize("versioning", [True, False])
    def test_purge_removes_everything_on_and_off(
        self, config: Any, actor: Any, versioning: bool
    ) -> None:
        """AC-64"""
        _versioned_everything(config, actor)
        removed = VersionStore(
            aid(actor), versions_config(versioning=versioning)
        ).purge()
        assert removed == 4
        assert _rows(config, aid(actor)) == {}
        assert stored(config, aid(actor), "p") == "v"

    @dynamodb_only
    def test_a_purge_of_many_items_batches_across_them(
        self, config: Any, actor: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AC-1 (thoughts/plans/2026-12-07-4-1-0rc2-fixes.md): 60 items of
        one version each go in ceil(60 / 25) row requests and as many
        marker requests, read with a few queries, not two writes and a
        read per item."""
        store = VersionStore(aid(actor), config)
        for i in range(60):
            store.list_element(f"k{i:02d}").take("v")
        counts = count_dynamodb_operations(monkeypatch)
        assert VersionStore(aid(actor), config).purge() == 60
        assert counts["BatchWriteItem"] >= 1  # control: the counter counts
        assert counts["BatchWriteItem"] <= 6
        assert 1 <= counts["Query"] <= 6
        assert _rows(config, aid(actor)) == {}

    def test_purge_counts_heads_of_spanned_and_multi_version_items(
        self, config: Any, actor: Any
    ) -> None:
        """AC-2: heads counted, body rows not, the scope left empty."""
        _versioned_everything(config, actor)  # 4 heads, one spanned
        item = _v(actor).property("q")
        item.take("x" * 7000)
        item.take("small")
        item.take("y" * 7000)
        _v(actor).attribute(BUCKET, "a").take("z" * 7000)
        assert VersionStore(aid(actor), config).purge() == 8
        assert _rows(config, aid(actor)) == {}

    def test_a_purge_interrupted_in_its_rows_keeps_their_markers(
        self, config: Any, actor: Any
    ) -> None:
        """AC-3: the first bulk delete removes one row and faults; every
        item that still has rows still has its marker; a repeat empties
        the scope."""
        _versioned_everything(config, actor)
        cls = type(get_property(config))
        real = cls.batch_delete
        calls = [0]

        def partial(self: Any, *a: Any, **k: Any) -> Any:
            calls[0] += 1
            if calls[0] == 1:
                names = list(k["names"])
                real(self, actor_id=k["actor_id"], names=names[:1])
                raise DbError("interrupted (simulated)")
            return real(self, *a, **k)

        with patch.object(cls, "batch_delete", partial), pytest.raises(DbError):
            VersionStore(aid(actor), config).purge()
        left = _rows(config, aid(actor))
        scopes_with_rows = {_scope_of(n) for n in left if n.startswith("v/")}
        assert scopes_with_rows  # control: the fault left rows
        for scope in scopes_with_rows:
            assert f"vn/{scope}" in left
        VersionStore(aid(actor), config).purge()
        assert _rows(config, aid(actor)) == {}

    def test_a_purge_interrupted_in_its_markers_finishes_on_a_repeat(
        self, config: Any, actor: Any
    ) -> None:
        """AC-3: a fault in the marker delete leaves no version row behind
        (rows go before markers) and a repeat removes the markers."""
        _versioned_everything(config, actor)
        cls = type(get_property(config))
        real = cls.batch_delete

        def markers_fail(self: Any, *a: Any, **k: Any) -> Any:
            if any(str(n).startswith("vn/") for n in k["names"]):
                raise DbError("interrupted (simulated)")
            return real(self, *a, **k)

        with patch.object(cls, "batch_delete", markers_fail), pytest.raises(DbError):
            VersionStore(aid(actor), config).purge()
        left = _rows(config, aid(actor))
        assert [n for n in left if n.startswith("vn/")]  # control: markers kept
        assert not [n for n in left if n.startswith("v/")]
        VersionStore(aid(actor), config).purge()
        assert _rows(config, aid(actor)) == {}

    @pytest.mark.parametrize("cut", ["mid_heads", "after_bodies", "in_part"])
    def test_a_purge_interrupted_between_chunks_leaves_no_head_without_its_bodies(
        self, config: Any, actor: Any, cut: str
    ) -> None:
        """AC-20: a purge cut short (between chunks of two names, or by a
        bulk delete that removes only some of its names, as a DynamoDB
        request may) leaves every version still listed readable."""
        _versioned_everything(config, actor)
        before = _rows(config, aid(actor))
        assert any("/c/" in n for n in before)  # control: a version has bodies
        cls = type(get_property(config))
        real = cls.batch_delete
        calls = [0]
        bodies_deleted = [False]

        def cut_short(self: Any, *a: Any, **k: Any) -> Any:
            calls[0] += 1
            names = list(k["names"])
            if cut == "mid_heads" and calls[0] == 2:
                raise DbError("interrupted (simulated)")
            if cut == "after_bodies" and bodies_deleted[0]:
                raise DbError("interrupted (simulated)")
            if cut == "in_part":
                # The body rows of the request go, its heads come back.
                real(
                    self,
                    actor_id=k["actor_id"],
                    names=[n for n in names if "/h/" not in n],
                )
                raise DbError("unprocessed (simulated)")
            result = real(self, *a, **k)
            bodies_deleted[0] = any("/c/" in n for n in names)
            return result

        chunk = 1000 if cut == "in_part" else 2
        with (
            patch.object(versions_module, "PURGE_CHUNK", chunk),
            patch.object(cls, "batch_delete", cut_short),
            pytest.raises(DbError),
        ):
            VersionStore(aid(actor), config).purge()
        left = _rows(config, aid(actor))
        heads_left = [n for n in left if "/h/" in n]
        if cut == "mid_heads":
            assert heads_left and len(left) < len(before)  # control: cut inside
        for head in heads_left:
            scope, _, version_id = head[len("v/") :].rpartition("/h/")
            bodies = [n for n in before if n.startswith(f"v/{scope}/c/{version_id}/")]
            assert all(b in left for b in bodies), head
        VersionStore(aid(actor), config).purge()
        assert _rows(config, aid(actor)) == {}

    def test_the_last_sweep_removes_a_racing_take_in_chunks(
        self, config: Any, actor: Any
    ) -> None:
        """AC-20: a take that lands while the purge deletes is removed by
        the sweep, which deletes in chunks too and counts the version."""
        _versioned_everything(config, actor)
        heads_before = sum(1 for n in _rows(config, aid(actor)) if "/h/" in n)
        cls = type(get_property(config))
        real = cls.batch_delete
        sizes: list[int] = []
        raced: list[Any] = []

        def racing(self: Any, *a: Any, **k: Any) -> Any:
            sizes.append(len(k["names"]))
            result = real(self, *a, **k)
            if not raced:
                raced.append(_v(actor).property("late").take("z" * 400_000))
            return result

        with (
            patch.object(versions_module, "PURGE_CHUNK", 2),
            patch.object(cls, "batch_delete", racing),
        ):
            removed = VersionStore(aid(actor), config).purge()
        assert raced  # control: the take ran inside the purge
        assert removed == heads_before + 1
        assert max(sizes) <= 2
        assert _rows(config, aid(actor)) == {}

    def test_a_marker_without_rows_is_removed(self, config: Any, actor: Any) -> None:
        """AC-4"""
        _versioned_everything(config, actor)
        db = get_property(config)
        rows = [n for n in _rows(config, aid(actor)) if n.startswith("v/p/")]
        db.batch_delete(actor_id=versions_module.ver_partition(aid(actor)), names=rows)
        assert "vn/p/p" in _rows(config, aid(actor))
        assert VersionStore(aid(actor), config).purge() == 2
        assert _rows(config, aid(actor)) == {}


class TestCreate:
    def test_a_recreated_actor_id_has_no_history(self, config: Any) -> None:
        """AC-73"""
        actor_id = "recreated" + uuid_email().split("@")[0].replace("-", "")[:16]
        first = Actor(config=config)
        assert first.create(
            url="https://test.example.com/",
            creator=uuid_email(),
            passphrase="pw",
            actor_id=actor_id,
        )
        VersionStore(actor_id, config).property("p").take("left")
        assert first.handle is not None and first.handle.delete()  # row only
        assert _rows(config, actor_id)
        again = Actor(config=config)
        assert again.create(
            url="https://test.example.com/",
            creator=uuid_email(),
            passphrase="pw",
            actor_id=actor_id,
        )
        try:
            assert _rows(config, actor_id) == {}
        finally:
            again.delete()

    def test_creating_an_existing_id_purges_nothing(
        self, config: Any, actor: Any
    ) -> None:
        """AC-73"""
        _v(actor).property("p").take("kept")
        again = Actor(config=config)
        assert not again.create(
            url="https://test.example.com/",
            creator=uuid_email(),
            passphrase="pw",
            actor_id=aid(actor),
        )
        assert len(_v(actor).property("p").all()) == 1

    def test_a_create_time_purge_fault_fails_the_create(self, config: Any) -> None:
        actor_id = "purgefault" + uuid_email().split("@")[0].replace("-", "")[:16]
        VersionStore(actor_id, config).property("p").take("left")
        with property_fault(config, "batch_delete"), pytest.raises(DbError):
            Actor(config=config).create(
                url="https://test.example.com/",
                creator=uuid_email(),
                passphrase="pw",
                actor_id=actor_id,
            )
        assert Actor(actor_id=actor_id, config=config).id is None
        assert _rows(config, actor_id)
        VersionStore(actor_id, config).purge()


class TestAdoptionAndResume:
    def test_an_adoption_clean_purges_versions(self, config: Any) -> None:
        """AC-71"""
        from actingweb import oauth2 as oauth2_module

        owner = create_core_actor(config, uuid_email(), auth_method=None)
        ActorInterface(owner).properties["notes"] = "kept"
        VersionStore(aid(owner), config).property("notes").take()
        try:
            result = oauth2_module.adopt_actor(
                owner, provider=None, config=config, hooks=None
            )
            assert result is not None and result.id == aid(owner)
            assert _rows(config, aid(owner)) == {}
            assert stored(config, aid(owner), "notes") == "kept"
        finally:
            Actor(actor_id=aid(owner), config=config).delete()

    def _unfinished(self, config: Any) -> str:
        from actingweb import deletion
        from actingweb.maintenance import deletions as command

        actor = create_core_actor(config, uuid_email())
        actor_id = aid(actor)
        deletion.create_leased_tombstone(
            actor_id,
            config,
            reason="deleted",
            notify_peers=True,
            hook_kwargs={},
            client_ids=[],
            now=__import__("datetime").datetime(
                2020, 1, 1, tzinfo=__import__("datetime").UTC
            ),
        )
        VersionStore(actor_id, config).property("p").take("left")
        assert actor.handle is not None and actor.handle.delete()
        (finding,) = command.scan(config, actor_id)
        assert finding.state == command.UNFINISHED
        return actor_id

    def test_an_unfinished_deletion_resume_purges_versions(self, config: Any) -> None:
        from actingweb.maintenance import deletions as command

        actor_id = self._unfinished(config)
        (finding,) = command.scan(config, actor_id)
        command._finish_one(config, finding, notify_peers=False)
        assert _rows(config, actor_id) == {}

    def test_a_purge_fault_in_resume_leaves_it_unfinished(self, config: Any) -> None:
        from actingweb.maintenance import deletions as command

        actor_id = self._unfinished(config)
        (finding,) = command.scan(config, actor_id)
        with property_fault(config, "batch_delete"), pytest.raises(DbError):
            command._finish_one(config, finding, notify_peers=False)
        (again,) = command.scan(config, actor_id)
        assert again.state == command.UNFINISHED
        command._finish_one(config, again, notify_peers=False)
        assert _rows(config, actor_id) == {}


class TestADeletionKeepsItsLeaseInsideABulkDelete:
    """AC-103: the finisher's lease keeper is the paced writes' progress
    hook for the whole of ``Actor.delete``."""

    def test_the_finisher_sets_its_keeper_as_the_progress_hook(
        self, config: Any
    ) -> None:
        from actingweb import deletion_finish, pacing

        victim = create_core_actor(config, uuid_email())
        kept: list[int] = []
        seen: list[Any] = []
        real = VersionStore.purge

        def recording(self: Any) -> int:
            seen.append(pacing._progress.get())
            return real(self)

        with (
            patch.object(
                deletion_finish, "_lease_keeper", lambda *a: lambda: kept.append(1)
            ),
            patch.object(VersionStore, "purge", recording),
        ):
            deletion_finish.finish_deletion(
                victim, config=config, hooks=None, origin="delete"
            )
        assert len(seen) == 1 and callable(seen[0])
        before = len(kept)
        seen[0]()
        assert len(kept) == before + 1
        assert pacing._progress.get() is None
