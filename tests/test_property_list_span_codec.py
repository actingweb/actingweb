"""The pure envelope codec for spanned property-list items
(``actingweb.property_list_span``). No fake, no backend: table-driven.

Phase 2 of thoughts/plans/2026-10-30-spanned-list-items.md.
"""

import json
from typing import Any

import pytest

from actingweb import UNRESOLVED
from actingweb.property_list_span import (
    GEN_RE,
    HEAD_FIELDS_MAX_NAMES,
    KEY_ROW_RE,
    SPAN_ROW_RE,
    EnvelopeError,
    SpanInfo,
    aux_partition,
    encode_item,
    encoded_size,
    gen_age_seconds,
    looks_like_envelope,
    new_gen,
    parse,
    part_names,
    span_prefix,
    split_parts,
    wrap,
)

GEN = "1793393684000-0123456789abcdef"


class TestSplitParts:
    def test_exactly_part_bytes_is_one_part(self) -> None:
        assert split_parts("x" * 10, 10) == ["x" * 10]

    def test_one_more_is_two_parts(self) -> None:
        assert split_parts("x" * 11, 10) == ["x" * 10, "x"]

    def test_multibyte_split_on_character_boundaries(self) -> None:
        value = "é" * 7 + "a"  # é is 2 bytes in UTF-8
        parts = split_parts(value, 5)
        assert "".join(parts) == value
        assert all(len(p.encode("utf-8")) <= 5 for p in parts)
        assert all(parts)

    def test_parts_are_never_empty_and_join_back(self) -> None:
        for size in (1, 4, 5, 9, 100):
            value = "ab" * size
            parts = split_parts(value, 7)
            assert "".join(parts) == value
            assert all(parts)

    def test_too_small_part_size_raises(self) -> None:
        with pytest.raises(ValueError):
            split_parts("abc", 3)

    def test_empty_value_raises(self) -> None:
        with pytest.raises(ValueError):
            split_parts("", 10)


class TestEncodeItem:
    def test_json_item(self) -> None:
        assert encode_item({"a": 1}) == json.dumps({"a": 1})

    def test_lone_surrogate_is_sanitised_before_measuring(self) -> None:
        class Odd:
            def __str__(self) -> str:
                return "bad\udc80tail"

        from actingweb.db.utils import sanitize_json_data

        encoded = encode_item(Odd())
        assert "\udc80" not in encoded
        # Exactly what the backend stores for that string.
        assert encoded == sanitize_json_data("bad\udc80tail")
        assert encoded_size(encoded) == len(encoded.encode("utf-8"))

    def test_reserved_dict_key_refused(self) -> None:
        with pytest.raises(ValueError, match="__aw_env"):
            encode_item({"__aw_env": 1})
        with pytest.raises(ValueError, match="__aw_env"):
            encode_item({"other": 1, "__aw_env": 2})

    def test_str_fallback_that_looks_like_an_envelope_refused(self) -> None:
        class Sneaky:
            def __str__(self) -> str:
                return '{"__aw_env": 1, "v": "x"}'

        with pytest.raises(ValueError, match="envelope"):
            encode_item(Sneaky())

    def test_nested_marker_is_an_ordinary_item(self) -> None:
        assert encode_item({"x": {"__aw_env": 1}})


class TestParse:
    def test_plain_items_are_not_envelopes(self) -> None:
        for raw in ('"text"', "1", "[1, 2]", '{"a": 1}', '{"a": 1, "__aw_env": 1}'):
            assert parse(raw) is None
        assert not looks_like_envelope('{"a": 1}')

    @pytest.mark.parametrize(
        "obj",
        [
            {"__aw_env": 1, "span": {"gen": GEN, "parts": 0, "bytes": 5}},
            {"__aw_env": 1, "span": {"gen": GEN, "parts": "3", "bytes": 5}},
            {"__aw_env": 1, "span": {"gen": GEN, "parts": True, "bytes": 5}},
            {"__aw_env": 1, "span": {"gen": "../x", "parts": 1, "bytes": 5}},
            {"__aw_env": 1, "span": {"gen": GEN, "parts": 1}},
            {"__aw_env": 1, "span": {"gen": GEN, "parts": 1, "bytes": -1}},
            {"__aw_env": 1, "span": "nope"},
            {"__aw_env": 1},
            {"__aw_env": 1, "key": 5, "v": 1},
            {
                "__aw_env": 1,
                "span": {"gen": GEN, "parts": 1, "bytes": 5, "sha256": "x"},
            },
        ],
    )
    def test_malformed_envelopes_raise(self, obj: dict[str, Any]) -> None:
        with pytest.raises(EnvelopeError):
            parse(json.dumps(obj))

    @pytest.mark.parametrize(
        "obj",
        [
            {"__aw_env": True, "v": 1},
            {"__aw_env": "x", "title": "a pre-4.0 user item"},
            {"__aw_env": 1.0, "v": 1},
        ],
    )
    def test_non_int_marker_is_a_plain_item(self, obj: dict[str, Any]) -> None:
        assert parse(json.dumps(obj)) is None

    def test_marker_not_first_is_a_plain_item_not_an_envelope(self) -> None:
        raw = json.dumps({"v": 1, "__aw_env": 1})
        assert parse(raw) is None

    def test_invalid_json_after_the_marker_is_malformed(self) -> None:
        # A damaged library envelope is reported, never served as an item.
        with pytest.raises(EnvelopeError, match="not valid JSON"):
            parse('{"__aw_env": 1, ')

    def test_another_marker_value_is_a_plain_item(self) -> None:
        # Fourth verification, X3: no other envelope format exists, so a
        # pre-4.0 user item {"__aw_env": 2, ...} reads as itself.
        assert parse(json.dumps({"__aw_env": 2, "span": {}})) is None

    def test_round_trip_with_span_preserves_extra(self) -> None:
        span = SpanInfo(gen=GEN, parts=3, bytes=1000, sha256="ab" * 32)
        raw = wrap(span=span, key="k" * 64, tok="t1", extra={"later": [1, 2]})
        assert raw.startswith('{"__aw_env": 1')
        env = parse(raw)
        assert env is not None
        assert env.span == span
        assert env.key == "k" * 64
        assert env.tok == "t1"
        assert env.extra == {"later": [1, 2]}
        assert not env.has_value

    def test_round_trip_with_value(self) -> None:
        raw = wrap(value={"a": [1, None]}, tok="t")
        env = parse(raw)
        assert env is not None
        assert env.span is None
        assert env.value == {"a": [1, None]}
        assert env.has_value

    def test_wrap_needs_exactly_one_of_value_and_span(self) -> None:
        with pytest.raises(ValueError):
            wrap()
        with pytest.raises(ValueError):
            wrap(value=1, span=SpanInfo(gen=GEN, parts=1, bytes=1))


class TestShapes:
    @pytest.mark.parametrize(
        "suffix, matches",
        [
            (f"{GEN}-p0003", True),
            (f"{GEN}-0003", False),
            ("1000", False),
            (f"{GEN}-p003", False),
            (f"{GEN}-p0003-x", False),
            ("1793393684000-0123456789ABCDEF-p0000", False),
        ],
    )
    def test_span_row_shape(self, suffix: str, matches: bool) -> None:
        assert bool(SPAN_ROW_RE.match(suffix)) is matches

    def test_key_row_shape(self) -> None:
        assert KEY_ROW_RE.match("a" * 64)
        assert not KEY_ROW_RE.match("a" * 63)
        assert not KEY_ROW_RE.match("A" * 64)

    def test_names(self) -> None:
        assert span_prefix("notes") == "list:notes-$span-"
        assert part_names("notes", GEN, 2) == [
            f"list:notes-$span-{GEN}-p0000",
            f"list:notes-$span-{GEN}-p0001",
        ]

    def test_new_gen_shape_and_age(self) -> None:
        gen = new_gen()
        assert GEN_RE.match(gen)
        assert 0 <= gen_age_seconds(gen) < 60
        assert gen_age_seconds(f"{0:013d}-{'0' * 16}") > 10**9


class TestAuxPartition:
    def test_hex_actor_id(self) -> None:
        assert aux_partition("0123abcd") == "0123abcd$aux"

    def test_dollar_actor_id_refused(self) -> None:
        with pytest.raises(ValueError):
            aux_partition("a$b")


class TestNeed:
    """AC-25: ``need`` names features a later 4.x stored the item with. This
    version implements none, so such an item is a newer format: not
    malformed (a sweep would remove it), not a plain item."""

    def test_need_is_checked_before_the_shape(self) -> None:
        from actingweb.property_list_span import NewerFormatError

        # A span shape 4.0 rejects (parts 0) under a need it does not know:
        # newer format, not malformed.
        raw = json.dumps(
            {"__aw_env": 1, "need": ["span2"], "span": {"gen": "x", "parts": 0}}
        )
        with pytest.raises(NewerFormatError) as raised:
            parse(raw)
        assert not isinstance(raised.value, EnvelopeError)
        assert raised.value.needs == ("span2",)

    def test_a_known_shape_with_a_need_is_still_newer(self) -> None:
        from actingweb.property_list_span import NewerFormatError

        raw = json.dumps({"__aw_env": 1, "need": ["zstd"], "v": 1})
        with pytest.raises(NewerFormatError):
            parse(raw)

    @pytest.mark.parametrize(
        "need",
        [[], "zstd", ["Upper"], ["x" * 33], [1], ["a"] * 9, ["a b"]],
    )
    def test_a_malformed_need_is_malformed(self, need: Any) -> None:
        raw = json.dumps({"__aw_env": 1, "need": need, "v": 1})
        with pytest.raises(EnvelopeError):
            parse(raw)

    def test_need_round_trips_through_wrap(self) -> None:
        from actingweb.property_list_span import NewerFormatError

        raw = wrap(value=1, need=("future_x",))
        assert json.loads(raw)["need"] == ["future_x"]
        with pytest.raises(NewerFormatError):
            parse(raw)

    def test_need_is_not_carried_in_extra(self) -> None:
        env = parse(json.dumps({"__aw_env": 1, "v": 1, "other": 2}))
        assert env is not None and env.extra == {"other": 2}
        assert "need" not in json.loads(wrap(value=1, extra={"need": ["x"]}))

    def test_a_marker_other_than_1_with_need_reads_as_a_user_item(self) -> None:
        assert parse(json.dumps({"__aw_env": 2, "need": ["x"]})) is None


# One spanned item's rows exactly as 4.0.0rc4 stores them (its
# ``property_list_span.py``, ``list_core.py`` and ``property_list.py`` are
# byte-identical to this tree's before the list-hooks plan; generated once
# with threshold 2,000, then pasted with its generation fixed).
_RC4_GEN = "1795966804451-bc7a59188366e0af"
_RC4_ITEM = {"id": "d1", "body": "b" * 5000}
_RC4_TEXT = json.dumps(_RC4_ITEM)


def _rc4_rows() -> dict[tuple[str, str], str]:
    actor, aux = "rc4-actor", "rc4-actor$aux"
    rows = {
        (actor, "list:docs-meta"): (
            '{"format": 2, "created_at": "2026-11-29T16:40:04.450989", '
            '"updated_at": "2026-11-29T16:40:04.451074", "item_type": "json", '
            '"chunk_size": 1, "version": "1.0", "count_hint": 1, '
            '"description": "", "explanation": "", "format_ever_changed": false}'
        ),
        (actor, "list:docs-#a0"): (
            '{"__aw_env": 1, "span": {"gen": "' + _RC4_GEN + '", "parts": 3, '
            '"bytes": 5024, "sha256": '
            '"6fc95dc90f46c4b6f9dad040e0de1c1f7ef977a55e409a9b0213c0bdf1e1f537"}}'
        ),
    }
    for i in range(3):
        rows[(aux, f"list:docs-$span-{_RC4_GEN}-p{i:04d}")] = _RC4_TEXT[
            i * 2000 : (i + 1) * 2000
        ]
    return rows


def test_an_rc4_span_reads_updates_and_deletes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pin (4.0.0, list-hooks plan, AC-23): a span with no ``head`` is
    read, updated and deleted as before."""
    from actingweb.config import Config
    from actingweb.property_list import ListProperty
    from tests.test_property_list_integrity import FakePropertyDb

    store: dict[Any, Any] = dict(_rc4_rows())
    monkeypatch.setattr(
        "actingweb.property_list.get_property", lambda config: FakePropertyDb(store)
    )
    config = Config(
        database="dynamodb", list_item_span_threshold=2_000, list_item_max_bytes=20_000
    )
    lst = ListProperty("rc4-actor", "docs", config)
    assert lst.to_list() == [_RC4_ITEM]
    # Phase 3: an rc4 head has no ``head``, so a declared list reads it as
    # one without head fields.
    declared = Config(
        database="dynamodb",
        list_item_span_threshold=2_000,
        list_item_max_bytes=20_000,
        list_head_fields={"property_lists": {"docs": ["id"]}},
    )
    ((handle, slot),) = ListProperty("rc4-actor", "docs", declared).items_with_handles(
        resolve=False
    )
    assert handle.spanned and handle.head_fields is None
    assert handle.head_fields_cut == frozenset()
    assert slot is UNRESOLVED
    assert ListProperty("rc4-actor", "docs", declared).item_at(handle)[1] == _RC4_ITEM
    lst[0] = {"id": "d1", "body": "c" * 5000}
    assert lst.to_list() == [{"id": "d1", "body": "c" * 5000}]
    assert not any(_RC4_GEN in name for (_, name) in store)
    del lst[0]
    assert lst.to_list() == []
    assert not any("$span-" in name for (_, name) in store)


_RC4_HEAD = (
    '{"__aw_env": 1, "span": {"gen": "' + _RC4_GEN + '", "parts": 3, '
    '"bytes": 5024, "sha256": '
    '"6fc95dc90f46c4b6f9dad040e0de1c1f7ef977a55e409a9b0213c0bdf1e1f537"}}'
)
_RC4_SPAN = SpanInfo(
    gen=_RC4_GEN,
    parts=3,
    bytes=5024,
    sha256="6fc95dc90f46c4b6f9dad040e0de1c1f7ef977a55e409a9b0213c0bdf1e1f537",
)


def test_wrap_without_a_head_is_the_rc4_literal() -> None:
    """A pin (list-hooks plan, AC-18): a span with no head fields encodes
    byte for byte as 4.0.0rc4 stores it."""
    assert wrap(span=_RC4_SPAN) == _RC4_HEAD
    env = parse(_RC4_HEAD)
    assert env is not None and env.span is not None
    assert env.span == _RC4_SPAN
    assert env.span.head is None


# Spanned items with head fields exactly as 4.0.0rc5 stores them (plan
# thoughts/plans/2026-11-30-span-format-cross-version-guarantee.md, Part A).
# Captured from the tag, not written by hand: in a tree made with
# ``git archive v4.0.0rc5 actingweb tests | tar -x``, this script printed
# every row, and the rows below are pasted from its output (the body rows
# as runs of their repeated character, sliced where the tag cut them):
#
#   import datetime as dt, itertools, json, os, sys
#   sys.path.insert(0, os.getcwd())
#   import actingweb
#   assert actingweb.__file__.startswith(os.getcwd()), actingweb.__file__
#   import actingweb.list_core as list_core, actingweb.property_list as property_list
#   from actingweb.config import Config
#   from tests.test_property_list_integrity import FakePropertyDb
#   gens = iter(["1796025600000-5c0ffee5c0ffee50", "1796025600001-a11c0de0a11c0de0",
#                "1796025600002-70c070c070c070c0", "1796025600003-6e6e6e6e6e6e6e6e"])
#   list_core.new_gen = lambda: next(gens)       # the generations and the append token
#   class Clock(dt.datetime):                    # the meta row's timestamps
#       @classmethod
#       def now(cls, tz=None): return cls(2026, 11, 30, 12, 0, 0, 123456)
#   list_core.datetime = property_list.datetime = Clock
#   store = {}
#   property_list.get_property = lambda config: FakePropertyDb(store)
#   names = ["id", "title", "n", "ratio", "ok", "none", "folder", "preview"]
#   config = Config(database="dynamodb", list_item_span_threshold=2_000,
#                   list_item_max_bytes=20_000,
#                   list_head_fields={"property_lists": {"docs": names, "keyed": names},
#                                     "max_bytes": 256})
#   item = {"id": "d1", "title": "Привет мир", "n": 3, "ratio": 1.5, "ok": True,
#           "none": None, "preview": "p" * 300, "body": "b" * 5000}
#   cut = {"id": "i" * 300, "title": "t" * 300, "preview": "p" * 300, "body": "c" * 5000}
#   docs = property_list.ListProperty("rc5-actor", "docs", config)
#   docs.append(item)
#   docs.append(cut)
#   property_list.ListProperty("rc5-actor", "keyed", config).append_once(item, key="k1")
#   h0, h1 = (json.loads(store[("rc5-actor", f"list:docs-#a{i}")])["span"]["head"]
#             for i in (0, 1))
#   # a head that cannot fit its bookkeeping is stored with no ``head`` at all
#   assert set(h0) == {"f", "no", "cut"} and h0["f"] and h1["f"] == {} and h1["cut"]
#   json.dump([[a, n, v] for (a, n), v in sorted(store.items())], sys.stdout,
#             ensure_ascii=False)
_RC5_NAMES = ["id", "title", "n", "ratio", "ok", "none", "folder", "preview"]
_RC5_GEN = "1796025600000-5c0ffee5c0ffee50"
_RC5_CUT_GEN = "1796025600001-a11c0de0a11c0de0"
_RC5_ITEM = {
    "id": "d1",
    "title": "Привет мир",
    "n": 3,
    "ratio": 1.5,
    "ok": True,
    "none": None,
    "preview": "p" * 300,
    "body": "b" * 5000,
}
_RC5_CUT_ITEM = {
    "id": "i" * 300,
    "title": "t" * 300,
    "preview": "p" * 300,
    "body": "c" * 5000,
}
_RC5_FIELDS = (
    ("id", "d1"),
    ("title", "Привет мир"),
    ("n", 3),
    ("ratio", 1.5),
    ("ok", True),
    ("none", None),
)
_RC5_SHA = "e9e70b1049d0c95f06a1484a00c0ae814a261e6860e6de0710d73fdaa133dcdc"
_RC5_HEAD = (
    '{"__aw_env": 1, "span": {"gen": "1796025600000-5c0ffee5c0ffee50", '
    '"parts": 3, "bytes": 5455, "sha256": '
    '"e9e70b1049d0c95f06a1484a00c0ae814a261e6860e6de0710d73fdaa133dcdc", '
    '"head": {"f": {"id": "d1", "title": "Привет мир", "n": 3, "ratio": 1.5, '
    '"ok": true, "none": null}, "no": ["folder"], "cut": ["preview"]}}}'
)
_RC5_CUT_HEAD = (
    '{"__aw_env": 1, "span": {"gen": "1796025600001-a11c0de0a11c0de0", '
    '"parts": 3, "bytes": 5950, "sha256": '
    '"922f95e24057c7e10ecd6bbf2c5bc038941c43e9d3d61e952f59c86bea003e52", '
    '"head": {"f": {}, "no": ["n", "ratio", "ok", "none", "folder"], '
    '"cut": ["id", "title", "preview"]}}}'
)
_RC5_KEY = "ca2a1f0c1828839aedcf34441d37be2b43cc9edbd614508ac775647a12749dc4"
_RC5_TOK = "1796025600002-70c070c070c070c0"
_RC5_KEYED_HEAD = (
    '{"__aw_env": 1, "key": '
    '"ca2a1f0c1828839aedcf34441d37be2b43cc9edbd614508ac775647a12749dc4", '
    '"tok": "1796025600002-70c070c070c070c0", "span": {"gen": '
    '"1796025600003-6e6e6e6e6e6e6e6e", "parts": 3, "bytes": 5455, "sha256": '
    '"e9e70b1049d0c95f06a1484a00c0ae814a261e6860e6de0710d73fdaa133dcdc", '
    '"head": {"f": {"id": "d1", "title": "Привет мир", "n": 3, "ratio": 1.5, '
    '"ok": true, "none": null}, "no": ["folder"], "cut": ["preview"]}}}'
)
_RC5_META = (
    '{"format": 2, "created_at": "2026-11-30T12:00:00.123456", '
    '"updated_at": "2026-11-30T12:00:00.123456", "item_type": "json", '
    '"chunk_size": 1, "version": "1.0", "count_hint": 2, "description": "", '
    '"explanation": "", "format_ever_changed": false}'
)
# The two bodies as rc5 stored them: the item's JSON, ASCII-escaped.
_RC5_BODY = (
    '{"id": "d1", "title": '
    '"\\u041f\\u0440\\u0438\\u0432\\u0435\\u0442 \\u043c\\u0438\\u0440", '
    '"n": 3, "ratio": 1.5, "ok": true, "none": null, "preview": "'
    + "p" * 300
    + '", "body": "'
    + "b" * 5000
    + '"}'
)
_RC5_CUT_BODY = (
    '{"id": "'
    + "i" * 300
    + '", "title": "'
    + "t" * 300
    + '", "preview": "'
    + "p" * 300
    + '", "body": "'
    + "c" * 5000
    + '"}'
)


def _rc5_config() -> Any:
    from actingweb.config import Config

    return Config(
        database="dynamodb",
        list_item_span_threshold=2_000,
        list_item_max_bytes=20_000,
        list_head_fields={"property_lists": {"docs": _RC5_NAMES}, "max_bytes": 256},
    )


def _rc5_rows() -> dict[tuple[str, str], str]:
    actor, aux = "rc5-actor", "rc5-actor$aux"
    rows = {
        (actor, "list:docs-meta"): _RC5_META,
        (actor, "list:docs-#a0"): _RC5_HEAD,
        (actor, "list:docs-#a1"): _RC5_CUT_HEAD,
    }
    for gen, body, cuts in (
        (_RC5_GEN, _RC5_BODY, (0, 2000, 4000, 5455)),
        (_RC5_CUT_GEN, _RC5_CUT_BODY, (0, 2000, 4000, 5950)),
    ):
        assert len(body) == cuts[-1]
        for i in range(3):
            rows[(aux, f"list:docs-$span-{gen}-p{i:04d}")] = body[cuts[i] : cuts[i + 1]]
    return rows


def test_an_rc5_head_with_fields_parses_as_written() -> None:
    """A pin (AC-1): the head rows 4.0.0rc5 writes, plain and keyed, give
    the fields, the absent names and the cut names it stored."""
    for raw in (_RC5_HEAD, _RC5_KEYED_HEAD):
        env = parse(raw)
        assert env is not None and env.span is not None
        assert env.span.head == _RC5_FIELDS
        assert env.span.head_absent == ("folder",)
        assert env.span.head_cut == ("preview",)
        assert env.span.parts == 3 and env.span.bytes == 5455
        assert env.span.sha256 == _RC5_SHA
    keyed = parse(_RC5_KEYED_HEAD)
    assert keyed is not None
    assert keyed.key == _RC5_KEY and keyed.tok == _RC5_TOK


def test_an_rc5_cut_head_parses_as_written() -> None:
    """A pin (AC-5): a head whose fields were all cut is an empty field
    set, not "no head"."""
    env = parse(_RC5_CUT_HEAD)
    assert env is not None and env.span is not None
    assert env.span.head == ()
    assert env.span.head_absent == ("n", "ratio", "ok", "none", "folder")
    assert env.span.head_cut == ("id", "title", "preview")


def test_wrap_with_head_fields_is_the_rc5_literal() -> None:
    """A pin (AC-2): the same spans encode byte for byte as rc5 stores
    them."""
    span = SpanInfo(
        gen=_RC5_GEN,
        parts=3,
        bytes=5455,
        sha256=_RC5_SHA,
        head=_RC5_FIELDS,
        head_absent=("folder",),
        head_cut=("preview",),
    )
    assert wrap(span=span) == _RC5_HEAD
    keyed = SpanInfo(
        gen="1796025600003-6e6e6e6e6e6e6e6e",
        parts=3,
        bytes=5455,
        sha256=_RC5_SHA,
        head=_RC5_FIELDS,
        head_absent=("folder",),
        head_cut=("preview",),
    )
    assert wrap(span=keyed, key=_RC5_KEY, tok=_RC5_TOK) == _RC5_KEYED_HEAD
    cut = parse(_RC5_CUT_HEAD)
    assert cut is not None and cut.span is not None
    assert wrap(span=cut.span) == _RC5_CUT_HEAD


def test_an_rc5_span_with_head_fields_reads_updates_and_deletes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pin (AC-3, AC-4, AC-5): a list holding rows as rc5 wrote them is
    read body-free and whole, then updated and deleted."""
    from actingweb.property_list import ListProperty
    from tests.test_property_list_integrity import FakePropertyDb

    store: dict[Any, Any] = dict(_rc5_rows())
    monkeypatch.setattr(
        "actingweb.property_list.get_property", lambda config: FakePropertyDb(store)
    )
    config = _rc5_config()
    (h0, s0), (h1, s1) = ListProperty("rc5-actor", "docs", config).items_with_handles(
        resolve=False
    )
    assert s0 is UNRESOLVED and s1 is UNRESOLVED
    assert h0.spanned and h0.head_fields == dict(_RC5_FIELDS)
    assert h0.head_fields_cut == frozenset({"preview"})
    # AC-5: every declared field it has was cut: an empty set, not None.
    assert h1.spanned and h1.head_fields is not None and dict(h1.head_fields) == {}
    assert h1.head_fields_cut == frozenset({"id", "title", "preview"})
    lst = ListProperty("rc5-actor", "docs", config)
    assert lst.to_list() == [_RC5_ITEM, _RC5_CUT_ITEM]
    assert lst.item_at(h0)[1] == _RC5_ITEM
    # AC-4: an update writes a new generation and drops the rc5 one.
    lst[0] = {"id": "d2", "body": "u" * 5000}
    assert lst.to_list() == [{"id": "d2", "body": "u" * 5000}, _RC5_CUT_ITEM]
    assert not any(_RC5_GEN in name for (_, name) in store)
    del lst[1]
    del lst[0]
    assert lst.to_list() == []
    assert not any("$span-" in name for (_, name) in store)


class TestSpanHead:
    """``span.head`` (list-hooks plan, Phase 3): the declared fields of a
    spanned item, stored in the head row."""

    def _span(self, **head: Any) -> SpanInfo:
        return SpanInfo(gen=GEN, parts=2, bytes=10, sha256="ab" * 32, **head)

    def test_round_trip(self) -> None:
        span = self._span(
            head=(("id", "d1"), ("n", 3), ("ok", True), ("none", None)),
            head_absent=("folder",),
            head_cut=("preview",),
        )
        raw = wrap(span=span, key="k" * 64)
        stored = json.loads(raw)["span"]["head"]
        assert stored == {
            "f": {"id": "d1", "n": 3, "ok": True, "none": None},
            "no": ["folder"],
            "cut": ["preview"],
        }
        env = parse(raw)
        assert env is not None and env.span == span
        assert env.key == "k" * 64

    def test_an_empty_head_round_trips(self) -> None:
        span = self._span(head=(), head_absent=("folder",))
        env = parse(wrap(span=span))
        assert env is not None and env.span is not None
        assert env.span.head == ()
        assert env.span.head_absent == ("folder",)

    def test_a_head_with_fields_is_stored_unescaped(self) -> None:
        span = self._span(head=(("title", "Привет мир"),))
        raw = wrap(span=span)
        assert "Привет мир" in raw
        assert "\\u" not in raw
        env = parse(raw)
        assert env is not None and env.span == span
        # A span without head fields is still written ASCII-only.
        assert wrap(span=self._span()).isascii()

    @pytest.mark.parametrize(
        "head",
        [
            pytest.param("x", id="not-an-object"),
            pytest.param({"f": "x"}, id="fields-not-an-object"),
            pytest.param({"f": {"a": [1]}}, id="non-scalar-field"),
            pytest.param({"f": {"a": {"b": 1}}}, id="nested-field"),
            pytest.param({"no": ["a"]}, id="no-fields-key"),
            pytest.param({"f": {}, "no": "a"}, id="no-not-a-list"),
            pytest.param({"f": {}, "cut": [1]}, id="cut-not-names"),
            pytest.param({"f": {f"k{i}": i for i in range(33)}}, id="over-32-names"),
            pytest.param(
                {"f": {"a": 1}, "no": [f"k{i}" for i in range(32)]},
                id="over-32-names-in-all",
            ),
            pytest.param({"f": {"a": "x" * 5000}}, id="over-4096-bytes"),
            pytest.param({"f": {"gen": GEN}}, id="a-field-named-gen"),
            pytest.param({"f": {"": 1}}, id="an-empty-name"),
            pytest.param({"f": {"a": 1}, "no": ["a"]}, id="f-and-no-overlap"),
            pytest.param({"f": {}, "no": ["a"], "cut": ["a"]}, id="no-and-cut-overlap"),
            pytest.param({"f": {"a": 1}, "cut": ["a"]}, id="f-and-cut-overlap"),
            pytest.param({"f": {}, "no": ["a", "a"]}, id="repeated-in-no"),
            pytest.param({"f": {}, "no": ["a"] * 100_000}, id="huge-no-list"),
        ],
    )
    def test_a_malformed_head_parses_as_no_head(self, head: Any) -> None:
        raw = json.dumps(
            {
                "__aw_env": 1,
                "span": {"gen": GEN, "parts": 2, "bytes": 10, "head": head},
            },
            ensure_ascii=False,
        )
        env = parse(raw)  # never an EnvelopeError: the span itself is sound
        assert env is not None and env.span is not None
        assert env.span.head is None
        assert env.span.head_absent == ()
        assert env.span.head_cut == ()
        assert env.span.gen == GEN and env.span.parts == 2


def test_parse_checks_list_lengths_before_their_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A forged head's ``no``/``cut`` lists are bounded before they are
    iterated (list-hooks plan review, finding 11)."""
    import actingweb.property_list_span as span_module

    seen: list[Any] = []
    real = span_module._valid_field_name  # pyright: ignore[reportPrivateUsage]

    def counting(name: Any) -> bool:
        seen.append(name)
        return real(name)

    monkeypatch.setattr(span_module, "_valid_field_name", counting)
    raw = json.dumps(
        {
            "__aw_env": 1,
            "span": {
                "gen": GEN,
                "parts": 1,
                "bytes": 1,
                "head": {"f": {}, "no": ["a"] * 10_000},
            },
        }
    )
    env = parse(raw)
    assert env is not None and env.span is not None and env.span.head is None
    assert len(seen) <= HEAD_FIELDS_MAX_NAMES
