from datetime import timedelta

import pytest

from supplypulse.streaming.reconciliation import reconcile_day
from supplypulse.streaming.scheduled import recovery_targets


def test_recovery_only_retries_eligible_jobs():
    old = timedelta(minutes=35)
    rows = [
        ("quality", "Running", old), ("calendar", "Interrupted", old),
        ("weather", "Failed · ConnectionError", old), ("news", "Failed · HTTPError 503", old),
        ("news", "Failed · ReadTimeout", timedelta(minutes=4)),
        ("economic", "Failed · ReadTimeout", timedelta(minutes=29)),
        ("news", "Failed · HTTPError 401", old), ("news", "Failed · HTTPError 429", old),
        ("maritime", "Failed · PortWatch requires an access token", old),
        ("calendar", "Running", timedelta(minutes=20)), ("quality", "Failed · invalid", old),
        ("backup", "Interrupted", old), ("training", "Running", old), ("recovery", "Interrupted", old),
    ]
    assert list(recovery_targets(rows)) == ["quality", "calendar", "weather", "news"]


def test_short_recovery_window_is_limited_to_transient_news_and_weather():
    rows = [(job, "Failed · ConnectionError", timedelta(minutes=5))
            for job in ("weather", "news", "economic", "maritime")]
    assert list(recovery_targets(rows)) == ["weather", "news"]


def history():
    key = dict(component_id="X", warehouse_id="W")
    ledger = dict(**key, opening=6, received=0, transfer_net=0, demand=6,
                  consumed=6, shortage=0, closing=0, on_order=20)
    closing = dict(**key, opening=6, on_hand=16, on_order=9, demand_qty=8)
    sale = dict(id=1, command=dict(**key, kind="sale", units=2), imports=1,
                changes={"before": [0], "after": [0]})
    receipt = dict(id=2, command=dict(**key, kind="receipt"), received=16,
                   changes={"before": [0], "after": [16]})
    order = dict(id=3, command=dict(**key, kind="reorder"), ordered=5,
                 changes={"before": [16], "after": [16]})
    return [closing], [ledger], [sale, receipt, order]


def test_shortage_before_receipt_is_lost_demand():
    assert reconcile_day(*history()) == 1


@pytest.mark.parametrize("column", ["opening", "on_hand", "on_order", "demand_qty"])
def test_bad_balance_is_visible(column):
    rows, ledger, events = history()
    rows[0][column] += 1
    with pytest.raises(ValueError, match="Balance mismatch"):
        reconcile_day(rows, ledger, events)


def test_duplicate_ordering_and_missing_evidence():
    rows, ledger, events = history()
    with pytest.raises(ValueError, match="duplicate event"):
        reconcile_day(rows, ledger, [events[0], *events])
    with pytest.raises(ValueError, match="opening mismatch"):
        reconcile_day(rows, ledger, [events[1], events[0], events[2]])
    with pytest.raises(ValueError, match="daily ledger"):
        reconcile_day(rows, ledger * 2, events)
    with pytest.raises(ValueError, match="coverage"):
        reconcile_day([], ledger, events)
    events[0]["imports"] = 2
    with pytest.raises(ValueError, match="import count"):
        reconcile_day(rows, ledger, events)
