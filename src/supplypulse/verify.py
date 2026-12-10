"""Sanity check of the database.   Run:  python -m supplypulse.verify"""
from __future__ import annotations

from sqlalchemy import text

from supplypulse.db import get_engine

TABLES = [
    "dwh.dim_supplier", "dwh.dim_component", "dwh.dim_warehouse", "dwh.dim_carrier",
    "dwh.supplier_components", "dwh.fact_orders", "dwh.fact_shipments",
    "dwh.fact_inventory_daily", "dwh.fact_demand_daily", "dwh.ground_truth_disruptions",
]


def main() -> None:
    eng = get_engine()
    with eng.connect() as c:
        print("== row counts ==")
        for t in TABLES:
            print(f"{t:<32}{c.execute(text(f'SELECT count(*) FROM {t}')).scalar_one():>10,}")

        n_idx = c.execute(text(
            "SELECT count(*) FROM pg_indexes WHERE schemaname IN ('dwh','features','serving')"
        )).scalar_one()
        n_tab = c.execute(text(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema IN ('dwh','features','serving')"
        )).scalar_one()
        print(f"\ntables in dwh/features/serving: {n_tab}   indexes: {n_idx}")

        print("\n== injected disruptions ==")
        for r in c.execute(text(
            "SELECT disruption_id, disruption_type, entity_id, start_date, end_date, "
            "is_false_alarm_style FROM dwh.ground_truth_disruptions ORDER BY start_date")):
            flag = "  (false-alarm style)" if r[5] else ""
            print(f"{r[0]}  {r[1]:<22}{r[2]:<10}{r[3]} -> {r[4]}{flag}")

        row = c.execute(text(
            "SELECT entity_id, start_date FROM dwh.ground_truth_disruptions "
            "WHERE disruption_type='supplier_degradation' ORDER BY start_date DESC LIMIT 1"
        )).first()
        if row:
            sid = row[0]
            print(f"\n== demo story: supplier {sid} (degradation started {row[1]}) ==")
            print("week of arrival    avg delay (days)   late shipments")
            for r in c.execute(text("""
                SELECT date_trunc('week', s.actual_arrival)::date AS wk,
                       round(avg(s.delay_days)::numeric, 1) AS avg_delay,
                       count(*) FILTER (WHERE s.delay_days > 1) AS late
                FROM dwh.fact_shipments s JOIN dwh.fact_orders o USING (order_id)
                WHERE o.supplier_id = :sid AND s.actual_arrival IS NOT NULL
                GROUP BY 1 ORDER BY 1 DESC LIMIT 10"""), {"sid": sid}):
                print(f"{r[0]!s:<19}{float(r[1]):>10}{r[2]:>17}")

        below = c.execute(text("""
            SELECT count(*) FROM dwh.fact_inventory_daily
            WHERE date = (SELECT max(date) FROM dwh.fact_inventory_daily)
              AND on_hand < safety_stock""")).scalar_one()
        print(f"\ncomponent-warehouse pairs below safety stock on the last day: {below}")

        print("\n== external data coverage (ERP data ends on the last inventory date) ==")
        erp_end = c.execute(text("SELECT max(date) FROM dwh.fact_inventory_daily")).scalar_one()
        cov = [
            ("weather (daily)", "dwh.fact_weather_daily", "record_date", "1=1"),
            ("PortWatch chokepoints", "dwh.fact_port_activity", "record_date",
             "port_or_chokepoint_id LIKE 'chokepoint%'"),
            ("PortWatch ports", "dwh.fact_port_activity", "record_date",
             "port_or_chokepoint_id NOT LIKE 'chokepoint%'"),
            ("World Bank LPI", "dwh.fact_indicators", "record_date", "indicator_code LIKE 'LP.%'"),
            ("NY Fed GSCPI", "dwh.fact_indicators", "record_date", "indicator_code = 'GSCPI'"),
            ("DataCo orders", "dwh.train_dataco_shipments", "order_date::date", "1=1"),
            ("Olist orders", "dwh.train_olist_deliveries", "purchase_ts::date", "1=1"),
        ]
        print(f"{'source':<24}{'rows':>10}  {'first':<12}{'last':<12}{'gap vs ERP end'}")
        for name, tbl, col, where in cov:
            n, lo, hi = c.execute(text(
                f"SELECT count(*), min({col}), max({col}) FROM {tbl} WHERE {where}")).one()
            gap = f"{(erp_end - hi).days} days stale" if name.split()[0] in (
                "weather", "PortWatch", "World", "NY") and hi else "training data"
            print(f"{name:<24}{n:>10,}  {hi and lo!s:<12}{hi!s:<12}{gap}")

        print("\n== supplier / warehouse -> nearest weather point (km) ==")
        r = c.execute(text(
            "SELECT entity_type, count(*), round(avg(distance_km)::numeric), "
            "round(max(distance_km)::numeric), count(*) FILTER (WHERE distance_km > 1500) "
            "FROM dwh.dim_location_link GROUP BY 1 ORDER BY 1")).all()
        for e in r:
            print(f"{e[0]:<10}{e[1]:>4} linked   avg {e[2]} km   max {e[3]} km   >1500 km: {e[4]}")

        print("\n== risk signals available for the demo window ==")
        sev = c.execute(text(
            "SELECT count(*) FILTER (WHERE severe_weather_flag), count(*) "
            "FROM dwh.fact_weather_daily WHERE record_date >= date '2025-05-01'")).one()
        print(f"severe-weather days (2025-05 on): {sev[0]} of {sev[1]} location-days")
        for r in c.execute(text("""
            SELECT d.name, round(avg(a.pct_vs_baseline)::numeric,1), round(min(a.pct_vs_baseline)::numeric,1)
            FROM dwh.fact_port_activity a JOIN dwh.dim_port_chokepoint d USING (port_or_chokepoint_id)
            WHERE d.name IN ('Suez Canal','Bab el-Mandeb Strait','Panama Canal','Malacca Strait')
              AND a.record_date >= date '2025-05-01' GROUP BY 1 ORDER BY 1""")):
            print(f"{r[0]:<24}avg {r[1]:>6}% vs baseline   worst {r[2]:>6}%")


if __name__ == "__main__":
    main()
