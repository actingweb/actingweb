"""4.0.0, list-hooks plan iteration 2 (a consumer's report): a property hook
that declares a ``property_name`` keyword is given the name the request
addresses, on every route; a hook with the four-argument signature is
called as before. Routes such as a bulk ``POST /properties`` of plain
values pass ``path=[]``, so a ``"*"`` hook could not tell which property it
was guarding."""

import asyncio
from typing import Any

from actingweb.interface.hooks import HookRegistry


def _registry(name: str, hook: Any) -> HookRegistry:
    hooks = HookRegistry()
    hooks.register_property_hook(name, hook)
    return hooks


def test_a_keyword_only_property_name_is_given_the_name() -> None:
    seen: list[tuple[str, list[str], str]] = []

    def hook(actor, operation, value, path, *, property_name):
        seen.append((operation, list(path), property_name))
        return value

    hooks = _registry("*", hook)
    assert hooks.execute_property_hooks("email", "post", None, "x", []) == "x"
    assert hooks.execute_property_hooks("notes", "put", None, {}, ["notes", "0"]) == {}
    assert seen == [("post", [], "email"), ("put", ["notes", "0"], "notes")]


def test_a_named_hook_for_one_property_is_given_it_too() -> None:
    seen: list[str | None] = []

    def hook(actor, operation, value, path, property_name=None):
        seen.append(property_name)
        return value

    _registry("email", hook).execute_property_hooks("email", "get", None, "x", [])
    assert seen == ["email"]


def test_the_four_argument_hook_is_called_as_before() -> None:
    calls: list[tuple[Any, ...]] = []

    def hook(actor, operation, value, path):
        calls.append((actor, operation, value, path))
        return value

    _registry("*", hook).execute_property_hooks("email", "post", "a", "x", [])
    assert calls == [("a", "post", "x", [])]


def test_kwargs_and_an_early_positional_do_not_opt_in() -> None:
    got: list[Any] = []

    def kwargs_hook(actor, operation, value, path, **kwargs):
        got.append(dict(kwargs))
        return value

    def positional_hook(actor, operation, value, property_name):
        # Its fourth parameter has always been given the path.
        got.append(property_name)
        return value

    hooks = HookRegistry()
    hooks.register_property_hook("*", kwargs_hook)
    hooks.register_property_hook("*", positional_hook)
    hooks.execute_property_hooks("email", "post", None, "x", ["p"])
    assert got == [{}, ["p"]]


def test_the_async_dispatch_gives_the_name() -> None:
    seen: list[str] = []

    async def hook(actor, operation, value, path, *, property_name):
        seen.append(property_name)
        return value

    hooks = _registry("*", hook)
    result = asyncio.run(
        hooks.execute_property_hooks_async("email", "post", None, "x", [])
    )
    assert result == "x"
    assert seen == ["email"]
