"""A callback that arrives while the previous one is being processed is
processed too, without waiting for later traffic (4.0).

Callback N+1 that meets N's live claim is queued. N's delivery read the queue
before it claimed, so nothing took N+1 until a later callback outlived the
gap timeout or a poll ran. Now the delivery that recorded N takes what was
queued behind it, and the delivery that queued N+1 looks once more after its
write (N may have finished in between).

Two processors on one subscriber, against the real store of the run's
backend. No timing: one delivery runs inside a hook of the other, at the
point the interleaving needs.
"""

from __future__ import annotations

import asyncio
import os
import threading
import uuid
from collections.abc import Callable
from typing import Any

import pytest

from actingweb.actor import Actor
from actingweb.callback_processor import (
    CallbackProcessor,
    ProcessedCallback,
    ProcessResult,
)
from actingweb.db.exceptions import DbError
from actingweb.interface.actor_interface import ActorInterface
from actingweb.subscription import Subscription
from tests._adoption_helpers import make_config


@pytest.fixture(autouse=True)
def _no_pg_delete_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests count the log lines of the pending queue; the CI matrix
    turns on PostgreSQL's delete diagnostics, whose WARNING lines would be
    counted too."""
    monkeypatch.delenv("ACTINGWEB_PG_DELETE_DIAGNOSTICS", raising=False)


BACKEND = os.environ.get("DATABASE_BACKEND", "dynamodb")


class _Sub:
    """One subscriber-side subscription and as many deliveries as a test
    needs, each with its own processor (as each request has)."""

    def __init__(self) -> None:
        config = make_config(database=BACKEND)
        actor = Actor(config=config)
        assert actor.create(
            url="https://test.example.com/",
            creator=f"{uuid.uuid4().hex[:12]}@example.com",
            passphrase="pw",
        )
        self.interface = ActorInterface(actor)
        self.peer, self.sub = uuid.uuid4().hex, uuid.uuid4().hex
        assert Subscription(
            actor_id=actor.id,
            peerid=self.peer,
            subid=self.sub,
            callback=True,
            config=config,
        ).create(target="properties", granularity="high")
        self.ran: list[int] = []

    def processor(self) -> CallbackProcessor:
        return CallbackProcessor(self.interface, max_retries=3, retry_backoff_base=0)

    def record(self, cb: ProcessedCallback) -> None:
        self.ran.append(cb.sequence)

    def deliver(
        self,
        processor: CallbackProcessor,
        sequence: int,
        handler: Callable[[ProcessedCallback], None] | None = None,
        *,
        on_loop: bool = False,
    ) -> ProcessResult:
        """One delivery. ``on_loop`` runs it through the async twin, the
        handler wrapped as a coroutine (a delivery the handler starts inline
        stays synchronous: a loop is already running)."""
        run = handler or self.record
        if not on_loop:
            return processor.process_callback_sync(
                peer_id=self.peer,
                subscription_id=self.sub,
                sequence=sequence,
                data={"v": sequence},
                handler=run,
            )

        async def coroutine(cb: ProcessedCallback) -> None:
            run(cb)

        return asyncio.run(
            processor.process_callback(
                peer_id=self.peer,
                subscription_id=self.sub,
                sequence=sequence,
                data={"v": sequence},
                handler=coroutine,
            )
        )

    def sequence(self) -> int:
        return self.processor()._get_last_seq(self.peer, self.sub)  # noqa: SLF001

    def queued(self) -> list[int]:
        return [
            c["sequence"]
            for c in self.processor()._get_pending(self.peer, self.sub)  # noqa: SLF001
        ]


def _during_first(sub: _Sub, other: Callable[[], Any]) -> Callable[..., None]:
    """A handler that records, and runs ``other`` while callback 1 is being
    processed (its claim is live, its sequence not yet recorded)."""

    def handler(cb: ProcessedCallback) -> None:
        sub.record(cb)
        if cb.sequence == 1:
            other()

    return handler


def _before_queue_write(processor: CallbackProcessor, other: Callable[[], Any]) -> None:
    """Run ``other`` between the delivery's decision to queue and its write
    to the queue."""
    real = processor._add_pending  # noqa: SLF001

    def add(*args: Any, **kwargs: Any) -> bool:
        other()
        return real(*args, **kwargs)

    processor._add_pending = add  # type: ignore[method-assign]  # noqa: SLF001


@pytest.mark.parametrize("queued", ["before the sequence write", "after it"])
def test_a_callback_queued_behind_a_live_claim_is_processed_sync(queued: str) -> None:
    s = _Sub()
    a, b = s.processor(), s.processor()
    answers: dict[str, ProcessResult] = {}
    if queued == "before the sequence write":
        # B meets A's live claim, queues 2 and answers; A then records 1.
        handler = _during_first(s, lambda: answers.update(b=s.deliver(b, 2)))
        answers["a"] = s.deliver(a, 1, handler)
        assert answers["b"] == ProcessResult.PENDING
    else:
        # B has decided to queue 2 (it read sequence 0); A's whole delivery
        # of 1 runs before B's write, so A's look at the queue finds nothing.
        _before_queue_write(b, lambda: answers.update(a=s.deliver(a, 1)))
        answers["b"] = s.deliver(b, 2)
        assert answers["b"] == ProcessResult.PROCESSED
    assert answers["a"] == ProcessResult.PROCESSED
    assert s.ran == [1, 2]
    assert s.sequence() == 2
    assert s.queued() == []


@pytest.mark.parametrize("queued", ["before the sequence write", "after it"])
def test_a_callback_queued_behind_a_live_claim_is_processed_async(queued: str) -> None:
    s = _Sub()
    a, b = s.processor(), s.processor()
    answers: dict[str, ProcessResult] = {}

    async def record(cb: ProcessedCallback) -> None:
        s.record(cb)

    async def deliver(
        processor: CallbackProcessor, sequence: int, handler: Any = record
    ) -> ProcessResult:
        return await processor.process_callback(
            peer_id=s.peer,
            subscription_id=s.sub,
            sequence=sequence,
            data={"v": sequence},
            handler=handler,
        )

    async def run() -> None:
        if queued == "before the sequence write":

            async def handler(cb: ProcessedCallback) -> None:
                s.record(cb)
                if cb.sequence == 1:
                    answers["b"] = await deliver(b, 2)

            answers["a"] = await deliver(a, 1, handler)
            assert answers["b"] == ProcessResult.PENDING
        else:

            def other() -> None:
                # A's delivery on a loop of its own (the hook is not a
                # coroutine); joined before B's write, so the order is fixed.
                done = threading.Thread(
                    target=lambda: answers.update(a=asyncio.run(deliver(a, 1)))
                )
                done.start()
                done.join(timeout=30)

            _before_queue_write(b, other)
            answers["b"] = await deliver(b, 2)
            assert answers["b"] == ProcessResult.PROCESSED

    asyncio.run(run())
    assert answers["a"] == ProcessResult.PROCESSED
    assert s.ran == [1, 2]
    assert s.sequence() == 2
    assert s.queued() == []


def test_a_queue_write_during_a_prune_is_kept() -> None:
    """The queue row is read, changed and written: a write that lands between
    a prune's read and its write must survive the prune."""
    s = _Sub()
    a, b = s.processor(), s.processor()
    assert a._add_pending(s.peer, s.sub, {"sequence": 1, "data": {}})  # noqa: SLF001
    real = a._read_pending_row  # noqa: SLF001
    first = {"done": False}

    def read(*args: Any, **kwargs: Any) -> Any:
        row = real(*args, **kwargs)
        if not first["done"]:
            first["done"] = True
            assert b._add_pending(s.peer, s.sub, {"sequence": 2, "data": {}})  # noqa: SLF001
        return row

    a._read_pending_row = read  # type: ignore[method-assign]  # noqa: SLF001
    a._prune_pending(s.peer, s.sub, 1)  # noqa: SLF001
    assert s.queued() == [2]


def test_a_gap_in_the_queue_is_not_skipped() -> None:
    """3 arrives while 1 is processed and 2 never does: 3 stays queued."""
    s = _Sub()
    a, b = s.processor(), s.processor()
    answers: dict[str, ProcessResult] = {}
    handler = _during_first(s, lambda: answers.update(b=s.deliver(b, 3)))
    assert s.deliver(a, 1, handler) == ProcessResult.PROCESSED
    assert answers["b"] == ProcessResult.PENDING
    assert s.ran == [1]
    assert s.sequence() == 1
    assert s.queued() == [3]


@pytest.mark.parametrize("on_loop", [False, True], ids=["sync", "async"])
def test_a_queued_callback_whose_handler_fails_leaves_the_first_answer(
    on_loop: bool,
) -> None:
    """An ordinary handler error is logged and the sequence moves on, as for
    a callback that was not queued."""
    s = _Sub()
    a, b = s.processor(), s.processor()

    def handler(cb: ProcessedCallback) -> None:
        s.record(cb)
        if cb.sequence == 1:
            s.deliver(b, 2)
        else:
            raise ValueError("the application's hook failed")

    assert s.deliver(a, 1, handler, on_loop=on_loop) == ProcessResult.PROCESSED
    assert s.ran == [1, 2]
    assert s.sequence() == 2
    assert s.queued() == []


@pytest.mark.parametrize("on_loop", [False, True], ids=["sync", "async"])
def test_a_queued_callback_that_meets_a_store_fault_stays_queued(
    on_loop: bool,
) -> None:
    """The first callback was processed and is answered so; the queued one
    keeps its place and its claim is handed back."""
    s = _Sub()
    a, b = s.processor(), s.processor()

    def handler(cb: ProcessedCallback) -> None:
        s.record(cb)
        if cb.sequence == 1:
            s.deliver(b, 2)
        else:
            raise DbError("replica write", s.interface.id)

    assert s.deliver(a, 1, handler, on_loop=on_loop) == ProcessResult.PROCESSED
    assert s.ran == [1, 2]
    assert s.sequence() == 1
    assert s.queued() == [2]
    assert s.processor().precheck(s.peer, s.sub, 2) is None  # no live claim


@pytest.mark.parametrize("on_loop", [False, True], ids=["sync", "async"])
def test_a_rebuild_a_queued_callback_calls_for_reaches_the_caller(
    on_loop: bool,
) -> None:
    s = _Sub()
    a, b = s.processor(), s.processor()

    def handler(cb: ProcessedCallback) -> None:
        s.record(cb)
        if cb.sequence == 1:
            s.deliver(b, 2)
        else:
            cb.out_of_step = {"list": "notes", "operation": "insert"}

    assert s.deliver(a, 1, handler, on_loop=on_loop) == ProcessResult.REBUILD
    assert s.ran == [1, 2]
    assert s.sequence() == 2
    assert s.processor().rebuild_state(s.peer, s.sub)["lists"] == ["notes"]


def test_a_delivery_takes_no_more_from_the_queue_than_its_bound() -> None:
    s = _Sub()
    a, b = s.processor(), s.processor()
    a.DRAIN_MAX_CALLBACKS = 2  # type: ignore[misc]

    def others() -> None:
        for sequence in (2, 3, 4, 5):
            assert s.deliver(b, sequence) == ProcessResult.PENDING

    assert s.deliver(a, 1, _during_first(s, others)) == ProcessResult.PROCESSED
    assert s.ran == [1, 2, 3]
    assert s.sequence() == 3
    assert s.queued() == [4, 5]
    # The next delivery, itself out of order, takes the rest and then itself.
    assert s.deliver(s.processor(), 6) == ProcessResult.PROCESSED
    assert s.ran == [1, 2, 3, 4, 5, 6]
    assert s.sequence() == 6
    assert s.queued() == []


def test_a_queued_callback_another_delivery_processed_is_not_run_again() -> None:
    """A read the queue, the state row and the sequence (2 is next); before
    its claim is written, a redelivery of 2 claims and processes it. A's
    claim is a compare-and-swap on the row it read, so it loses and 2 runs
    once."""
    s = _Sub()
    a, b, c = s.processor(), s.processor(), s.processor()
    claims = {"count": 0, "raced": False}
    real_claim = a._claim  # noqa: SLF001

    def claim(*args: Any, **kwargs: Any) -> Any:
        claims["count"] += 1
        if claims["count"] == 2:  # the drain's claim on 2
            claims["raced"] = True
            assert s.deliver(c, 2) == ProcessResult.PROCESSED
        return real_claim(*args, **kwargs)

    a._claim = claim  # type: ignore[method-assign]  # noqa: SLF001
    handler = _during_first(s, lambda: s.deliver(b, 2))
    assert s.deliver(a, 1, handler) == ProcessResult.PROCESSED
    assert claims["raced"]
    assert s.ran == [1, 2]
    assert s.sequence() == 2
    # The redelivery pruned the copy that was queued for it.
    assert s.queued() == []


def test_two_queue_writes_at_once_both_stay() -> None:
    s = _Sub()
    a, b = s.processor(), s.processor()
    real = a._read_pending_row  # noqa: SLF001
    first = {"done": False}

    def read(*args: Any, **kwargs: Any) -> Any:
        row = real(*args, **kwargs)
        if not first["done"]:
            first["done"] = True
            assert b._add_pending(s.peer, s.sub, {"sequence": 3, "data": {}})  # noqa: SLF001
        return row

    a._read_pending_row = read  # type: ignore[method-assign]  # noqa: SLF001
    assert a._add_pending(s.peer, s.sub, {"sequence": 2, "data": {}})  # noqa: SLF001
    assert s.queued() == [2, 3]


def test_a_sequence_is_queued_once() -> None:
    s = _Sub()
    a = s.processor()
    for _ in range(2):
        assert a._add_pending(s.peer, s.sub, {"sequence": 2, "data": {}})  # noqa: SLF001
    assert s.queued() == [2]


def test_a_callback_with_a_number_that_is_not_finite_is_not_queued() -> None:
    """Stored, it would never compare equal to itself, and every later
    compare-and-swap of the queue would lose."""
    s = _Sub()
    a = s.processor()
    result = a.process_callback_sync(
        peer_id=s.peer,
        subscription_id=s.sub,
        sequence=2,
        data={"v": float("nan")},
        handler=s.record,
    )
    assert result == ProcessResult.REJECTED
    assert s.queued() == []


def test_the_first_queued_callback_is_taken_whatever_time_has_passed() -> None:
    """The time bound applies after the first: a callback queued behind a
    slow handler is exactly the one that must not be left."""
    s = _Sub()
    a, b = s.processor(), s.processor()
    a.DRAIN_SECONDS = 0  # type: ignore[misc]

    def others() -> None:
        for sequence in (2, 3):
            assert s.deliver(b, sequence) == ProcessResult.PENDING

    assert s.deliver(a, 1, _during_first(s, others)) == ProcessResult.PROCESSED
    assert s.ran == [1, 2]
    assert s.queued() == [3]


def test_a_callback_left_at_the_head_of_the_queue_is_no_gap() -> None:
    """3 was left queued by a bounded drain and has waited longer than the
    gap timeout. The next delivery takes it and then itself; it does not
    trigger a resync, which would clear callbacks already answered."""
    s = _Sub()
    a, b = s.processor(), s.processor()
    a.DRAIN_SECONDS = 0  # type: ignore[misc]

    def others() -> None:
        for sequence in (2, 3):
            s.deliver(b, sequence)

    s.deliver(a, 1, _during_first(s, others))
    assert s.queued() == [3]
    late = CallbackProcessor(
        s.interface, gap_timeout_seconds=0, max_retries=3, retry_backoff_base=0
    )
    assert s.deliver(late, 4) == ProcessResult.PROCESSED
    assert s.ran == [1, 2, 3, 4]
    assert s.sequence() == 4
    assert s.queued() == []


# --- Span-format plan, Part C: contention on the pending queue --------------


def _pending_cas(
    monkeypatch: pytest.MonkeyPatch, s: _Sub, answers: list[bool] | None
) -> list[str]:
    """The pending row's conditional update loses (answers False) for each
    False in ``answers`` and then writes for real; ``None``: it always loses.
    Other rows are untouched. Returns the names it was called for."""
    from actingweb.attribute import Attributes

    real = Attributes.conditional_update_attr
    pending = f"pending:{s.peer}:{s.sub}"
    calls: list[str] = []

    def cas(self: Attributes, *args: Any, **kwargs: Any) -> bool:
        name = kwargs.get("name", args[0] if args else None)
        if name != pending:
            return real(self, *args, **kwargs)
        calls.append(str(name))
        if answers is None or (answers and not answers.pop(0)):
            return False
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Attributes, "conditional_update_attr", cas)
    return calls


def _pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    seen: list[float] = []
    monkeypatch.setattr("actingweb.callback_processor._contention_pause", seen.append)
    return seen


def test_a_lost_swap_is_retried_after_a_pause(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-29."""
    import logging

    s = _Sub()
    a = s.processor()
    assert a._add_pending(s.peer, s.sub, {"sequence": 2, "data": {}})  # noqa: SLF001
    calls = _pending_cas(monkeypatch, s, [False, False])
    pauses = _pauses(monkeypatch)
    with caplog.at_level(logging.DEBUG, logger="actingweb"):
        assert a._add_pending(s.peer, s.sub, {"sequence": 3, "data": {}})  # noqa: SLF001
    assert len(calls) == 3
    assert len(pauses) == 2 and all(0 < p <= 0.025 for p in pauses)
    assert s.queued() == [2, 3]
    assert not [r for r in caplog.records if r.levelno > logging.DEBUG]


def test_a_swap_that_keeps_losing_is_logged_as_contention(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-30: the processor raises the contention fault (a ``DbError``, so
    the request still answers 503); the integrations log it once, as a
    WARNING naming contention."""
    import logging

    from actingweb.db.exceptions import DbContention
    from actingweb.interface.integrations._errors import log_db_error

    s = _Sub()
    a = s.processor()
    assert a._add_pending(s.peer, s.sub, {"sequence": 2, "data": {}})  # noqa: SLF001
    calls = _pending_cas(monkeypatch, s, None)
    pauses = _pauses(monkeypatch)
    with caplog.at_level(logging.DEBUG, logger="actingweb"):
        with pytest.raises(DbContention) as raised:
            a._add_pending(s.peer, s.sub, {"sequence": 3, "data": {}})  # noqa: SLF001
        assert not [r for r in caplog.records if r.levelno > logging.DEBUG]
        log_db_error(raised.value)
    assert len(calls) == CallbackProcessor._PENDING_SWAP_TRIES  # noqa: SLF001
    assert len(pauses) == CallbackProcessor._PENDING_SWAP_TRIES - 1  # noqa: SLF001
    assert sum(pauses) < 0.1
    (line,) = [r for r in caplog.records if r.levelno > logging.DEBUG]
    assert line.levelno == logging.WARNING
    assert "contention on the callback pending queue" in line.getMessage()
    assert "Database fault" not in line.getMessage()
    assert s.queued() == [2]


@pytest.mark.parametrize("where", ["read", "create", "conditional update"])
def test_a_store_fault_in_the_swap_is_still_a_database_fault(
    where: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-31: one try, no pause, a plain ``DbError`` logged at ERROR. The
    conditional update's fault is the backend's: with ``strict`` it raises,
    without it it answers False (the shape both backends give)."""
    import logging

    from actingweb.attribute import Attributes
    from actingweb.db.exceptions import DbContention
    from actingweb.interface.integrations._errors import log_db_error

    s = _Sub()
    a = s.processor()
    if where != "create":
        assert a._add_pending(s.peer, s.sub, {"sequence": 2, "data": {}})  # noqa: SLF001
    tries: list[str] = []
    pauses = _pauses(monkeypatch)

    if where == "read":

        def read(self: Any, *_a: Any, **_k: Any) -> Any:
            tries.append(where)
            raise DbError("attribute get_attr")

        monkeypatch.setattr(a, "_read_pending_row", read.__get__(a))
    elif where == "create":

        def create(self: Attributes, *_a: Any, **_k: Any) -> bool:
            tries.append(where)
            raise DbError("attribute create", s.interface.id)

        monkeypatch.setattr(Attributes, "create_attr_if_absent", create)
    else:

        def cas(self: Attributes, *_a: Any, strict: bool = False, **_k: Any) -> bool:
            tries.append(where)
            if strict:
                raise DbError("attribute conditional update", s.interface.id)
            return False

        monkeypatch.setattr(Attributes, "conditional_update_attr", cas)
    with caplog.at_level(logging.DEBUG, logger="actingweb"):
        with pytest.raises(DbError) as raised:
            a._add_pending(s.peer, s.sub, {"sequence": 3, "data": {}})  # noqa: SLF001
        log_db_error(raised.value)
    assert not isinstance(raised.value, DbContention)
    assert tries == [where]
    assert pauses == []
    (line,) = [r for r in caplog.records if r.levelno > logging.DEBUG]
    assert line.levelno == logging.ERROR
    assert "Database fault answered 503" in line.getMessage()


def test_a_contended_prune_is_logged_as_contention(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-35: callback 2 waits in the queue; delivering 1 processes both,
    and the prune that follows loses every try."""
    import logging

    s = _Sub()
    a = s.processor()
    assert a._add_pending(s.peer, s.sub, {"sequence": 2, "data": {"v": 2}})  # noqa: SLF001
    _pending_cas(monkeypatch, s, None)
    _pauses(monkeypatch)
    with caplog.at_level(logging.DEBUG, logger="actingweb"):
        assert s.deliver(a, 1) == ProcessResult.PROCESSED
    assert s.ran == [1, 2]
    assert s.sequence() == 2
    lines = [r for r in caplog.records if r.levelno > logging.DEBUG]
    assert len(lines) == 1
    assert lines[0].levelno == logging.WARNING
    assert "contention" in lines[0].getMessage()


@pytest.mark.parametrize("on_loop", [False, True], ids=["sync", "async"])
def test_contention_reaches_the_delivery_as_contention(
    on_loop: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-30 through a delivery: a callback behind a gap whose queue write
    keeps losing raises ``DbContention`` out of ``process_callback*`` (the
    integrations answer it 503), with nothing logged above DEBUG on the way."""
    import logging

    from actingweb.db.exceptions import DbContention

    s = _Sub()
    a = s.processor()
    assert a._add_pending(s.peer, s.sub, {"sequence": 5, "data": {}})  # noqa: SLF001
    _pending_cas(monkeypatch, s, None)
    _pauses(monkeypatch)
    with caplog.at_level(logging.DEBUG, logger="actingweb"):
        with pytest.raises(DbContention):
            s.deliver(a, 3, on_loop=on_loop)
    assert not [r for r in caplog.records if r.levelno > logging.DEBUG]
    assert s.ran == []
    assert s.queued() == [5]


def test_the_pause_sleeps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Iteration 6: a swap that keeps losing sleeps between its tries (the
    other contention tests replace the pause; this one only the clock)."""
    from actingweb.db.exceptions import DbContention

    s = _Sub()
    a = s.processor()
    assert a._add_pending(s.peer, s.sub, {"sequence": 2, "data": {}})  # noqa: SLF001
    _pending_cas(monkeypatch, s, None)
    slept: list[float] = []
    monkeypatch.setattr("actingweb.callback_processor.time.sleep", slept.append)
    with pytest.raises(DbContention):
        a._add_pending(s.peer, s.sub, {"sequence": 3, "data": {}})  # noqa: SLF001
    assert len(slept) == CallbackProcessor._PENDING_SWAP_TRIES - 1  # noqa: SLF001
    assert all(0.005 <= p <= 0.024 for p in slept)


@pytest.mark.parametrize("how", ["copy", "pickle"])
def test_a_copied_contention_keeps_its_text(how: str) -> None:
    """Iteration 4: copy, pickle and process pools rebuild an exception from
    its ``args``; the text must survive that unchanged."""
    import copy
    import pickle

    from actingweb.db.exceptions import DbContention, DbError

    e = DbContention("callback pending queue", "a1")
    again = copy.copy(e) if how == "copy" else pickle.loads(pickle.dumps(e))
    assert (
        str(again)
        == str(e)
        == ("contention on the callback pending queue for actor a1")
    )
    assert isinstance(again, DbContention) and isinstance(again, DbError)


@pytest.mark.parametrize("how", ["copy", "pickle"])
def test_every_store_fault_survives_a_copy(how: str) -> None:
    """Iteration 13: ``DbError`` and its subclasses keep their text, their
    attributes and their notes through copy and pickle."""
    import copy
    import pickle

    from actingweb.db.exceptions import (
        AttributeKeyCollision,
        CreatorTaken,
        DbContention,
        DbError,
        DbErrorAfterWrite,
        DeletionInProgress,
    )

    for e in (
        DbError("x", "a1"),
        DbErrorAfterWrite("y", "a2"),
        DbContention("callback pending queue", "a3"),
        CreatorTaken("someone@example.com"),
        DeletionInProgress("a4", retry_after=7),
        AttributeKeyCollision("b", "n", "a5"),
    ):
        e.add_note("a note")
        again = copy.copy(e) if how == "copy" else pickle.loads(pickle.dumps(e))
        assert type(again) is type(e)
        assert str(again) == str(e), type(e).__name__
        assert again.__notes__ == ["a note"], type(e).__name__
        assert vars(again) == vars(e), type(e).__name__
