import numpy as np
import pandas as pd

from supplypulse.risk.alerts import AlertParams, detect_alerts, evaluate
from supplypulse.risk.scoring import level_of, stockpoint_score


def _series(scores, nsig=3, entity="C1", start="2026-01-01"):
    d = pd.date_range(start, periods=len(scores))
    s = pd.Series(scores, dtype=float)
    return pd.DataFrame({"component_id": entity, "as_of_date": d, "score": s, "n_signals": nsig,
                         "level": level_of(s).to_numpy(), "criticality": 3})


P = AlertParams(raise_score=65, clear_score=50, persistence_days=2, cooldown_days=5, min_signals=2)


def test_level_bands():
    assert list(level_of(pd.Series([10, 30, 60, 90]))) == ["low", "medium", "high", "critical"]


def test_demo_scenario_medium_to_high():
    # risk climbs from medium to high over a week: one alert, previous level = medium
    d = _series([30, 32, 35, 40, 48, 55, 62, 68, 70, 72])
    a = detect_alerts(d, P)
    assert len(a) == 1
    r = a.iloc[0]
    assert r.prev_level == "medium" and r.new_level == "high"
    assert r.created == pd.Timestamp("2026-01-09")       # needs 2 days at >= 65 (persistence)


def test_persistence_blocks_single_day_spike():
    assert len(detect_alerts(_series([30, 30, 80, 30, 30, 30]), P)) == 0


def test_multi_signal_confirmation_blocks_weak_evidence():
    assert len(detect_alerts(_series([70, 72, 74, 75], nsig=1), P)) == 0
    assert len(detect_alerts(_series([70, 72, 74, 75], nsig=2), P)) == 1


def test_hysteresis_keeps_alert_open_until_score_clearly_drops():
    # dips to 55 (above clear=50) do not close the alert; two days below 50 do
    d = _series([70, 72, 55, 58, 71, 72, 40, 40, 30, 30])
    a = detect_alerts(d, P)
    assert len(a) == 1
    assert a.iloc[0].resolved == pd.Timestamp("2026-01-08")


def test_cooldown_prevents_immediate_realert():
    scores = [70, 72, 40, 40, 70, 72, 74]          # closes on day 4, would re-raise on day 6 (< 5 days later)
    assert len(detect_alerts(_series(scores), P)) == 1
    p0 = AlertParams(65, 50, 2, 0, 2)
    assert len(detect_alerts(_series(scores), p0)) == 2


def test_each_component_is_independent():
    d = pd.concat([_series([70, 72, 74], entity="A"), _series([10, 10, 10], entity="B")])
    a = detect_alerts(d, P)
    assert list(a.component_id) == ["A"]


def test_persistence_is_local_and_requires_consecutive_calendar_days():
    p = AlertParams(65, 50, 3, 5, 2)
    alternating = pd.concat([
        _series([70, 40, 71]).assign(warehouse_id="W1"),
        _series([40, 70, 40]).assign(warehouse_id="W2"),
    ])
    assert detect_alerts(alternating, p).empty
    gaps = _series([70, 71, 72, 73, 74]).assign(
        warehouse_id="W1", as_of_date=pd.to_datetime(["2026-04-01", "2026-04-04", "2026-04-09", "2026-04-10", "2026-04-11"]))
    assert detect_alerts(gaps.iloc[:3], p).empty
    results = detect_alerts(pd.concat([gaps, gaps.assign(warehouse_id="W2")]), p)
    assert results.warehouse_id.tolist() == ["W1", "W2"]
    assert (results.created == pd.Timestamp("2026-04-11")).all()
    assert (results.streak_observed_from == pd.Timestamp("2026-04-09")).all()
    assert results.gap_days_before_streak.tolist() == [4, 4]


def test_clear_counter_restarts_after_gap_and_retains_open_episode():
    scores = _series([70, 70, 40, 40, 40]).assign(warehouse_id="W1", as_of_date=pd.to_datetime(
        ["2026-04-01", "2026-04-02", "2026-04-03", "2026-04-07", "2026-04-08"]))
    assert pd.isna(detect_alerts(scores.iloc[:-1], P).iloc[0].resolved)
    assert detect_alerts(scores, P).iloc[0].resolved == pd.Timestamp("2026-04-08")


def test_stockpoint_outcome_credit_requires_same_warehouse_and_eligible_date():
    alerts = pd.DataFrame({"component_id": ["C1", "C1"], "warehouse_id": ["W1", "W2"],
                           "created": pd.to_datetime(["2026-04-08", "2026-03-31"])})
    episodes = pd.DataFrame({"component_id": ["C1", "C1"], "warehouse_id": ["W2", "W3"],
                             "start": pd.to_datetime(["2026-04-01", "2026-04-10"]),
                             "end": pd.to_datetime(["2026-04-01", "2026-04-10"])})
    quality = evaluate(alerts, episodes, pd.Timestamp("2026-04-01"), pd.Timestamp("2026-04-30"), 1)
    assert (quality["alerts"], quality["useful"], quality["false"]) == (1, 0, 1)
    assert (quality["episodes_detected_early"], quality["episodes"]) == (1, 2)
    assert quality["median_lead_days"] == 1


def test_thresholds_come_from_parameters_not_code():
    d = _series([55, 56, 57, 58])
    assert len(detect_alerts(d, AlertParams(50, 40, 2, 5, 2))) == 1
    assert len(detect_alerts(d, AlertParams(65, 50, 2, 5, 2))) == 0


def test_evaluate_counts_useful_late_and_false():
    alerts = pd.DataFrame({"component_id": ["A", "B", "C"],
                           "created": pd.to_datetime(["2026-02-01", "2026-02-01", "2026-02-01"])})
    ep = pd.DataFrame({"component_id": ["A", "B"], "start": pd.to_datetime(["2026-02-08", "2026-01-30"]),
                       "end": pd.to_datetime(["2026-02-12", "2026-02-05"])})
    r = evaluate(alerts, ep, pd.Timestamp("2026-01-20"), pd.Timestamp("2026-03-01"), n_components=3)
    assert (r["useful"], r["late"], r["false"]) == (1, 1, 1)
    assert r["median_lead_days"] == 7.0


def test_scores_are_bounded():
    s = stockpoint_score(np.array([0, 0.5, 1.0, 5.0]), pd.Series([0, 50, 100, 100]))
    assert s.min() >= 0 and s.max() <= 100

def test_supplier_warnings_count_issue_dates_and_event_onsets_separately():
    from supplypulse.risk.supplier_warning import warning_metrics

    start, end = pd.Timestamp("2026-03-01"), pd.Timestamp("2026-03-31")
    directory = pd.DataFrame({"supplier_id": ["S1", "S2"], "region": ["East", "West"]})
    episodes = pd.DataFrame({"supplier_id": ["S1", "S2", "S1", "S1", "S1"],
                             "created": pd.to_datetime(["2026-02-27", "2026-03-07", "2026-03-08",
                                                       "2026-03-09", "2026-03-31"])})
    events = pd.DataFrame([
        ("A", "supplier", "S1", "2026-03-01", False), ("B", "region", "East", "2026-03-10", False),
        ("C", "supplier", "S1", "2026-04-14", False), ("D", "supplier", "S2", "2026-03-09", True),
        ("E", "supplier", "S2", "2026-03-31", False)],
        columns=["disruption_id", "entity_type", "entity_id", "start_date", "is_false_alarm_style"])
    events["start_date"] = pd.to_datetime(events.start_date)
    result = warning_metrics(episodes, events, directory, start, end)
    assert (result["useful"], result["episodes"], result["other_episodes"]) == (2, 4, 2)
    assert result["advance_days_by_disruption"] == {"A": 2, "B": 11, "E": None}
    assert result["median_advance_days"] == 6.5 and result["missed"] == 1
    empty = warning_metrics(episodes.iloc[:0], events.iloc[:0], directory, start, end)
    assert empty["precision"] is empty["recall"] is empty["median_advance_days"] is None
