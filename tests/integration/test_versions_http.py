"""Version history over HTTP (thoughts/plans/2026-11-26-version-history-and-restore.md:
AC-11, AC-12, AC-33): versions never appear in ``/properties``, for the
owner or a peer; an HTTP delete keeps history; a delete-route hook can take
a version of the value being deleted.

The main test app runs with ``with_versioning()``; versions are taken
in-process through the app's own config.
"""

from __future__ import annotations

from typing import Any

import requests

from actingweb.versions import VersionStore


def _config() -> Any:
    from .conftest import TEST_APP_CONFIG

    return TEST_APP_CONFIG["config"]


def _put(actor: dict[str, Any], name: str, value: str) -> None:
    response = requests.put(
        f"{actor['url']}/properties/{name}",
        data=value,
        headers={"Content-Type": "text/plain"},
        auth=(actor["creator"], actor["passphrase"]),
    )
    assert response.status_code in (200, 201, 204), response.text


def _versions(actor: dict[str, Any]) -> VersionStore:
    return VersionStore(actor["id"], _config())


class TestVersionsOverHttp:
    def test_properties_over_http_never_show_versions(self, actor_factory: Any) -> None:
        """AC-11"""
        actor = actor_factory.create("versions-http@example.com")
        _put(actor, "note", "one")
        _versions(actor).property("note").take()
        _versions(actor).property("ghost").take("only a version")
        response = requests.get(
            f"{actor['url']}/properties",
            auth=(actor["creator"], actor["passphrase"]),
        )
        assert response.status_code == 200
        assert set(response.json()) == {"note"}
        assert response.json()["note"] == "one"
        missing = requests.get(
            f"{actor['url']}/properties/ghost",
            auth=(actor["creator"], actor["passphrase"]),
        )
        assert missing.status_code == 404
        assert len(_versions(actor).property("ghost").all()) == 1  # control

    def test_a_peer_never_receives_versions(
        self, actor_factory: Any, trust_helper: Any
    ) -> None:
        """AC-12"""
        owner = actor_factory.create("versions-owner@example.com")
        peer = actor_factory.create("versions-peer@example.com")
        trust = trust_helper.establish(owner, peer, "friend")
        _put(owner, "shared", "value")
        _versions(owner).property("shared").take("older value")
        response = requests.get(
            f"{owner['url']}/properties",
            headers={"Authorization": f"Bearer {trust['secret']}"},
        )
        # The peer reads the property: the body check below is not vacuous.
        assert response.status_code == 200, response.text
        body = response.text
        assert "value" in body
        assert "older value" not in body
        assert "$ver" not in body and "vn/" not in body

    def test_an_http_delete_keeps_history(self, actor_factory: Any) -> None:
        """AC-33"""
        actor = actor_factory.create("versions-delete@example.com")
        _put(actor, "note", "one")
        _versions(actor).property("note").take()
        response = requests.delete(
            f"{actor['url']}/properties/note",
            auth=(actor["creator"], actor["passphrase"]),
        )
        assert response.status_code in (200, 204)
        assert [v.content for v in _versions(actor).property("note")] == ["one"]

    def test_a_take_inside_a_delete_route_hook_holds_the_deleted_value(
        self, actor_factory: Any
    ) -> None:
        actor = actor_factory.create("versions-hook@example.com")
        _put(actor, "versioned_on_delete", "the old value")
        assert _versions(actor).property("versioned_on_delete").all() == []
        response = requests.delete(
            f"{actor['url']}/properties/versioned_on_delete",
            auth=(actor["creator"], actor["passphrase"]),
        )
        assert response.status_code in (200, 204)
        assert [
            v.content for v in _versions(actor).property("versioned_on_delete")
        ] == ["the old value"]
