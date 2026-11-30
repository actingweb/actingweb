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

    def hook(
        actor: Any, operation: str, value: Any, path: list[str], *, property_name: str
    ) -> Any:
        seen.append((operation, list(path), property_name))
        return value

    hooks = _registry("*", hook)
    assert hooks.execute_property_hooks("email", "post", None, "x", []) == "x"
    assert hooks.execute_property_hooks("notes", "put", None, {}, ["notes", "0"]) == {}
    assert seen == [("post", [], "email"), ("put", ["notes", "0"], "notes")]


def test_a_named_hook_for_one_property_is_given_it_too() -> None:
    seen: list[str | None] = []

    def hook(
        actor: Any,
        operation: str,
        value: Any,
        path: list[str],
        property_name: str | None = None,
    ) -> Any:
        seen.append(property_name)
        return value

    _registry("email", hook).execute_property_hooks("email", "get", None, "x", [])
    assert seen == ["email"]


def test_the_four_argument_hook_is_called_as_before() -> None:
    calls: list[tuple[Any, ...]] = []

    def hook(actor: Any, operation: str, value: Any, path: list[str]) -> Any:
        calls.append((actor, operation, value, path))
        return value

    _registry("*", hook).execute_property_hooks("email", "post", "a", "x", [])
    assert calls == [("a", "post", "x", [])]


def test_kwargs_and_an_early_positional_do_not_opt_in() -> None:
    got: list[Any] = []

    def kwargs_hook(
        actor: Any, operation: str, value: Any, path: list[str], **kwargs: Any
    ) -> Any:
        got.append(dict(kwargs))
        return value

    def positional_hook(
        actor: Any, operation: str, value: Any, property_name: Any
    ) -> Any:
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

    async def hook(
        actor: Any, operation: str, value: Any, path: list[str], *, property_name: str
    ) -> Any:
        seen.append(property_name)
        return value

    hooks = _registry("*", hook)
    result = asyncio.run(
        hooks.execute_property_hooks_async("email", "post", None, "x", [])
    )
    assert result == "x"
    assert seen == ["email"]


def test_a_wrapper_is_judged_by_its_own_signature() -> None:
    """Verification V6: ``inspect.signature`` followed ``__wrapped__``, so a
    four-argument wrapper was passed ``property_name`` and raised; a ``get``
    hook that raises keeps the unfiltered value."""
    import functools

    def hide(
        actor: Any, operation: str, value: Any, path: list[str], *, property_name: str
    ) -> Any:
        return None if property_name == "secret" else value

    @functools.wraps(hide)
    def wrapper(actor: Any, operation: str, value: Any, path: list[str]) -> Any:
        return hide(actor, operation, value, path, property_name="secret")

    hooks = _registry("*", wrapper)
    assert hooks.execute_property_hooks("secret", "get", None, "TOPSECRET", []) is None


def test_the_whole_collection_is_named_star() -> None:
    """Verification (AC-54 coverage): a request for the whole collection
    (``GET`` or ``DELETE /properties``) is dispatched as ``"*"``, and a hook
    that declared ``property_name`` is told so."""
    seen: list[str] = []

    def hook(
        actor: Any, operation: str, value: Any, path: list[str], *, property_name: str
    ) -> Any:
        seen.append(property_name)
        return value

    _registry("*", hook).execute_property_hooks("*", "delete", None, {"a": 1}, [])
    assert seen == ["*"]


def test_a_pass_through_wrapper_is_judged_by_the_function_it_wraps() -> None:
    """Re-verification: the usual ``*args, **kwargs`` decorator around a hook
    that declares ``property_name`` was judged by its own signature and
    refused the name, so the hook raised and a ``get`` failed open."""
    import functools

    def hide(
        actor: Any, operation: str, value: Any, path: list[str], *, property_name: str
    ) -> Any:
        return None if property_name == "secret" else value

    @functools.wraps(hide)
    def logged(*args: Any, **kwargs: Any) -> Any:
        return hide(*args, **kwargs)

    hooks = _registry("*", logged)
    assert hooks.execute_property_hooks("secret", "get", None, "TOPSECRET", []) is None
    assert hooks.execute_property_hooks("open", "get", None, "x", []) == "x"


def test_an_args_only_wrapper_and_a_nested_explicit_wrapper_are_not_given_it() -> None:
    """Re-review of iteration 18: following ``__wrapped__`` through any
    ``*args``/``**kwargs`` wrapper passed the name to a ``(*args)`` wrapper,
    and through a pass-through wrapper into an explicit four-argument one;
    both raised, and a raising ``get`` hook fails open."""
    import functools

    def hide(
        actor: Any,
        operation: str,
        value: Any,
        path: list[str],
        *,
        property_name: str = "",
    ) -> Any:
        return None if property_name == "secret" or value == "TOPSECRET" else value

    @functools.wraps(hide)
    def args_only(*args: Any) -> Any:
        return hide(*args)

    @functools.wraps(hide)
    def explicit(actor: Any, operation: str, value: Any, path: list[str]) -> Any:
        return hide(actor, operation, value, path)

    @functools.wraps(explicit)
    def passthru(*args: Any, **kwargs: Any) -> Any:
        return explicit(*args, **kwargs)

    for wrapper in (args_only, passthru):
        hooks = _registry("*", wrapper)
        assert (
            hooks.execute_property_hooks("secret", "get", None, "TOPSECRET", []) is None
        )


def test_a_wrapper_that_declares_the_name_itself_is_given_it() -> None:
    """Final check: a ``(..., *, property_name, **kwargs)`` wrapper around a
    four-argument hook was unwrapped past its own declaration, so it was not
    given the name and raised on every call."""
    import functools

    def plain(actor: Any, operation: str, value: Any, path: list[str]) -> Any:
        return value

    @functools.wraps(plain)
    def guard(
        actor: Any,
        operation: str,
        value: Any,
        path: list[str],
        *,
        property_name: str,
        **kwargs: Any,
    ) -> Any:
        return (
            None if property_name == "secret" else plain(actor, operation, value, path)
        )

    hooks = _registry("*", guard)
    assert hooks.execute_property_hooks("secret", "get", None, "TOPSECRET", []) is None
    assert hooks.execute_property_hooks("open", "get", None, "x", []) == "x"
