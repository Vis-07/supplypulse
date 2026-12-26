"""Order analytics and missing demand shares must preserve physical quantities."""
from types import SimpleNamespace

import numpy as np
import pandas as pd
from sqlalchemy import text

from supplypulse.api import main
from supplypulse.api.overview import delivery_kpis
from supplypulse.db import get_engine
from supplypulse.risk.scenarios import ScenarioData


def test_missing_share_preserves_total_demand():
    index = pd.MultiIndex.from_product([["C"], ["W1", "W2"]])
    sd = SimpleNamespace(inv=pd.DataFrame({"avg_daily_usage": [4, 6]}, index=index),
                         fc={"C": np.array([10.0])}, share=pd.Series([1.0, np.nan], index=index))
    assert [ScenarioData.demand_curve(sd, "C", wid, 1)[0] for wid in ("W1", "W2")] == [4, 6]


def test_overview_counts_split_orders_once_and_ignores_future_lots(db_ready):
    with get_engine().connect() as conn:
        conn.execute(text("""CREATE TEMP TABLE check_orders AS
            SELECT * FROM (VALUES ('A',100,100,'W1'),('B',100,50,'W1'),('C',100,100,'W2'))
            AS o(order_id,qty_ordered,qty_received,warehouse_id)"""))
        conn.execute(text("""CREATE TEMP TABLE check_lots AS
            SELECT order_id,qty_received,current_date+offset_days AS actual_arrival,current_date-3 AS promised_arrival
            FROM (VALUES ('A',40,-4),('A',60,-2),('B',50,-3),('C',30,-3),('C',70,1))
            AS s(order_id,qty_received,offset_days)"""))

        def query(sql, **params):
            sql = sql.replace("dwh.fact_orders", "check_orders").replace("dwh.fact_shipments", "check_lots")
            return pd.read_sql(text(sql), conn, params=params)

        today = conn.scalar(text("SELECT current_date"))
        assert tuple(delivery_kpis(query, today, "W1")) == (50.0, 75.0)
        assert tuple(delivery_kpis(query, today, "W2")) == (0.0, 30.0)
        assert tuple(delivery_kpis(query, today, None)) == (33.3, 60.0)


def test_split_order_receipts_sum_once(monkeypatch, db_ready):
    with get_engine().connect() as conn:
        conn.execute(text("CREATE TEMP TABLE test_orders AS SELECT 'PO' AS order_id,'S' AS supplier_id,'C' AS component_id,100 AS qty_ordered,100 AS qty_received,10 AS unit_price"))
        conn.execute(text("CREATE TEMP TABLE test_lots AS SELECT 'PO' AS order_id, CURRENT_DATE AS actual_arrival, 0 AS delay_days, unnest(ARRAY[40,60]) AS qty_received"))
        def query(sql, **params):
            sql = sql.replace("dwh.fact_orders", "test_orders").replace("dwh.fact_shipments", "test_lots")
            sql = sql.replace("(SELECT max(date) FROM dwh.fact_inventory_daily)", "CURRENT_DATE")
            sql = sql.replace("dwh.dim_component", "(SELECT 'C' AS component_id,'parts' AS category)")
            return pd.read_sql(text(sql), conn, params=params)
        monkeypatch.setattr(main, "q", query)
        result = main.orders_analytics(months=1)
        assert result["monthly"][0]["orders"] == 1
        assert result["monthly"][0]["spend"] == result["spend_by_category"][0]["spend"] == 1000
