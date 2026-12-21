"""Version removal up to a cut-off, and the cut-off mint
(thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 1).

A cut-off is a value a mint returned. Every take reads the actor's floor
row once and mints above it, so a take that starts after the mint is above
the cut-off whatever its process clock. The slow-clock tests carry a
control: with the floor row deleted the same take lands at or below.

Runs on the backend ``DATABASE_BACKEND`` selects (the Full tier runs both).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import patch

import pytest

import actingweb.versions as versions_module
from actingweb import pacing
from actingweb.db import get_property
from actingweb.db.exceptions import DbError
from actingweb.versions import (
    Marker,
    VersioningError,
    VersioningNotConfigured,
    VersionNotFound,
    VersionRenamePending,
    VersionStore,
    encode_marker,
)
from tests._adoption_helpers import aid
from tests._versions_helpers import (
    new_actor,
    property_fault,
    slow_clock,
    versions_config,
)

pytestmark = pytest.mark.integration

FLOOR = "v/f/floor"
BUCKET = "notes"
BIG = "x" * 6000 + "é" * 100  # a spanned version: one head, one body row


@pytest.fixture
def config() -> Any:
    return versions_config()


@pytest.fixture
def actor(config: Any) -> Iterator[Any]:
    actor = new_actor(config)
    yield actor
    VersionStore(aid(actor), config).purge()
    actor.delete()


def _store(config: Any, actor: Any) -> VersionStore:
    return VersionStore(aid(actor), config)


def _partition(actor: Any) -> str:
    return aid(actor) + "$ver"


def _rows(config: Any, actor: Any) -> dict[str, str]:
    return dict(
        get_property(config).get_range(
            actor_id=_partition(actor), lower="!", upper="\U0010ffff"
        )
        or {}
    )


def _drop_floor(config: Any, actor: Any) -> None:
    get_property(config).batch_delete(actor_id=_partition(actor), names=[FLOOR])


def _ids_in(names: Any) -> set[str]:
    """The version ids that row names carry (heads and bodies)."""
    out: set[str] = set()
    for name in names:
        for sep in ("/h/", "/c/"):
            if sep in name:
                out.add(name.rsplit(sep, 1)[1].split("/", 1)[0])
    return out


KINDS = ["property", "attribute", "element"]


def _item(config: Any, actor: Any, kind: str) -> Any:
    store = _store(config, actor)
    if kind == "property":
        return store.property("p")
    if kind == "attribute":
        return store.attribute(BUCKET, "a")
    return store.list_element("k")


def _listed(config: Any, actor: Any, kind: str) -> list[Any]:
    store = _store(config, actor)
    if kind == "property":
        return store.properties()
    if kind == "attribute":
        return store.attributes(BUCKET)
    return store.list_elements()


def _five(item: Any) -> tuple[list[Any], str, list[Any]]:
    """Three versions, a cut-off minted, two more: (below, cutoff, above)."""
    below = [item.take("a"), item.take(BIG), item.take("c")]
    cutoff = item.mint_cutoff()
    above = [item.take("d"), item.take(BIG + "e")]
    return below, cutoff, above


# --- Removal ------------------------------------------------------------------


class TestRemoval:
    @pytest.mark.parametrize("kind", KINDS)
    def test_versions_at_or_below_are_not_listed_or_readable(
        self, config: Any, actor: Any, kind: str
    ) -> None:
        """AC-1"""
        item = _item(config, actor, kind)
        below, cutoff, above = _five(item)
        assert cutoff == below[-1].id
        assert item.remove_all(up_to=cutoff) == 3
        assert [v.id for v in item.all()] == [above[1].id, above[0].id]
        for v in below:
            with pytest.raises(VersionNotFound):
                item.get(v.id)

    @pytest.mark.parametrize("kind", KINDS)
    def test_no_row_at_or_below_remains(
        self, config: Any, actor: Any, kind: str
    ) -> None:
        """AC-2: also a body row no head names, however young (no grace)."""
        item = _item(config, actor, kind)
        below, cutoff, _above = _five(item)
        scope = item._scope
        # A young orphan body at or below the cut-off (a take that faulted).
        get_property(config).set(
            actor_id=_partition(actor),
            name=f"v/{scope}/c/{below[0].id[:13]}-00000000000000ff/0000",
            value='"x"',
        )
        item.remove_all(up_to=cutoff)
        left = _ids_in(_rows(config, actor))
        assert all(vid > cutoff for vid in left), left

    @pytest.mark.parametrize("kind", KINDS)
    def test_versions_above_read_back(self, config: Any, actor: Any, kind: str) -> None:
        """AC-3"""
        item = _item(config, actor, kind)
        _below, cutoff, above = _five(item)
        item.remove_all(up_to=cutoff)
        assert item.get(above[0].id).content == "d"
        assert item.get(above[1].id).content == BIG + "e"

    def test_without_a_cutoff_the_grace_still_applies(
        self, config: Any, actor: Any
    ) -> None:
        """AC-4: VHS-9 as today: a young body no head names stays."""
        item = _item(config, actor, "property")
        item.take("a")
        young = versions_module.new_gen()
        name = f"v/p/p/c/{young}/0000"
        get_property(config).set(actor_id=_partition(actor), name=name, value='"x"')
        assert item.remove_all() == 1
        assert name in _rows(config, actor)

    @pytest.mark.parametrize("kind", KINDS)
    def test_an_emptied_item_is_not_listed(
        self, config: Any, actor: Any, kind: str
    ) -> None:
        """AC-5"""
        item = _item(config, actor, kind)
        item.take("a")
        item.take("b")
        cutoff = item.mint_cutoff()
        assert [i.name for i in _listed(config, actor, kind)]
        assert item.remove_all(up_to=cutoff) == 2
        assert _listed(config, actor, kind) == []

    @pytest.mark.parametrize("kind", KINDS)
    def test_the_listing_names_the_newest_remaining(
        self, config: Any, actor: Any, kind: str
    ) -> None:
        """AC-6"""
        item = _item(config, actor, kind)
        _below, cutoff, above = _five(item)
        item.remove_all(up_to=cutoff)
        listed = _listed(config, actor, kind)
        assert [i.newest.id for i in listed] == [above[1].id]

    @pytest.mark.parametrize("half", [False, True])
    def test_a_repeat_right_after_a_stop_leaves_no_body_row(
        self, config: Any, actor: Any, half: bool
    ) -> None:
        """AC-7: stopped after the heads went (or with half a request
        applied), repeated at once: no row at or below the cut-off."""
        item = _item(config, actor, "property")
        below = [item.take(BIG), item.take(BIG + "2"), item.take("c")]
        cutoff = item.mint_cutoff()
        cls = type(get_property(config))
        real = cls.batch_delete
        stopped: list[int] = []

        def stop_once(self: Any, *a: Any, **k: Any) -> Any:
            names = list(k.get("names") or [])
            if stopped:
                return real(self, *a, **k)
            stopped.append(1)
            if half:
                real(self, actor_id=k["actor_id"], names=names[: len(names) // 2])
            else:
                real(self, *a, **k)
            raise DbError("batch delete (simulated)", k.get("actor_id"))

        with patch.object(cls, "batch_delete", stop_once), pytest.raises(DbError):
            item.remove_all(up_to=cutoff)
        # Listed versions are readable whatever applied.
        for info in item.all():
            assert item.get(info.id).content is not None
        item.remove_all(up_to=cutoff)
        left = _ids_in(_rows(config, actor))
        assert not (left & {v.id for v in below}), left

    def test_a_pending_rename_refuses(self, config: Any, actor: Any) -> None:
        """AC-9 (VHS-12)"""
        item = _item(config, actor, "element")
        info = item.take("a")
        cutoff = item.mint_cutoff()
        get_property(config).set(
            actor_id=_partition(actor),
            name="vn/l/k",
            value=encode_marker(
                Marker(
                    item=["k"],
                    newest={"id": info.id, "ts": 1, "meta": None},
                    renaming_to="k2",
                )
            ),
        )
        with pytest.raises(VersionRenamePending):
            item.remove_all(up_to=cutoff)
        assert f"v/l/k/h/{info.id}" in _rows(config, actor)

    def test_a_cutoff_above_the_floor_is_refused(self, config: Any, actor: Any) -> None:
        """AC-81"""
        item = _item(config, actor, "property")
        item.take("a")
        cutoff = item.mint_cutoff()
        later = item.take("b")
        with pytest.raises(ValueError, match="mint"):
            item.remove_all(up_to=later.id)
        assert len(item.all()) == 2
        assert cutoff < later.id

    def test_a_cutoff_with_no_floor_is_refused(self, config: Any, actor: Any) -> None:
        """AC-81"""
        item = _item(config, actor, "property")
        info = item.take("a")
        with pytest.raises(ValueError, match="mint"):
            item.remove_all(up_to=info.id)
        assert len(item.all()) == 1

    def test_a_malformed_cutoff_is_refused(self, config: Any, actor: Any) -> None:
        item = _item(config, actor, "property")
        item.take("a")
        item.mint_cutoff()
        with pytest.raises(ValueError):
            item.remove_all(up_to="not-an-id")
        assert len(item.all()) == 1

    def test_a_pinned_version_at_or_below_goes(self, config: Any, actor: Any) -> None:
        item = _item(config, actor, "property")
        info = item.take("a", pinned=True)
        cutoff = item.mint_cutoff()
        assert item.remove_all(up_to=cutoff) == 1
        assert item.all() == []
        assert info.pinned

    def test_rows_above_the_cutoff_are_not_read(self, config: Any, actor: Any) -> None:
        item = _item(config, actor, "property")
        _below, cutoff, above = _five(item)
        cls = type(get_property(config))
        real = cls.get_range
        returned: list[str] = []

        def recording(self: Any, *a: Any, **k: Any) -> Any:
            out = real(self, *a, **k)
            returned.extend(out or {})
            return out

        with patch.object(cls, "get_range", recording):
            item.remove_all(up_to=cutoff)
        assert not (_ids_in(returned) & {v.id for v in above}), returned


# --- The mint -----------------------------------------------------------------


def _floor(config: Any, actor: Any) -> str | None:
    raw = get_property(config).get(actor_id=_partition(actor), name=FLOOR)
    return None if raw is None else str(json.loads(raw)["floor"])


class TestMint:
    def test_a_key_cutoff_covers_a_head_the_marker_lags(
        self, config: Any, actor: Any
    ) -> None:
        """AC-10"""
        item = _item(config, actor, "property")
        first = item.take("a")
        second = item.take("b")
        # The marker lags: it still names the first version.
        get_property(config).set(
            actor_id=_partition(actor),
            name="vn/p/p",
            value=encode_marker(
                Marker(item=["p"], newest={"id": first.id, "ts": 1, "meta": None})
            ),
        )
        assert item.mint_cutoff() >= second.id

    def test_a_prefix_cutoff_covers_every_key(self, config: Any, actor: Any) -> None:
        """AC-11"""
        store = _store(config, actor)
        ids = [
            store.list_element("a1").take("x").id,
            store.list_element("a2").take("x").id,
            store.list_element("a1").take("y").id,
        ]
        assert store.mint_list_elements_cutoff("a") >= max(ids)
        attr_ids = [
            store.attribute_list_element(BUCKET, "m1").take("x").id,
            store.attribute_list_element(BUCKET, "m2").take("x").id,
        ]
        assert store.mint_attribute_list_elements_cutoff(BUCKET, "m") >= max(attr_ids)

    def test_a_prefix_cutoff_covers_a_key_filed_under_its_digest(
        self, config: Any, actor: Any
    ) -> None:
        store = _store(config, actor)
        long_key = "a" + "x" * 300
        info = store.list_element(long_key).take("v")
        assert "/~" in [n for n in _rows(config, actor) if "/h/" in n][0]
        assert store.mint_list_elements_cutoff("a") >= info.id

    def test_a_take_on_a_slow_clock_is_above(self, config: Any, actor: Any) -> None:
        """AC-12, with its control."""
        item = _item(config, actor, "property")
        item.take("a")
        cutoff = item.mint_cutoff()
        item.remove_all(up_to=cutoff)
        with slow_clock(10):
            above = item.take("b")
        assert above.id > cutoff
        # Control: with no floor, the same take lands at or below.
        item.remove_all(up_to=cutoff)
        item.remove(above.id)
        _drop_floor(config, actor)
        with slow_clock(10):
            control = item.take("c")
        assert control.id <= cutoff

    def test_a_key_made_after_a_prefix_mint_is_above(
        self, config: Any, actor: Any
    ) -> None:
        """AC-66, with its control."""
        store = _store(config, actor)
        store.list_element("a1").take("x")
        cutoff = store.mint_list_elements_cutoff("a")
        with slow_clock(10):
            fresh = store.list_element("a3").take("y")
        assert fresh.id > cutoff
        store.list_element("a3").remove(fresh.id)
        _drop_floor(config, actor)
        with slow_clock(10):
            control = store.list_element("a4").take("y")
        assert control.id <= cutoff

    def test_a_mint_with_nothing_stored(self, config: Any, actor: Any) -> None:
        """AC-67, with its control."""
        item = _item(config, actor, "property")
        cutoff = item.mint_cutoff()
        assert _floor(config, actor) == cutoff
        assert item.remove_all(up_to=cutoff) == 0
        with slow_clock(10):
            later = item.take("a")
        assert later.id > cutoff
        item.remove(later.id)
        _drop_floor(config, actor)
        with slow_clock(10):
            control = item.take("b")
        assert control.id <= cutoff

    def test_a_lower_mint_never_lowers_the_floor(self, config: Any, actor: Any) -> None:
        store = _store(config, actor)
        old = store.property("old").take("a")
        new = store.property("new").take("b")
        assert store.property("new").mint_cutoff() == new.id
        assert store.property("old").mint_cutoff() == old.id
        assert _floor(config, actor) == new.id

    def test_a_mint_at_or_below_the_floor_writes_nothing(
        self, config: Any, actor: Any
    ) -> None:
        item = _item(config, actor, "property")
        item.take("a")
        item.mint_cutoff()
        cls = type(get_property(config))
        writes: list[str] = []
        with (
            patch.object(cls, "set", lambda *a, **k: writes.append("set")),
            patch.object(
                cls, "create_if_not_exists", lambda *a, **k: writes.append("create")
            ),
            patch.object(
                cls, "set_if_value_equals", lambda *a, **k: writes.append("cas")
            ),
        ):
            item.mint_cutoff()
        assert writes == []

    def test_a_faulted_floor_write_returns_no_cutoff(
        self, config: Any, actor: Any
    ) -> None:
        item = _item(config, actor, "property")
        item.take("a")
        with (
            property_fault(
                config, "create_if_not_exists", lambda *a, **k: k.get("name") == FLOOR
            ) as hits,
            pytest.raises(DbError),
        ):
            item.mint_cutoff()
        assert hits[0] == 1
        assert _floor(config, actor) is None

    def test_a_take_whose_floor_read_faults_stores_nothing(
        self, config: Any, actor: Any
    ) -> None:
        item = _item(config, actor, "property")
        with (
            property_fault(config, "get", lambda *a, **k: k.get("name") == FLOOR),
            pytest.raises(DbError),
        ):
            item.take("a")
        assert _rows(config, actor) == {}

    def test_an_unparseable_floor_stops_the_take(self, config: Any, actor: Any) -> None:
        """AC-82"""
        item = _item(config, actor, "property")
        get_property(config).set(actor_id=_partition(actor), name=FLOOR, value="{bad")
        with pytest.raises(DbError):
            item.take("a")
        assert set(_rows(config, actor)) == {FLOOR}

    def test_a_far_future_head_refuses_the_mint(self, config: Any, actor: Any) -> None:
        item = _item(config, actor, "property")
        item.take("a")
        ahead = f"{int((time.time() + 2 * 86400) * 1000):013d}-00000000000000aa"
        get_property(config).set(
            actor_id=_partition(actor), name=f"v/p/p/h/{ahead}", value="{}"
        )
        with pytest.raises(VersioningError, match="ahead"):
            item.mint_cutoff()
        assert _floor(config, actor) is None

    def test_a_mint_for_a_wiped_actor_writes_nothing(self, config: Any) -> None:
        actor = new_actor(config)
        actor_id = aid(actor)
        VersionStore(actor_id, config).property("p").take("a")
        actor.delete()
        with pytest.raises(VersioningError, match="gone"):
            VersionStore(actor_id, config).property("p").mint_cutoff()
        assert get_property(config).get(actor_id=actor_id + "$ver", name=FLOOR) is None

    def test_a_wipe_removes_a_lone_floor_row(self, config: Any) -> None:
        actor = new_actor(config)
        actor_id = aid(actor)
        VersionStore(actor_id, config).property("p").mint_cutoff()
        assert get_property(config).get(actor_id=actor_id + "$ver", name=FLOOR)
        actor.delete()
        assert (
            get_property(config).get_range(
                actor_id=actor_id + "$ver", lower="!", upper="\U0010ffff"
            )
            or {}
        ) == {}

    def test_a_live_purge_keeps_the_floor(self, config: Any, actor: Any) -> None:
        """Phase 1 outside voice: a purge of a live actor (adoption, ``purge
        --live``) keeps the floor, so a cut-off minted before it stays below
        every later take, also on a slow clock, and stays valid."""
        item = _item(config, actor, "property")
        item.take("a")
        cutoff = item.mint_cutoff()
        _store(config, actor).purge(keep_floor=True)
        assert set(_rows(config, actor)) == {FLOOR}
        with slow_clock(10):
            later = item.take("b")
        assert later.id > cutoff
        assert item.remove_all(up_to=cutoff) == 0
        assert [v.id for v in item.all()] == [later.id]

    def test_a_live_purge_removes_an_unparseable_floor(
        self, config: Any, actor: Any
    ) -> None:
        """The repair the guide names for a floor row that stops every take."""
        item = _item(config, actor, "property")
        get_property(config).set(actor_id=_partition(actor), name=FLOOR, value="{bad")
        _store(config, actor).purge(keep_floor=True)
        assert _rows(config, actor) == {}
        item.take("a")

    def test_a_purge_without_keep_floor_removes_it(
        self, config: Any, actor: Any
    ) -> None:
        item = _item(config, actor, "property")
        item.take("a")
        item.mint_cutoff()
        _store(config, actor).purge()
        assert _rows(config, actor) == {}

    def test_a_mint_over_a_head_whose_last_name_is_malformed(
        self, config: Any, actor: Any
    ) -> None:
        """Phase 1 outside voice: the fallback read takes every valid head
        name, also one whose value does not parse."""
        item = _item(config, actor, "property")
        item.take("a")
        unparseable = f"{int(time.time() * 1000) + 5:013d}-00000000000000bb"
        get_property(config).set(
            actor_id=_partition(actor), name=f"v/p/p/h/{unparseable}", value="{bad"
        )
        get_property(config).set(
            actor_id=_partition(actor), name="v/p/p/h/zzzz", value="{}"
        )
        assert item.mint_cutoff() >= unparseable

    def test_mint_and_removal_with_versioning_off_raise(self) -> None:
        on = versions_config()
        off = versions_config(versioning=False)
        actor = new_actor(on)
        try:
            item = VersionStore(aid(actor), on).property("p")
            item.take("a")
            cutoff = item.mint_cutoff()
            store = VersionStore(aid(actor), off)
            calls: list[Callable[[], Any]] = [
                lambda: store.property("p").mint_cutoff(),
                lambda: store.property("p").remove_all(up_to=cutoff),
                lambda: store.list_element("k").mint_cutoff(),
                lambda: store.mint_list_elements_cutoff("k"),
                lambda: store.remove_list_elements("k", up_to=cutoff),
            ]
            for call in calls:
                with pytest.raises(VersioningNotConfigured):
                    call()
        finally:
            VersionStore(aid(actor), on).purge()
            actor.delete()


# --- By prefix ----------------------------------------------------------------


class TestPrefix:
    def test_removal_by_prefix_up_to_a_cutoff(self, config: Any, actor: Any) -> None:
        """AC-65, on property-list and attribute-list elements."""
        store = _store(config, actor)
        store.list_element("a1").take("x")
        store.list_element("a2").take(BIG)
        other = store.list_element("b1").take("x")
        cutoff = store.mint_list_elements_cutoff("a")
        kept = store.list_element("a1").take("y")
        assert store.remove_list_elements("a", up_to=cutoff) == 2
        assert [v.id for v in store.list_element("a1").all()] == [kept.id]
        assert store.list_element("a2").all() == []
        assert [v.id for v in store.list_element("b1").all()] == [other.id]
        assert [i.name for i in store.list_elements()] == ["a1", "b1"]

        store.attribute_list_element(BUCKET, "m1").take("x")
        cut = store.mint_attribute_list_elements_cutoff(BUCKET, "m")
        above = store.attribute_list_element(BUCKET, "m1").take("y")
        assert store.remove_attribute_list_elements(BUCKET, "m", up_to=cut) == 1
        assert [v.id for v in store.attribute_list_element(BUCKET, "m1").all()] == [
            above.id
        ]

    def test_a_pending_rename_under_the_prefix_stops_there(
        self, config: Any, actor: Any
    ) -> None:
        store = _store(config, actor)
        store.list_element("a1").take("x")
        second = store.list_element("a2").take("x")
        cutoff = store.mint_list_elements_cutoff("a")
        get_property(config).set(
            actor_id=_partition(actor),
            name="vn/l/a2",
            value=encode_marker(
                Marker(
                    item=["a2"],
                    newest={"id": second.id, "ts": 1, "meta": None},
                    renaming_to="z",
                )
            ),
        )
        with pytest.raises(VersionRenamePending):
            store.remove_list_elements("a", up_to=cutoff)
        assert store.list_element("a1").all() == []
        assert f"v/l/a2/h/{second.id}" in _rows(config, actor)

    def test_progress_is_reported_for_every_key(self, config: Any, actor: Any) -> None:
        store = _store(config, actor)
        for key in ("a1", "a2", "a3"):
            store.list_element(key).take("x")
        cutoff = store.mint_list_elements_cutoff("a")
        reports: list[int] = []
        with pacing.progress_hook(lambda: reports.append(1)):
            store.remove_list_elements("a", up_to=cutoff)
        assert len(reports) >= 3

    def test_a_stop_from_the_progress_hook_is_raised_as_itself(
        self, config: Any, actor: Any
    ) -> None:
        """AC-98, the removal case: the hook's own exception, not a
        ``DbError``, on both databases."""

        class Stop(Exception):
            pass

        store = _store(config, actor)
        for key in ("a1", "a2"):
            store.list_element(key).take("x")
        cutoff = store.mint_list_elements_cutoff("a")

        def stop() -> None:
            raise Stop()

        with pytest.raises(Stop), pacing.progress_hook(stop):
            store.remove_list_elements("a", up_to=cutoff)

    def test_a_malformed_prefix_cutoff_is_refused_before_any_key(
        self, config: Any, actor: Any
    ) -> None:
        store = _store(config, actor)
        store.list_element("a1").take("x")
        store.mint_list_elements_cutoff("a")
        later = store.list_element("a1").take("y")
        with pytest.raises(ValueError, match="mint"):
            store.remove_list_elements("a", up_to=later.id)
        assert len(store.list_element("a1").all()) == 2


# --- Races --------------------------------------------------------------------


class TestRaces:
    def test_a_take_started_after_the_mint_reads_back(
        self, config: Any, actor: Any
    ) -> None:
        """AC-8: a spanned take on a slow clock, paused after its bodies
        while the removal runs."""
        item = _item(config, actor, "property")
        item.take("old")
        cutoff = item.mint_cutoff()
        cls = type(get_property(config))
        real = cls.set
        ran: list[int] = []

        def remove_between(self: Any, *a: Any, **k: Any) -> Any:
            out = real(self, *a, **k)
            if "/c/" in str(k.get("name")) and not ran:
                ran.append(_item(config, actor, "property").remove_all(up_to=cutoff))
            return out

        with slow_clock(10), patch.object(cls, "set", remove_between):
            info = item.take(BIG)
        assert ran == [1]
        assert info.id > cutoff
        assert item.get(info.id).content == BIG

    def test_a_key_renamed_after_the_mint_keeps_its_versions(
        self, config: Any, actor: Any
    ) -> None:
        """A documented limit: the versions move with the key and a removal
        under the old key no longer finds them."""
        store = _store(config, actor)
        info = store.list_element("k").take("x")
        cutoff = store.list_element("k").mint_cutoff()
        assert store.list_element("k").rename("k2") == 1
        assert store.list_element("k").remove_all(up_to=cutoff) == 0
        assert [v.id for v in store.list_element("k2").all()] == [info.id]
