import pandas as pd
import pytest

from supplypulse.data_gen.erp_generator import LOAD_COLUMNS, SMALL, GenConfig, generate


@pytest.fixture(scope="module")
def tables():
    return generate(GenConfig(**SMALL))


def test_all_tables_present_with_expected_columns(tables):
    for name, cols in LOAD_COLUMNS.items():
        assert name in tables
        assert set(cols) <= set(tables[name].columns), name
        assert len(tables[name]) > 0


def test_foreign_keys_are_consistent(tables):
    o, s = tables["fact_orders"], tables["fact_shipments"]
    assert set(s.order_id) <= set(o.order_id)
    assert set(o.supplier_id) <= set(tables["dim_supplier"].supplier_id)
    assert set(o.component_id) <= set(tables["dim_component"].component_id)
    assert set(o.warehouse_id) <= set(tables["dim_warehouse"].warehouse_id)
    assert set(s.carrier_id) <= set(tables["dim_carrier"].carrier_id)
    assert o.order_id.is_unique and s.shipment_id.is_unique


def test_inventory_never_negative_and_complete(tables):
    inv = tables["fact_inventory_daily"]
    assert (inv.on_hand >= 0).all()
    assert (inv.avg_daily_usage > 0).all()
    assert not inv.duplicated(["date", "warehouse_id", "component_id"]).any()


def test_domain_values(tables):
    assert set(tables["dim_component"].criticality) <= {"A", "B", "C"}
    assert set(tables["dim_carrier"]["mode"]) <= {"sea", "air", "road", "rail"}
    assert set(tables["fact_shipments"]["mode"]) <= {"sea", "air", "road", "rail"}
    assert tables["dim_supplier"].financial_health_score.between(0, 100).all()


def test_ground_truth_disruptions(tables):
    gt = tables["ground_truth_disruptions"]
    assert len(gt) >= 12
    share = gt.is_false_alarm_style.mean()
    assert 0.15 <= share <= 0.35
    assert {"supplier_degradation", "weather_event", "port_strike", "demand_surge",
            "financial_distress", "single_source_failure", "transient_delay"} <= set(gt.disruption_type)


def test_degradation_raises_delays(tables):
    gt = tables["ground_truth_disruptions"]
    g = gt[gt.disruption_type == "supplier_degradation"].sort_values("start_date").iloc[0]
    o, s = tables["fact_orders"], tables["fact_shipments"]
    m = o.merge(s, on="order_id")
    m = m[(m.supplier_id == g.entity_id) & m.actual_arrival.notna()]
    before = m[m.po_date_x < g.start_date].delay_days.mean() if "po_date_x" in m else \
        m[m.po_date < g.start_date].delay_days.mean()
    col = "po_date_x" if "po_date_x" in m else "po_date"
    after = m[m[col] >= g.start_date + pd.Timedelta(days=56)].delay_days.mean()
    assert after > before + 3


def test_deterministic_with_same_seed():
    a = generate(GenConfig(**SMALL))["fact_orders"]
    b = generate(GenConfig(**SMALL))["fact_orders"]
    pd.testing.assert_frame_equal(a, b)
