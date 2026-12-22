"""What a caller and a deployment tell a backend's paced writes.

A DynamoDB bulk delete waits for a throttled table (``db/dynamodb/property.py``,
``_paced_batch_delete``) and can therefore run for as long as the store needs.
A deployment says how long a write may stand still
(``ActingWebApp.with_throttle_pacing``), and two callers have something to
say about the wait, through context variables a backend may read and a
custom backend may ignore:

- a caller holding a lease (an actor's deletion) wants to hear that the
  delete is still at work, so it can renew the lease by the clock:
  ``progress_hook``;
- a best-effort cleanup that something else repairs does not want to wait
  at all: ``impatient``.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from .db.exceptions import DbError

#: Seconds of pauses a paced write may spend getting nothing through before
#: it raises, unless ``with_throttle_pacing`` says otherwise.
THROTTLE_BUDGET_DEFAULT = 20.0

_budget_seconds: float = THROTTLE_BUDGET_DEFAULT

_progress: ContextVar[Callable[[], None] | None] = ContextVar(
    "actingweb_paced_progress", default=None
)
_patient: ContextVar[bool] = ContextVar("actingweb_paced_patient", default=True)


def set_throttle_budget(seconds: float) -> None:
    """Set the standstill budget of paced writes for this process.

    Raises:
        ValueError: ``seconds`` is not a finite number of at least 0.
    """
    if (
        isinstance(seconds, bool)
        or not isinstance(seconds, (int, float))
        or not math.isfinite(seconds)
        or seconds < 0
    ):
        raise ValueError(
            f"budget_seconds must be a finite number of at least 0, got {seconds!r}"
        )
    global _budget_seconds
    _budget_seconds = float(seconds)


def throttle_budget() -> float:
    """For a backend: the standstill budget in seconds (0: do not wait)."""
    return _budget_seconds


class _HookStopped(DbError):
    """The caller's progress hook raised: carries the stop through a
    backend's ``DbError`` folds; ``progress_hook`` re-raises the caller's
    own exception when its block ends."""


@contextmanager
def progress_hook(hook: Callable[[], None]) -> Iterator[None]:
    """Call ``hook`` after every request and every pause of a paced bulk
    delete made inside the block, and for every row a range read in it
    returns. What it raises stops the call: a ``DbError``
    (``DeletionInProgress``: the lease is another's) as itself; any other
    exception is carried through the backend as a private ``DbError`` and
    leaves the block as the exception the hook raised, also when code in
    the block folded the ``DbError`` (4.2). A stop is sticky: once the hook
    has raised, every later report in the block raises again without
    calling it. An exception the block raises that does not come from the
    stop (another fault, ``KeyboardInterrupt``) leaves the block as itself."""
    kept: list[BaseException] = []

    def guarded() -> None:
        if kept:
            raise _HookStopped("progress hook stopped the call") from kept[0]
        try:
            hook()
        except DbError:
            raise
        except Exception as e:
            kept.append(e)
            raise _HookStopped("progress hook stopped the call") from e

    token = _progress.set(guarded)
    try:
        yield
    except Exception as e:
        if kept and _carries_stop(e):
            raise kept[0] from None
        raise
    finally:
        _progress.reset(token)
    if kept:
        raise kept[0]


def _carries_stop(exc: BaseException) -> bool:
    """Whether ``exc`` is the stop or was raised from it (a backend that
    wraps the ``DbError`` it caught)."""
    current: BaseException | None = exc
    for _ in range(8):
        if current is None:
            return False
        if isinstance(current, _HookStopped):
            return True
        current = current.__cause__ or current.__context__
    return False


@contextmanager
def impatient() -> Iterator[None]:
    """Paced writes made inside the block do not wait: a single write is
    tried once, and a bulk delete resends unprocessed keys at once, a few
    times, as before pacing."""
    token = _patient.set(False)
    try:
        yield
    finally:
        _patient.reset(token)


def report_progress() -> None:
    """For a backend: tell the caller a paced call is still at work."""
    hook = _progress.get()
    if hook is not None:
        hook()


def is_patient() -> bool:
    """For a backend: whether to wait for a throttled table."""
    return _patient.get() and _budget_seconds > 0
