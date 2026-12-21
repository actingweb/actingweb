"""``actingweb-versions`` (AC-65): ``report`` prints an actor's items,
versions and bytes; ``purge`` writes only with ``--apply`` and a live actor
only with ``--live``. The store-first and no-prefix cases are in
``tests/test_operator_command_store.py``.

Runs on the backend ``DATABASE_BACKEND`` selects.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from actingweb.db import get_property
from actingweb.maintenance import versions as command
from actingweb.versions import VersionStore
from tests._adoption_helpers import aid
from tests._versions_helpers import BACKEND, new_actor, versions_config

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _same_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_BACKEND", BACKEND)
    monkeypatch.setenv("AWS_DB_PREFIX", "test")


@pytest.fixture
def config() -> Any:
    return versions_config()


@pytest.fixture
def actor(config: Any) -> Iterator[Any]:
    actor = new_actor(config)
    store = VersionStore(aid(actor), config)
    store.property("p").take("v")
    store.property("p").take("x" * 6000)
    store.property("q").take({"a": 1})
    yield actor
    store.purge()
    actor.delete()


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    capsys.readouterr()
    code = command.main(list(argv))
    return code, capsys.readouterr().out


def _rows(config: Any, actor_id: str) -> dict[str, str]:
    return dict(
        get_property(config).get_range(
            actor_id=actor_id + "$ver", lower="!", upper="\U0010ffff"
        )
        or {}
    )


def test_report_prints_items_versions_and_bytes(
    config: Any, actor: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _run(capsys, "report", "--actor", aid(actor))
    assert code == 0
    assert f"{aid(actor)}\tlive\t2\t3\t{3 + 6002 + 7}\t0" in out


def test_purge_writes_only_with_apply(
    config: Any, actor: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    gone_id = aid(actor)
    handle = actor.handle
    assert handle is not None and handle.delete()  # the row only: versions left
    code, out = _run(capsys, "purge", "--actor", gone_id)
    assert code == 1 and "gone, would remove 3 versions of 2 items" in out
    assert _rows(config, gone_id)
    code, out = _run(capsys, "purge", "--actor", gone_id, "--apply")
    assert code == 0 and "gone, removed 3 versions" in out
    assert _rows(config, gone_id) == {}


def test_purge_of_a_live_actor_needs_the_live_flag(
    config: Any, actor: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    ids = tmp_path / "ids.txt"
    ids.write_text(f"# erasure requests\n{aid(actor)}\n")
    code, out = _run(capsys, "purge", "--ids-file", str(ids), "--apply")
    assert code == 1 and "live, skipped" in out
    assert _rows(config, aid(actor))
    code, out = _run(capsys, "purge", "--ids-file", str(ids), "--live", "--apply")
    assert code == 0 and "live, removed 3 versions" in out
    assert _rows(config, aid(actor)) == {}


def test_report_without_an_actor_lists_every_actor_with_versions(
    config: Any, actor: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _run(capsys, "report")
    assert code == 0 and f"{aid(actor)}\tlive\t2\t3\t" in out


def test_report_counts_orphan_bodies(
    config: Any, actor: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    get_property(config).set(
        actor_id=aid(actor) + "$ver",
        name="v/p/p/c/1796083200000-0000000000000001/0000",
        value='"lost"',
    )
    code, out = _run(capsys, "report", "--actor", aid(actor))
    assert code == 0
    assert f"{aid(actor)}\tlive\t2\t3\t{3 + 6002 + 7}\t1" in out


def test_ids_file_comments_and_orphan_report_ids(
    config: Any, actor: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Verification 2026-12-01, Issue 11: an indented comment is a comment,
    and an id as the orphan report prints it (``{id}$ver``) names its actor."""
    gone_id = aid(actor)
    handle = actor.handle
    assert handle is not None and handle.delete()
    ids = tmp_path / "ids.txt"
    ids.write_text(f"   # erasure requests\n  {gone_id}$ver  \n")
    code, out = _run(capsys, "purge", "--ids-file", str(ids), "--apply")
    assert code == 0, out
    assert f"{gone_id}: gone, removed 3 versions" in out
    assert "#" not in out.split("store:")[-1].split("\n", 1)[1]
    assert _rows(config, gone_id) == {}


def test_the_floor_row_is_not_counted_and_is_purged(
    config: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC-68 (thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md):
    the floor is printed apart from the version rows and is no orphan; a
    floor-only partition of a gone actor makes the dry run exit 1 and
    ``--apply`` removes it; ``purge_bucket`` leaves it."""
    actor = new_actor(config)
    actor_id = aid(actor)
    store = VersionStore(actor_id, config)
    store.attribute("notes", "a").take("v")
    store.property("p").take("v")
    store.property("p").mint_cutoff()
    code, out = _run(capsys, "report", "--actor", actor_id)
    assert code == 0
    assert "\tbytes\torphan_bodies\tfloor\n" in out
    assert f"{actor_id}\tlive\t2\t2\t6\t0\t1" in out
    assert store.report() == {
        "items": 2,
        "versions": 2,
        "bytes": 6,
        "orphan_bodies": 0,
        "floor": 1,
    }
    store.purge_bucket("notes")
    assert "v/f/floor" in _rows(config, actor_id)
    store.property("p").remove_all()
    handle = actor.handle
    assert handle is not None and handle.delete()  # the row only: the floor left
    assert set(_rows(config, actor_id)) == {"v/f/floor"}
    code, out = _run(capsys, "purge", "--actor", actor_id)
    assert code == 1 and "the floor row" in out
    code, out = _run(capsys, "purge", "--actor", actor_id, "--apply")
    assert code == 0
    assert _rows(config, actor_id) == {}
    assert store.report()["floor"] == 0


def test_a_live_purge_keeps_the_floor(
    config: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """Phase 1 outside voice: ``purge --live`` keeps a live actor's cut-off
    floor, so a later mint cannot make an older cut-off valid again."""
    actor = new_actor(config)
    actor_id = aid(actor)
    try:
        store = VersionStore(actor_id, config)
        store.property("p").take("v")
        store.property("p").mint_cutoff()
        code, out = _run(capsys, "purge", "--actor", actor_id, "--live")
        assert code == 1 and "the floor row" not in out
        code, _out = _run(capsys, "purge", "--actor", actor_id, "--live", "--apply")
        assert code == 0
        assert set(_rows(config, actor_id)) == {"v/f/floor"}
    finally:
        actor.delete()
    assert _rows(config, actor_id) == {}
