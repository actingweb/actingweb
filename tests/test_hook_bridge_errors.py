"""What the synchronous bridge for ``async def`` hooks lets through
(``HookRegistry._execute_hook_in_sync_context``;
thoughts/plans/2026-11-30-span-format-cross-version-guarantee.md, Phase 2:
AC-34, AC-37).

A ``RuntimeError`` the hook raises reaches the caller as raised, on both
branches (no loop running: ``asyncio.run``; a loop running: a worker
thread). A cancellation inside the hook's own loop reaches the caller as an
ordinary exception naming the hook.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import warnings
from collections.abc import Callable
from typing import Any

import pytest

from actingweb.interface.hooks import HookRegistry


def _on_branch(branch: str, call: Callable[[], Any]) -> Any:
    """Run ``call`` with no loop running, or from inside a running loop."""
    if branch == "no loop":
        return call()

    async def inside() -> Any:
        return call()

    return asyncio.run(inside())


BRANCHES = ["no loop", "loop running"]


@pytest.mark.parametrize("branch", BRANCHES)
def test_a_hooks_runtime_error_is_its_own(branch: str) -> None:
    calls: list[int] = []

    async def hook(value: int) -> int:
        calls.append(value)
        await asyncio.sleep(0)
        raise RuntimeError("the hook's own error")

    registry = HookRegistry()
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        with pytest.raises(RuntimeError) as raised:
            _on_branch(
                branch,
                lambda: registry._execute_hook_in_sync_context(hook, 1),  # pyright: ignore[reportPrivateUsage]
            )
        gc.collect()
    assert str(raised.value) == "the hook's own error"
    assert calls == [1]
    assert not [w for w in seen if "never awaited" in str(w.message)]


def test_a_public_caller_handles_it_once(caplog: pytest.LogCaptureFixture) -> None:
    """Through ``execute_action_hooks`` with a loop running: the hook runs
    once, and the caller logs the hook's own error once (it logs a hook's
    exception and tries the next hook)."""
    calls: list[str] = []

    async def hook(actor: Any, action_name: str, data: Any) -> Any:
        calls.append(action_name)
        raise RuntimeError("the hook's own error")

    registry = HookRegistry()
    registry.register_action_hook("act", hook)

    async def inside() -> Any:
        return registry.execute_action_hooks("act", object(), {})

    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        with caplog.at_level(logging.DEBUG, logger="actingweb.interface.hooks"):
            assert asyncio.run(inside()) is None
        gc.collect()
    assert calls == ["act"]
    errors = [
        r
        for r in caplog.records
        if r.name == "actingweb.interface.hooks" and r.levelno >= logging.ERROR
    ]
    assert len(errors) == 1
    assert "the hook's own error" in errors[0].getMessage()
    assert "asyncio.run() cannot be called" not in errors[0].getMessage()
    assert not [w for w in seen if "never awaited" in str(w.message)]


@pytest.mark.parametrize("branch", BRANCHES)
def test_a_cancelled_hook_raises_an_ordinary_exception(branch: str) -> None:
    async def cancelled_hook() -> None:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        await asyncio.sleep(0)

    registry = HookRegistry()
    with pytest.raises(Exception) as raised:  # noqa: PT011 - an ordinary one
        _on_branch(
            branch,
            lambda: registry._execute_hook_in_sync_context(cancelled_hook),  # pyright: ignore[reportPrivateUsage]
        )
    assert isinstance(raised.value, Exception)
    assert "cancelled_hook" in str(raised.value)
    assert isinstance(raised.value.__cause__, asyncio.CancelledError)
