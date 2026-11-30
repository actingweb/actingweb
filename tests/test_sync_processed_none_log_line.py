"""A poll that applies none of the diffs it fetched says why
(thoughts/plans/2026-11-30-span-format-cross-version-guarantee.md, Part C:
AC-27, AC-28).

All already applied is INFO; any queued behind a gap, refused or
triggering a resync is a WARNING with the counts. The baseline fetch that
follows is made either way.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from actingweb.callback_processor import CallbackProcessor, ProcessResult
from actingweb.interface.subscription_manager import SubscriptionManager
from actingweb.subscription_config import SubscriptionProcessingConfig
from tests.test_subscription_baseline_fetch import FakeCoreActor

LOGGER = "actingweb.interface.subscription_manager"


def _poll(
    results: list[ProcessResult], use_async: bool, caplog: pytest.LogCaptureFixture
) -> tuple[Any, MagicMock, MagicMock]:
    actor = FakeCoreActor()
    actor._subscriptions[("peer_1", "sub_1", True)] = {
        "peerid": "peer_1",
        "subscriptionid": "sub_1",
        "target": "properties",
        "callback": True,
    }
    manager = SubscriptionManager(actor)  # type: ignore[arg-type]
    config = SubscriptionProcessingConfig(
        enabled=True, auto_sequence=True, auto_storage=True
    )
    answer = {
        "sequence": 5,
        "data": [{"sequence": 3 + i, "data": {"p": i}} for i in range(len(results))],
    }
    proxy = MagicMock()
    proxy.get_resource.return_value = answer
    proxy.get_resource_async = AsyncMock(return_value=answer)
    proxy.change_resource_async = AsyncMock(return_value={})
    baseline = MagicMock(return_value={"p": {"value": 1}})
    baseline_async = AsyncMock(return_value={"p": {"value": 1}})
    with (
        patch.object(manager, "_get_peer_proxy", return_value=proxy),
        patch.object(manager, "_fetch_and_transform_baseline", baseline),
        patch.object(manager, "_fetch_and_transform_baseline_async", baseline_async),
        patch.object(
            CallbackProcessor, "process_callback_sync", side_effect=list(results)
        ),
        patch.object(
            CallbackProcessor,
            "process_callback",
            AsyncMock(side_effect=list(results)),
        ),
        patch.object(
            CallbackProcessor,
            "rebuild_state",
            return_value={"owed": False, "lists": []},
        ),
        patch("actingweb.remote_storage.RemotePeerStore"),
        patch("actingweb.subscription.Subscription"),
        caplog.at_level(logging.DEBUG, logger=LOGGER),
    ):
        if use_async:
            result = asyncio.run(
                manager.sync_subscription_async(
                    peer_id="peer_1", subscription_id="sub_1", config=config
                )
            )
        else:
            result = manager.sync_subscription(
                peer_id="peer_1", subscription_id="sub_1", config=config
            )
    return result, baseline, baseline_async


def _processed_none(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == LOGGER and "fetching baseline" in r.getMessage()
    ]


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
def test_all_duplicates_is_info(
    use_async: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-27."""
    result, baseline, baseline_async = _poll(
        [ProcessResult.DUPLICATE, ProcessResult.DUPLICATE], use_async, caplog
    )
    (line,) = _processed_none(caplog)
    assert line.levelno == logging.INFO
    assert "already applied" in line.getMessage()
    assert "sub_1" in line.getMessage()
    assert not [
        r for r in caplog.records if r.name == LOGGER and r.levelno >= logging.WARNING
    ]
    (baseline_async if use_async else baseline).assert_called_once()
    assert result.success is True


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "outcome,word",
    [
        (ProcessResult.PENDING, "queued behind a gap"),
        (ProcessResult.REJECTED, "refused"),
        (ProcessResult.RESYNC_TRIGGERED, "triggered a resync"),
    ],
    ids=["queued", "refused", "resync"],
)
def test_queued_or_refused_is_a_warning_with_counts(
    use_async: bool,
    outcome: ProcessResult,
    word: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-28."""
    _result, baseline, baseline_async = _poll(
        [ProcessResult.DUPLICATE, outcome, outcome], use_async, caplog
    )
    (line,) = _processed_none(caplog)
    assert line.levelno == logging.WARNING
    text = line.getMessage()
    assert f"2 {word}" in text
    assert "1 already applied" in text
    assert "Fetched 3 diffs" in text
    (baseline_async if use_async else baseline).assert_called_once()
