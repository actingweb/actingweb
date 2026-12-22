"""``actingweb.pacing.progress_hook``: which exception leaves the block (4.2).

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-98 and
the Phase 1 outside voice: the caller's stop is handed back as raised, but
never in place of an exception that does not come from it, and a stop is
sticky.
"""

import pytest

from actingweb import pacing
from actingweb.db.exceptions import DbError


class Stop(Exception):
    pass


def _stop() -> None:
    raise Stop()


def test_a_fault_raised_after_a_folded_stop_leaves_as_itself() -> None:
    with pytest.raises(DbError, match="a real fault"), pacing.progress_hook(_stop):
        try:
            pacing.report_progress()
        except DbError:
            pass  # folds DbError: the test's own fold
        raise DbError("a real fault")


def test_an_interrupt_after_a_folded_stop_leaves_as_itself() -> None:
    with pytest.raises(KeyboardInterrupt), pacing.progress_hook(_stop):
        try:
            pacing.report_progress()
        except DbError:
            pass  # folds DbError: the test's own fold
        raise KeyboardInterrupt()


def test_a_fault_wrapping_the_stop_leaves_as_the_stop() -> None:
    with pytest.raises(Stop), pacing.progress_hook(_stop):
        try:
            pacing.report_progress()
        except DbError as e:
            raise DbError("a backend's own wrap") from e


def test_a_stop_is_sticky_and_the_hook_is_not_called_again() -> None:
    calls: list[int] = []

    def hook() -> None:
        calls.append(1)
        raise Stop()

    later_raised = False
    with pytest.raises(Stop), pacing.progress_hook(hook):
        try:
            pacing.report_progress()
        except DbError:
            pass  # folds DbError: the test's own fold
        try:
            pacing.report_progress()
        except DbError:  # folds DbError: the test's own fold
            later_raised = True
    assert later_raised
    assert calls == [1]
