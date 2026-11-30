"""``ActingWebApp.with_list_head_fields()``: which declaration a list gets,
and what is refused when the application is configured (list-hooks plan,
Phase 3, AC-25)."""

from typing import Any

import pytest

from actingweb.interface import ActingWebApp


def _app() -> ActingWebApp:
    return ActingWebApp(
        aw_type="urn:actingweb:test:head_fields",
        database="dynamodb",
        fqdn="head-fields.example.com",
        proto="https://",
    )


def test_precedence() -> None:
    app = _app().with_list_head_fields(
        property_lists={
            "docs": ["exact"],
            "do*": ["short"],
            "doc*": ["longer"],
            "*": ["any"],
        },
        attribute_lists={
            ("remote:*", "docs"): ["bucket-prefix, exact name"],
            ("remote:*", "*"): ["bucket-prefix, any name"],
            ("remote:abc", "*"): ["exact bucket, any name"],
            ("*", "docs"): ["any bucket"],
        },
    )
    declared = app.get_config().list_head_fields
    assert declared is not None
    assert declared.for_property_list("docs") == ("exact",)
    assert declared.for_property_list("docx") == ("longer",)
    assert declared.for_property_list("dox") == ("short",)
    assert declared.for_property_list("notes") == ("any",)
    assert declared.for_attribute_list("remote:abc", "docs") == (
        "exact bucket, any name",
    )
    assert declared.for_attribute_list("remote:xyz", "docs") == (
        "bucket-prefix, exact name",
    )
    assert declared.for_attribute_list("remote:xyz", "notes") == (
        "bucket-prefix, any name",
    )
    assert declared.for_attribute_list("local", "docs") == ("any bucket",)
    # The bucket decides first: the best bucket pattern has no name match.
    assert declared.for_attribute_list("local", "notes") is None
    assert declared.max_bytes == 1024


def test_no_match_is_none() -> None:
    declared = (
        _app()
        .with_list_head_fields(property_lists={"docs": ["id"]})
        .get_config()
        .list_head_fields
    )
    assert declared is not None
    assert declared.for_property_list("doc") is None
    assert declared.for_property_list("docs2") is None
    assert declared.for_attribute_list("b", "docs") is None


@pytest.mark.parametrize(
    "kwargs, pattern",
    [
        pytest.param({"property_lists": {"a*b": ["id"]}}, "a*b", id="star-inside"),
        pytest.param({"property_lists": {"**": ["id"]}}, "**", id="two-stars"),
        pytest.param({"property_lists": {"docs": "id"}}, "docs", id="bare-string"),
        pytest.param({"property_lists": {"docs": []}}, "docs", id="no-names"),
        pytest.param({"property_lists": {"docs": [""]}}, "docs", id="empty-name"),
        pytest.param(
            {"property_lists": {"docs": ["n" * 65]}}, "docs", id="name-over-64"
        ),
        pytest.param({"property_lists": {"docs": ["gen"]}}, "docs", id="gen"),
        pytest.param({"property_lists": {"docs": [1]}}, "docs", id="non-string-name"),
        pytest.param(
            {"property_lists": {"docs": ["id", "id"]}}, "docs", id="repeated-name"
        ),
        pytest.param(
            {"property_lists": {"docs": [f"f{i}" for i in range(33)]}},
            "docs",
            id="more-than-32",
        ),
        pytest.param(
            {"property_lists": {"docs": ["id"]}, "max_bytes": 4097},
            "4097",
            id="max-bytes-over-4096",
        ),
        pytest.param(
            {"property_lists": {"docs": ["id"]}, "max_bytes": 0},
            "0",
            id="max-bytes-zero",
        ),
        pytest.param(
            {"property_lists": {"docs": ["id"]}, "max_bytes": True},
            "True",
            id="max-bytes-bool",
        ),
        pytest.param({"attribute_lists": {"docs": ["id"]}}, "docs", id="attr-key"),
        pytest.param(
            {"attribute_lists": {("b*x", "docs"): ["id"]}}, "b*x", id="attr-star"
        ),
        pytest.param(
            {"attribute_lists": {("b", "docs"): "id"}}, "docs", id="attr-bare-string"
        ),
    ],
)
def test_refused_declarations(kwargs: dict[str, Any], pattern: str) -> None:
    with pytest.raises(ValueError) as raised:
        _app().with_list_head_fields(**kwargs)
    assert pattern in str(raised.value)


def test_a_second_call_replaces() -> None:
    app = _app().with_list_head_fields(
        property_lists={"docs": ["id"], "notes": ["id"]}, max_bytes=2048
    )
    app.with_list_head_fields(property_lists={"docs": ["title"]})
    declared = app.get_config().list_head_fields
    assert declared is not None
    assert declared.for_property_list("docs") == ("title",)
    assert declared.for_property_list("notes") is None
    assert declared.max_bytes == 1024


def test_a_config_keyword_is_validated_the_same_way() -> None:
    from actingweb.config import Config

    with pytest.raises(ValueError, match="a\\*b"):
        Config(
            database="dynamodb", list_head_fields={"property_lists": {"a*b": ["id"]}}
        )
    config = Config(
        database="dynamodb", list_head_fields={"property_lists": {"d*": ["id"]}}
    )
    assert config.list_head_fields is not None
    assert config.list_head_fields.for_property_list("docs") == ("id",)
    assert Config(database="dynamodb").list_head_fields is None


def test_names_that_cannot_fit_the_bound_are_refused() -> None:
    names = [f"f{i:02d}" + "n" * 60 for i in range(20)]
    with pytest.raises(ValueError, match="docs"):
        _app().with_list_head_fields(property_lists={"docs": names}, max_bytes=1024)
    _app().with_list_head_fields(property_lists={"docs": names}, max_bytes=4096)


def test_the_bound_covers_a_head_with_both_no_and_cut() -> None:
    """Verification N6: the worst case was measured as ``{"f": {}, "cut":
    names}`` only; a head that names some fields under ``no`` and the rest
    under ``cut`` is longer, so a declaration exactly at the bound stored
    no head for such an item."""
    from actingweb.property_list_span import head_bytes

    names = ["alpha", "beta", "gamma"]
    one_list = head_bytes({"f": {}, "cut": names})
    both = head_bytes({"f": {}, "no": names[:1], "cut": names[1:]})
    assert both > one_list
    with pytest.raises(ValueError, match="docs"):
        _app().with_list_head_fields(property_lists={"docs": names}, max_bytes=one_list)
    _app().with_list_head_fields(property_lists={"docs": names}, max_bytes=both)
