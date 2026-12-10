import pytest


@pytest.mark.usefixtures("db_ready")
def test_features_use_only_data_available_on_the_day():
    from supplypulse.db import get_engine
    from supplypulse.validate import leakage_check
    r = leakage_check(get_engine(), n=50)
    assert r["passed"], r
    assert len(r["categories_audited"]) > 0
    assert len(r["regions_audited"]) > 0


@pytest.mark.usefixtures("db_ready")
def test_open_orders_never_treated_as_delivered_in_features():
    from sqlalchemy import text

    from supplypulse.db import get_engine
    with get_engine().connect() as c:
        # Check that open/pending orders without actual_arrival never have delay_days recorded
        bad_orders = c.execute(text(
            "SELECT count(*) FROM dwh.fact_shipments WHERE actual_arrival IS NULL AND delay_days IS NOT NULL"
        )).scalar_one()
        assert bad_orders == 0


@pytest.mark.usefixtures("db_ready")
def test_split_boundary_temporal_discipline():
    from sqlalchemy import text

    from supplypulse.db import get_engine
    with get_engine().connect() as c:
        # Check that test split labels (y_stockout_14d) only consider inventory in the 14 days following as_of_date
        orphaned_labels = c.execute(text(
            "SELECT count(*) FROM features.stockpoint_daily WHERE as_of_date > (SELECT max(date) - 14 FROM dwh.fact_inventory_daily) AND y_stockout_14d IS NOT NULL"
        )).scalar_one()
        assert orphaned_labels == 0


@pytest.mark.usefixtures("db_ready")
def test_external_tables_are_published_after_they_are_recorded():
    from sqlalchemy import text

    from supplypulse.db import get_engine
    with get_engine().connect() as c:
        for t in ["dwh.fact_weather_daily", "dwh.fact_port_activity", "dwh.fact_indicators", "dwh.fact_events"]:
            col = "event_date" if t.endswith("events") else "record_date"
            bad = c.execute(text(f"SELECT count(*) FROM {t} WHERE available_date < {col}")).scalar_one()
            assert bad == 0, t
        zero_lag = c.execute(text("SELECT count(*) FROM dwh.fact_weather_daily WHERE available_date <= record_date")).scalar_one()
        assert zero_lag == 0      # a day's weather is known only from the next day on


@pytest.mark.usefixtures("db_ready")
def test_no_future_feature_rows():
    from sqlalchemy import text

    from supplypulse.db import get_engine
    with get_engine().connect() as c:
        n = c.execute(text("SELECT count(*) FROM features.stockpoint_daily WHERE as_of_date > "
                           "(SELECT max(date) FROM dwh.fact_inventory_daily)")).scalar_one()
    assert n == 0


def test_alert_thresholds_are_read_from_config(monkeypatch):
    monkeypatch.setenv("ALERT_RAISE_SCORE", "81")
    from supplypulse.risk.alerts import AlertParams
    assert AlertParams.from_settings().raise_score == 81


def test_olist_seller_priors_strictly_independent_of_validation_and_test():
    """Verify that seller priors computed on the training split have ZERO leakage from validation/test labels."""
    import numpy as np
    import pandas as pd

    from supplypulse.models.train import compute_chronological_seller_priors

    # Build synthetic orders dataset across 3 temporal partitions
    n_orders = 300
    dates = pd.date_range("2024-01-01", periods=n_orders, freq="D")
    sellers = [f"seller_{i % 10}" for i in range(n_orders)]
    is_late = np.random.RandomState(42).binomial(1, 0.25, size=n_orders)

    df = pd.DataFrame({
        "purchase_ts": dates,
        "seller_id": sellers,
        "is_late": is_late,
    })

    cut = int(len(df) * 0.7)
    cut2 = int(len(df) * 0.85)

    tr_orig, va_orig, te_orig = compute_chronological_seller_priors(df, cut, cut2)

    # 1. Zero leakage from validation and test into training
    df_perturbed_va_te = df.copy()
    df_perturbed_va_te.loc[cut:, "is_late"] = 1 - df_perturbed_va_te.loc[cut:, "is_late"]

    tr_pert, va_pert, te_pert = compute_chronological_seller_priors(df_perturbed_va_te, cut, cut2)

    # Training priors and validation assigned priors must be 100% IDENTICAL
    pd.testing.assert_series_equal(tr_orig["seller_prior_late_rate"], tr_pert["seller_prior_late_rate"])
    pd.testing.assert_series_equal(va_orig["seller_prior_late_rate"], va_pert["seller_prior_late_rate"])

    # 2. Chronological discipline within training:
    # Perturbing the last 50 orders of training must NOT change the priors for the first 100 training orders!
    df_perturbed_tr_tail = df.copy()
    df_perturbed_tr_tail.loc[cut - 50:cut - 1, "is_late"] = 1 - df_perturbed_tr_tail.loc[cut - 50:cut - 1, "is_late"]

    tr_pert_tail, _, _ = compute_chronological_seller_priors(df_perturbed_tr_tail, cut, cut2)
    pd.testing.assert_series_equal(
        tr_orig.iloc[:100]["seller_prior_late_rate"],
        tr_pert_tail.iloc[:100]["seller_prior_late_rate"]
    )


def test_seller_prior_immune_to_orders_delivered_after_target_purchase_ts():
    """Verify that seller priors strictly depend on orders whose confirmed delivery occurred before target purchase timestamp (T_delivered < T_purchase).

    Mutating outcomes or labels of orders whose delivery occurred AFTER the target order was placed
    must NOT affect the target order's seller prior.
    """
    import pandas as pd

    from supplypulse.models.train import compute_chronological_seller_priors

    # Order 0: placed Jan 01, delivered Jan 20 (late)
    # Order 1: placed Jan 05, delivered Jan 08 (on time)
    # Order 2 (target): placed Jan 10.
    # At Jan 10:
    # - Order 1 was delivered on Jan 08 (Jan 08 < Jan 10) -> known!
    # - Order 0 is delivered on Jan 20 (Jan 20 > Jan 10) -> NOT known at placement!
    df = pd.DataFrame({
        "purchase_ts": pd.to_datetime(["2024-01-01", "2024-01-05", "2024-01-10", "2024-01-15", "2024-01-25"]),
        "delivered_date": pd.to_datetime(["2024-01-20", "2024-01-08", "2024-01-18", "2024-01-22", "2024-02-01"]),
        "seller_id": ["seller_A", "seller_A", "seller_A", "seller_A", "seller_A"],
        "is_late": [1, 0, 0, 1, 0],
    })

    cut = 3
    cut2 = 4

    tr_orig, _, _ = compute_chronological_seller_priors(df, cut, cut2)
    target_prior_orig = tr_orig.iloc[2]["seller_prior_late_rate"]

    # Perturb Order 0's label (delivered on Jan 20, after Order 2 placement on Jan 10)
    df_perturbed = df.copy()
    df_perturbed.loc[0, "is_late"] = 0  # flip from late (1) to on-time (0)

    tr_pert, _, _ = compute_chronological_seller_priors(df_perturbed, cut, cut2)
    target_prior_pert = tr_pert.iloc[2]["seller_prior_late_rate"]

    # Must be 100% identical because Order 0 was delivered AFTER Order 2's purchase timestamp
    assert target_prior_orig == target_prior_pert

    # In contrast, mutating Order 1 (delivered Jan 08 < Jan 10) MUST change Order 2's prior
    df_pert_order1 = df.copy()
    df_pert_order1.loc[1, "is_late"] = 1  # flip from on-time (0) to late (1)
    tr_pert1, _, _ = compute_chronological_seller_priors(df_pert_order1, cut, cut2)
    assert tr_pert1.iloc[2]["seller_prior_late_rate"] != target_prior_orig


def test_future_shipment_does_not_leak_into_lead_time_planned_or_chokepoints():
    """Verify appending future shipments (po_date > T) never mutates historical feature rows (as_of_date <= T)."""
    import pandas as pd

    from supplypulse.features.build_features import (
        build_stockpoint_features,
        build_supplier_features,
    )

    D = pd.date_range("2026-01-01", periods=25, freq="D")
    cutoff = pd.Timestamp("2026-01-15")

    base_ship = pd.DataFrame({
        "order_id": ["O1"],
        "shipment_id": ["SH-001"],
        "supplier_id": ["S1"],
        "component_id": ["C1"],
        "warehouse_id": ["W1"],
        "po_date": [pd.Timestamp("2026-01-02")],
        "promised_date": [pd.Timestamp("2026-01-12")],  # 10d planned LT
        "actual_arrival": [pd.Timestamp("2026-01-13")],
        "delay_days": [1.0],
        "qty_ordered": [100.0],
        "qty_received": [100.0],
        "mode": ["air"],
        "route_chokepoints": ["{}"],
        "origin_port": ["Port_A"],
    })

    def _make_inputs(ship_df: pd.DataFrame) -> dict:
        inv = pd.DataFrame({
            "date": D,
            "warehouse_id": "W1",
            "component_id": "C1",
            "on_hand": 200.0,
            "on_order": 0.0,
            "safety_stock": 50.0,
            "reorder_point": 80.0,
            "avg_daily_usage": 10.0,
        })
        dem = pd.DataFrame({"date": D, "warehouse_id": "W1", "component_id": "C1", "demand_qty": 10.0})
        sup = pd.DataFrame({
            "supplier_id": ["S1"],
            "country_iso3": ["IND"],
            "region": ["Asia"],
            "tier": [1],
            "financial_health_score": [80.0],
            "backup_supplier_id": [None],
        })
        comp = pd.DataFrame({"component_id": ["C1"], "criticality": ["A"], "unit_cost": [100.0]})
        sc = pd.DataFrame({
            "supplier_id": ["S1"],
            "component_id": ["C1"],
            "share_pct": [1.0],
            "contract_lead_time_days": [12],
        })
        wx = pd.DataFrame({
            "location_id": ["LOC1"],
            "available_date": [pd.Timestamp("2026-01-01")],
            "precip_mm": [0.0],
            "wind_kmh": [10.0],
            "severe_weather_flag": [0],
        })
        link = pd.DataFrame({
            "entity_type": ["supplier", "warehouse"],
            "entity_id": ["S1", "W1"],
            "weather_location_id": ["LOC1", "LOC1"],
        })
        port = pd.DataFrame({
            "pid": ["chokepoint_suez"] * 15,
            "available_date": D[:15],
            "pct_vs_baseline": [-40.0] * 15,
        })
        pdim = pd.DataFrame({
            "pid": ["chokepoint_suez"],
            "name": ["Suez Canal"],
            "kind": ["chokepoint"],
            "synthetic_port_name": [None],
        })
        events = pd.DataFrame({
            "region": pd.Series([], dtype="object"),
            "event_type": pd.Series([], dtype="object"),
            "nlp_category": pd.Series([], dtype="object"),
            "severity_score": pd.Series([], dtype="float64"),
            "available_date": pd.to_datetime([]),
        })
        ind = pd.DataFrame({
            "country_iso3": ["IND", "GLOBAL"],
            "indicator_code": ["LP.LPI.OVRL.XQ", "GSCPI"],
            "available_date": [pd.Timestamp("2026-01-01"), pd.Timestamp("2026-01-01")],
            "value": [3.2, 0.5],
        })
        return {
            "ship": ship_df,
            "order_terms": ship_df.assign(known_date=ship_df.po_date),
            "inv": inv,
            "dem": dem,
            "sup": sup,
            "comp": comp,
            "sc": sc,
            "wx": wx,
            "link": link,
            "port": port,
            "pdim": pdim,
            "events": events,
            "ind": ind,
        }

    d1 = _make_inputs(base_ship)
    open1 = pd.DataFrame(columns=["order_id", "supplier_id", "component_id", "warehouse_id",
                                  "date", "promised_date", "overdue", "outstanding_qty"])
    for key in ("date", "promised_date"):
        open1[key] = pd.to_datetime(open1[key])
    for key in ("outstanding_qty", "overdue"):
        open1[key] = open1[key].astype(float)
    sup1 = build_supplier_features(d1, D, open1)
    sp1 = build_stockpoint_features(d1, D, sup1, open1)

    # Warehouses without linked weather still have a numeric model input on pandas 3.
    no_warehouse_link = dict(d1, link=d1["link"].loc[d1["link"].entity_type != "warehouse"])
    offline = build_stockpoint_features(no_warehouse_link, D, sup1, open1)
    assert pd.api.types.is_float_dtype(offline["wh_wx_severe_7d"])
    assert offline["wh_wx_severe_7d"].eq(0.0).all()

    # Append a future sea shipment (po_date = Jan 20 > Jan 15) with 90d LT and Suez Canal congestion
    future_ship = pd.concat([
        base_ship,
        pd.DataFrame({
            "order_id": ["O_FUT"],
            "shipment_id": ["SH-FUT"],
            "supplier_id": ["S1"],
            "component_id": ["C1"],
            "warehouse_id": ["W1"],
            "po_date": [pd.Timestamp("2026-01-20")],
            "promised_date": [pd.Timestamp("2026-04-20")],  # 90d planned LT!
            "actual_arrival": [pd.NaT],
            "delay_days": [float("nan")],
            "qty_ordered": [500.0],
            "qty_received": [0.0],
            "mode": ["sea"],
            "route_chokepoints": ["{Suez Canal}"],
            "origin_port": ["Port_A"],
        }),
    ], ignore_index=True)

    d2 = _make_inputs(future_ship)
    # Also append future weather/port dates after Jan 15 to verify stale_days does not leak future availability
    d2["wx"] = pd.concat([
        d2["wx"],
        pd.DataFrame({"location_id": ["LOC1"], "available_date": [pd.Timestamp("2026-01-24")], "precip_mm": [50.0], "wind_kmh": [90.0], "severe_weather_flag": [1]}),
    ], ignore_index=True)
    open2 = open1.copy()
    sup2 = build_supplier_features(d2, D, open2)
    sp2 = build_stockpoint_features(d2, D, sup2, open2)

    sup1_hist = sup1[sup1["as_of_date"] <= cutoff].sort_values("as_of_date").reset_index(drop=True)
    sup2_hist = sup2[sup2["as_of_date"] <= cutoff].sort_values("as_of_date").reset_index(drop=True)
    sp1_hist = sp1[sp1["as_of_date"] <= cutoff].sort_values("as_of_date").reset_index(drop=True)
    sp2_hist = sp2[sp2["as_of_date"] <= cutoff].sort_values("as_of_date").reset_index(drop=True)

    pd.testing.assert_series_equal(sup1_hist["route_choke_min_pct"], sup2_hist["route_choke_min_pct"])
    pd.testing.assert_series_equal(sup1_hist["wx_stale_days"], sup2_hist["wx_stale_days"])
    pd.testing.assert_series_equal(sp1_hist["lead_time_planned"], sp2_hist["lead_time_planned"])
    # Before po_date (Jan 2), uses contract_lead_time_days (12); on/after Jan 2 until Jan 15, uses O1's 10d
    assert sp2_hist.iloc[0]["lead_time_planned"] == 12.0
    assert (sp2_hist[sp2_hist["as_of_date"] >= pd.Timestamp("2026-01-02")]["lead_time_planned"] == 10.0).all()
    # After future PO on Jan 20, lead_time_planned updates cleanly to 90.0
    assert (sp2[sp2["as_of_date"] >= pd.Timestamp("2026-01-20")]["lead_time_planned"] == 90.0).all()

