"""Comprehensive integration tests for operational ERP ingestion, database persistence,
lineage tracking, master data attributes, carrier fallbacks, and Pydantic validation.
"""

import datetime as dt
import uuid
from unittest.mock import patch

import pandas as pd
import pytest

from supplypulse.ingestion.erp_loader import (
    ERPLoader,
    ingest_pending_erp,
)


class MockCursor:
    def __init__(self, fetch_data=None):
        self.executed_queries = []
        self.executed_params = []
        self.fetch_data = fetch_data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

    def execute(self, query, params=None):
        self.executed_queries.append(query)
        self.executed_params.append(params)

    def fetchall(self):
        if self.fetch_data is not None:
            return self.fetch_data
        # If query is a SELECT for dimension IDs, return the query's IDs so reference checks pass by default
        if self.executed_queries and "SELECT" in self.executed_queries[-1]:
            last_params = self.executed_params[-1]
            if last_params and isinstance(last_params, (tuple, list)) and len(last_params) > 0:
                first_param = last_params[0]
                if isinstance(first_param, (list, tuple, set)):
                    return [(x,) for x in first_param]
        return []

    def fetchone(self):
        if self.fetch_data is not None and len(self.fetch_data) > 0:
            return self.fetch_data[0]
        return None


class MockConnection:
    def __init__(self, fetch_data=None):
        self.cursor_obj = MockCursor(fetch_data=fetch_data)
        self.committed = False
        self.closed = False

    def cursor(self):
        return self.cursor_obj

    def commit(self):
        self.committed = True

    def close(self):
        self.closed = True


# =============================================================================
# 1. Test Master Data & Lineage Persistence across all 5 entities
# =============================================================================

def test_supplier_persistence_with_all_attributes_and_lineage():
    """Verify that supplier master data persists region, lat, lon, payment_terms_days,
    backup_supplier_id, source, and batch_id in both columns and ON CONFLICT update.
    """
    mock_conn = MockConnection()
    loader = ERPLoader(source_system="sap_s4hana")

    df = pd.DataFrame([{
        "supplier_id": "SUP_TEST_01",
        "supplier_name": "Precision Dynamics India",
        "country_iso3": "IND",
        "region": "South Asia",
        "lat": 19.0760,
        "lon": 72.8777,
        "tier": 1,
        "category": "Electronics",
        "payment_terms_days": 60,
        "financial_health_score": 85.5,
        "backup_supplier_id": "SUP_BACKUP_02",
    }])

    with patch("supplypulse.ingestion.erp_loader.get_connection", return_value=mock_conn):
        clean_df, res = loader.ingest_records("suppliers", df, upsert_to_db=True)

    assert res.valid_count == 1
    assert res.rejected_count == 0
    assert mock_conn.committed is True

    # Inspect executed SQL
    queries = mock_conn.cursor_obj.executed_queries
    params = mock_conn.cursor_obj.executed_params
    assert len(queries) == 1
    sql = queries[0]

    assert "INSERT INTO dwh.dim_supplier" in sql
    assert "region" in sql and "lat" in sql and "lon" in sql
    assert "payment_terms_days" in sql and "backup_supplier_id" in sql
    assert "source" in sql and "batch_id" in sql
    assert "ON CONFLICT (supplier_id) DO UPDATE SET" in sql
    assert "region = EXCLUDED.region" in sql
    assert "source = EXCLUDED.source" in sql
    assert "batch_id = EXCLUDED.batch_id" in sql

    p = params[0]
    assert p[0] == "SUP_TEST_01"
    assert p[1] == "Precision Dynamics India"
    assert p[2] == "IND"
    assert p[3] == "South Asia"
    assert p[4] == 19.0760
    assert p[5] == 72.8777
    assert p[6] == 1
    assert p[7] == "Electronics"
    assert p[8] == 60
    assert p[9] == 85.5
    assert p[10] == "SUP_BACKUP_02"
    assert p[11] == "sap_s4hana"
    assert p[12] == loader.batch_id


def test_order_persistence_with_lineage():
    """Verify orders persist source and batch_id in fact_orders."""
    mock_conn = MockConnection()
    loader = ERPLoader(source_system="oracle_ebs")

    df = pd.DataFrame([{
        "order_id": "PO_88001",
        "supplier_id": "SUP_01",
        "component_id": "CMP_100",
        "warehouse_id": "WH_01",
        "po_date": "2026-10-01",
        "promised_date": "2026-10-20",
        "qty_ordered": 1000,
        "unit_price": 25.50,
        "qty_received": 0,
        "status": "placed",
    }])

    with patch("supplypulse.ingestion.erp_loader.get_connection", return_value=mock_conn):
        clean_df, res = loader.ingest_records("orders", df, upsert_to_db=True)

    assert res.valid_count == 1
    queries = mock_conn.cursor_obj.executed_queries
    params = mock_conn.cursor_obj.executed_params
    # First 3 queries may be reference validation checks, last query is the insert
    insert_queries = [q for q in queries if "INSERT INTO dwh.fact_orders" in q]
    assert len(insert_queries) == 1
    sql = insert_queries[0]

    assert "source" in sql and "batch_id" in sql
    assert "source = EXCLUDED.source" in sql
    assert "batch_id = EXCLUDED.batch_id" in sql

    insert_idx = queries.index(sql)
    p = params[insert_idx]
    assert p[0] == "PO_88001"
    assert p[10] == "oracle_ebs"
    assert p[11] == loader.batch_id


def test_shipment_persistence_with_carrier_fallback_and_lineage():
    """Verify shipments fallback missing carrier_id to 'CARRIER_GEN' and persist lineage."""
    mock_conn = MockConnection()
    loader = ERPLoader(source_system="tms_logistics")

    df = pd.DataFrame([{
        "shipment_id": "SH_9901",
        "order_id": "PO_88001",
        "carrier_id": None,  # Missing carrier must default to CARRIER_GEN
        "mode": "ocean",
        "origin_port": "INBOM",
        "destination_port": "USLAX",
        "ship_date": "2026-10-05",
        "promised_arrival": "2026-10-28",
        "actual_arrival": None,
        "delay_days": None,
        "status": "in_transit",
    }])

    with patch("supplypulse.ingestion.erp_loader.get_connection", return_value=mock_conn):
        clean_df, res = loader.ingest_records("shipments", df, upsert_to_db=True)

    assert res.valid_count == 1
    queries = mock_conn.cursor_obj.executed_queries
    params = mock_conn.cursor_obj.executed_params
    insert_queries = [q for q in queries if "INSERT INTO dwh.fact_shipments" in q]
    assert len(insert_queries) == 1
    sql = insert_queries[0]

    assert "source" in sql and "batch_id" in sql
    assert "source = EXCLUDED.source" in sql
    assert "batch_id = EXCLUDED.batch_id" in sql

    insert_idx = queries.index(sql)
    p = params[insert_idx]
    assert sql.count("%s") == len(p)
    assert p[0] == "SH_9901"
    assert p[2] == "CARRIER_GEN"  # Fallback verified!
    assert p[11] == "tms_logistics"
    assert p[12] == loader.batch_id


def test_inventory_persistence_with_lineage():
    """Verify inventory daily records persist source and batch_id."""
    mock_conn = MockConnection()
    loader = ERPLoader(source_system="wms_inventory")

    df = pd.DataFrame([{
        "date": "2026-10-15",
        "warehouse_id": "WH_01",
        "component_id": "CMP_100",
        "on_hand": 540,
        "on_order": 1000,
        "safety_stock": 200,
        "reorder_point": 400,
        "avg_daily_usage": 35.5,
    }])

    with patch("supplypulse.ingestion.erp_loader.get_connection", return_value=mock_conn):
        clean_df, res = loader.ingest_records("inventory", df, upsert_to_db=True)

    assert res.valid_count == 1
    queries = mock_conn.cursor_obj.executed_queries
    params = mock_conn.cursor_obj.executed_params
    insert_queries = [q for q in queries if "INSERT INTO dwh.fact_inventory_daily" in q]
    assert len(insert_queries) == 1
    sql = insert_queries[0]

    assert "INSERT INTO dwh.fact_inventory_daily" in sql
    assert "source" in sql and "batch_id" in sql
    assert "source = EXCLUDED.source" in sql
    assert "batch_id = EXCLUDED.batch_id" in sql

    insert_idx = queries.index(sql)
    p = params[insert_idx]
    assert p[0] == dt.date(2026, 10, 15)
    assert p[1] == "WH_01"
    assert p[2] == "CMP_100"
    assert p[3] == 540
    assert p[7] == 35.5
    assert p[8] == "wms_inventory"
    assert p[9] == loader.batch_id


def test_minimal_inventory_import_uses_declared_on_order_default():
    row = dict(date="2026-10-30", warehouse_id="W01", component_id="C246", on_hand=12, safety_stock=8)
    frame, result = ERPLoader().ingest_records("inventory", [row], upsert_to_db=False)
    assert result.is_valid and frame.iloc[0].on_order == 0


def test_demand_persistence_with_lineage():
    """Verify demand daily records persist source and batch_id."""
    mock_conn = MockConnection()
    loader = ERPLoader(source_system="pos_demand")

    df = pd.DataFrame([{
        "date": "2026-10-15",
        "warehouse_id": "WH_01",
        "component_id": "CMP_100",
        "demand_qty": 42.0,
        "promo_flag": False,
    }])

    with patch("supplypulse.ingestion.erp_loader.get_connection", return_value=mock_conn):
        clean_df, res = loader.ingest_records("demand", df, upsert_to_db=True)

    assert res.valid_count == 1
    queries = mock_conn.cursor_obj.executed_queries
    params = mock_conn.cursor_obj.executed_params
    insert_queries = [q for q in queries if "INSERT INTO dwh.fact_demand_daily" in q]
    assert len(insert_queries) == 1
    sql = insert_queries[0]

    assert "INSERT INTO dwh.fact_demand_daily" in sql
    assert "source" in sql and "batch_id" in sql
    assert "source = EXCLUDED.source" in sql
    assert "batch_id = EXCLUDED.batch_id" in sql

    insert_idx = queries.index(sql)
    p = params[insert_idx]
    assert p[0] == dt.date(2026, 10, 15)
    assert p[1] == "WH_01"
    assert p[2] == "CMP_100"
    assert p[3] == 42.0
    assert p[4] is False
    assert p[5] == "pos_demand"
    assert p[6] == loader.batch_id


# =============================================================================
# 2. Test Pydantic Validation & Row Rejection
# =============================================================================

def test_pydantic_rejects_all_invalid_entity_rows():
    """Verify that row-level Pydantic model validation catches invalid data across all entities."""
    loader = ERPLoader(source_system="test_validator")

    # 1. Supplier: Invalid country ISO3 (must be 3 letters)
    sup_df = pd.DataFrame([{
        "supplier_id": "SUP_BAD",
        "supplier_name": "Bad Supplier",
        "country_iso3": "TOOLONGCOUNTRY",
    }])
    _, res_sup = loader.ingest_records("suppliers", sup_df, upsert_to_db=False)
    assert res_sup.rejected_count == 1
    assert res_sup.valid_count == 0

    # 2. Order: Negative quantity
    ord_df = pd.DataFrame([{
        "order_id": "PO_BAD",
        "supplier_id": "SUP_01",
        "component_id": "CMP_01",
        "warehouse_id": "WH_01",
        "po_date": "2026-10-01",
        "qty_ordered": -100,  # Negative!
        "unit_price": 50.0,
    }])
    _, res_ord = loader.ingest_records("orders", ord_df, upsert_to_db=False)
    assert res_ord.rejected_count == 1

    # 3. Shipment: Invalid mode
    ship_df = pd.DataFrame([{
        "shipment_id": "SH_BAD",
        "order_id": "PO_01",
        "mode": "teleportation",  # Not air/ocean/road/rail
        "ship_date": "2026-10-01",
    }])
    _, res_ship = loader.ingest_records("shipments", ship_df, upsert_to_db=False)
    assert res_ship.rejected_count == 1

    # 4. Inventory: Negative on_hand
    inv_df = pd.DataFrame([{
        "date": "2026-10-01",
        "warehouse_id": "WH_01",
        "component_id": "CMP_01",
        "on_hand": -50,  # Negative!
    }])
    _, res_inv = loader.ingest_records("inventory", inv_df, upsert_to_db=False)
    assert res_inv.rejected_count == 1

    # 5. Demand: Negative demand
    dem_df = pd.DataFrame([{
        "date": "2026-10-01",
        "warehouse_id": "WH_01",
        "component_id": "CMP_01",
        "demand_qty": -10.0,  # Negative!
    }])
    _, res_dem = loader.ingest_records("demand", dem_df, upsert_to_db=False)
    assert res_dem.rejected_count == 1

    # 6. Supplier: Malformed financial_health_score ("unknown") and tier ("invalid") must be rejected
    sup_bad_val = pd.DataFrame([{
        "supplier_id": "SUP_MALFORMED",
        "supplier_name": "Malformed Supplier",
        "country_iso3": "IND",
        "financial_health_score": "unknown",  # Non-numeric string must NOT be silently replaced with 80.0
    }])
    _, res_sup_bad = loader.ingest_records("suppliers", sup_bad_val, upsert_to_db=False)
    assert res_sup_bad.rejected_count == 1
    assert any("financial_health_score" in err for err in res_sup_bad.errors)

    sup_bad_tier = pd.DataFrame([{
        "supplier_id": "SUP_BAD_TIER",
        "supplier_name": "Bad Tier Supplier",
        "country_iso3": "IND",
        "tier": "invalid_tier",  # Non-numeric string must NOT be silently replaced with 1
    }])
    _, res_sup_tier = loader.ingest_records("suppliers", sup_bad_tier, upsert_to_db=False)
    assert res_sup_tier.rejected_count == 1

    # 7. Inventory: Malformed supplied reorder_point ("invalid") must be rejected (not silently converted to None)
    inv_bad_reorder = pd.DataFrame([{
        "date": "2026-10-01",
        "warehouse_id": "WH_01",
        "component_id": "CMP_01",
        "on_hand": 100,
        "on_order": 0,
        "safety_stock": 50,
        "reorder_point": "invalid_reorder",  # Supplied invalid value!
    }])
    _, res_inv_reorder = loader.ingest_records("inventory", inv_bad_reorder, upsert_to_db=False)
    assert res_inv_reorder.rejected_count == 1
    assert any("reorder_point" in err for err in res_inv_reorder.errors)

    # 8. Inventory: Genuinely absent optional reorder_point (None or missing) is accepted
    inv_absent_reorder = pd.DataFrame([{
        "date": "2026-10-01",
        "warehouse_id": "WH_01",
        "component_id": "CMP_01",
        "on_hand": 100,
        "on_order": 0,
        "safety_stock": 50,
        "reorder_point": None,  # Genuinely absent optional field
    }])
    clean_inv, res_inv_absent = loader.ingest_records("inventory", inv_absent_reorder, upsert_to_db=False)
    assert res_inv_absent.valid_count == 1
    assert res_inv_absent.rejected_count == 0


# =============================================================================
# 3. Test Reference Dimension Validation
# =============================================================================

def test_reference_dimension_validation_for_orders():
    """Verify that foreign key reference checks flag unknown components or warehouses."""
    loader = ERPLoader()

    class FakeCursor:
        def __init__(self):
            self.last_query = ""

        def execute(self, query, params=None):
            self.last_query = query

        def fetchall(self):
            if "dim_supplier" in self.last_query:
                return [("SUP_01",)]
            elif "dim_component" in self.last_query:
                return [("CMP_VALID",)]
            elif "dim_warehouse" in self.last_query:
                return [("WH_VALID",)]
            return []

    fake_cur = FakeCursor()

    df = pd.DataFrame([
        {
            "order_id": "PO_GOOD",
            "supplier_id": "SUP_01",
            "component_id": "CMP_VALID",
            "warehouse_id": "WH_VALID",
            "po_date": dt.date(2026, 10, 1),
            "qty_ordered": 100,
            "unit_price": 10.0,
        },
        {
            "order_id": "PO_BAD_REF",
            "supplier_id": "SUP_UNKNOWN",
            "component_id": "CMP_UNKNOWN",
            "warehouse_id": "WH_UNKNOWN",
            "po_date": dt.date(2026, 10, 1),
            "qty_ordered": 100,
            "unit_price": 10.0,
        }
    ])

    warnings = loader._validate_reference_dimensions(fake_cur, "orders", df)
    assert len(warnings) == 3
    assert any("SUP_UNKNOWN" in w for w in warnings)
    assert any("CMP_UNKNOWN" in w for w in warnings)
    assert any("WH_UNKNOWN" in w for w in warnings)


# =============================================================================
# 4. Test Automated Scheduled Ingestion Helper (ingest_pending_erp)
# =============================================================================

def test_ingest_pending_erp_end_to_end(tmp_path):
    """Test ingest_pending_erp processing CSV drops from a pending directory."""
    erp_dir = tmp_path / "pending_erp"
    erp_dir.mkdir()

    # Create 5 test CSV files matching targets with all required fields
    (erp_dir / "daily_suppliers.csv").write_text(
        "supplier_id,supplier_name,country_iso3,tier\n"
        "SUP_101,Test Global,DEU,1\n",
        encoding="utf-8"
    )
    (erp_dir / "daily_orders.csv").write_text(
        "order_id,supplier_id,component_id,warehouse_id,po_date,promised_date,qty_ordered,unit_price\n"
        "PO_202,SUP_101,C10,WH1,2026-10-01,2026-10-15,500,20.0\n",
        encoding="utf-8"
    )
    (erp_dir / "daily_shipments.csv").write_text(
        "shipment_id,order_id,mode,ship_date,promised_arrival\n"
        "SH_303,PO_202,air,2026-10-02,2026-10-08\n",
        encoding="utf-8"
    )
    (erp_dir / "daily_inventory.csv").write_text(
        "date,warehouse_id,component_id,on_hand,on_order,safety_stock\n"
        "2026-10-02,WH1,C10,300,500,100\n",
        encoding="utf-8"
    )
    (erp_dir / "daily_demand.csv").write_text(
        "date,warehouse_id,component_id,demand_qty\n"
        "2026-10-02,WH1,C10,50.0\n",
        encoding="utf-8"
    )

    mock_conn = MockConnection()
    with patch("supplypulse.ingestion.erp_loader.get_connection", return_value=mock_conn):
        res = ingest_pending_erp(
            erp_dir=erp_dir,
            source_system="airflow_production",
            raise_on_db_error=True
        )

    assert len(res) == 5
    assert all(r["status"] == "SUCCESS" for r in res.values())
    for _fname, info in res.items():
        assert info["valid"] == 1
        assert info["rejected"] == 0
        assert info["upserted"] == 1


def test_erp_ingestion_failure_records_registry_and_propagates_exit_1(tmp_path, db_ready):
    """Verify that a database upsert failure records 'FAILED' status in dwh.erp_ingestion_registry and pipeline halts."""
    import sys
    from unittest.mock import patch

    from supplypulse.ingestion.erp_loader import ingest_pending_erp
    from supplypulse.pipeline import main, run

    erp_dir = tmp_path / "pending_erp"
    erp_dir.mkdir()
    (erp_dir / "daily_orders.csv").write_text(
        "order_id,supplier_id,component_id,warehouse_id,po_date,promised_date,qty_ordered,unit_price\n"
        "PO_FAIL,SUP_101,C10,WH1,2026-10-01,2026-10-15,500,20.0\n",
        encoding="utf-8"
    )

    registry_calls = []

    def mock_record_registry(file_name, file_checksum, entity_type, source_system, batch_id, row_count, valid_count, rejected_count, status, error_message):
        registry_calls.append({
            "file_name": file_name,
            "status": status,
            "error_message": error_message,
            "entity_type": entity_type,
        })
        return True

    # 1. Verify that database failure during ingest_csv records FAILED status in registry
    with patch("supplypulse.ingestion.erp_loader.ERPLoader.ingest_csv", side_effect=RuntimeError("Simulated DB Disk Full")):
        with patch("supplypulse.ingestion.erp_loader._record_registry_entry", side_effect=mock_record_registry):
            with pytest.raises(RuntimeError) as exc_info:
                ingest_pending_erp(erp_dir=erp_dir, raise_on_db_error=True)
            assert "Simulated DB Disk Full" in str(exc_info.value)

    assert len(registry_calls) == 1
    assert registry_calls[0]["file_name"] == "daily_orders.csv"
    assert registry_calls[0]["status"] == "FAILED"
    assert "Simulated DB Disk Full" in registry_calls[0]["error_message"]

    # 2. Verify non-raising mode returns FAILED status in result dictionary
    with patch("supplypulse.ingestion.erp_loader.ERPLoader.ingest_csv", side_effect=RuntimeError("Simulated DB Write Error")):
        with patch("supplypulse.ingestion.erp_loader._record_registry_entry", side_effect=mock_record_registry):
            res = ingest_pending_erp(erp_dir=erp_dir, raise_on_db_error=False)
            assert res["daily_orders.csv"]["status"] == "FAILED"

    # 3. Pipeline run on failing or missing step returns status="failed"
    res = run(steps=["invalid_step_name"])
    assert res.get("status") == "failed"

    # 4. Main() raises SystemExit(1) on failure dict
    original_argv = sys.argv
    try:
        sys.argv = ["pipeline", "run", "--steps", "invalid_step_name"]
        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == 1
    finally:
        sys.argv = original_argv


def test_nullable_reorder_point_database_upsert(db_ready):
    """Verify that inventory records with nullable reorder_point can be directly upserted into PostgreSQL without TypeError."""
    from supplypulse.db import get_connection
    from supplypulse.ingestion.erp_loader import ERPLoader

    # Ensure warehouse and component exist for foreign keys
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO dwh.dim_warehouse (warehouse_id, warehouse_name, country_iso3)
                VALUES ('WH_TEST_REORDER', 'Test WH', 'USA')
                ON CONFLICT (warehouse_id) DO NOTHING;
                INSERT INTO dwh.dim_component (component_id, component_name, category, criticality, unit_cost)
                VALUES ('COMP_TEST_REORDER', 'Test Component', 'Electronics', 'A', 50.0)
                ON CONFLICT (component_id) DO NOTHING;
            """)
        conn.commit()
    finally:
        conn.close()

    loader = ERPLoader(source_system="test_reorder_null", raise_on_db_error=True)
    records = [{
        "date": "2026-11-05",
        "warehouse_id": "WH_TEST_REORDER",
        "component_id": "COMP_TEST_REORDER",
        "on_hand": 150,
        "on_order": 20,
        "safety_stock": 50,
        "reorder_point": None,  # Genuinely absent optional reorder point
        "avg_daily_usage": 10.5,
    }]

    clean_df, result = loader.ingest_records("inventory", records, upsert_to_db=True)
    assert result.is_valid is True
    assert result.upserted_count == 1
    assert result.failed_db_writes == 0

    # Verify directly in PostgreSQL that reorder_point is NULL and ingested_at is populated
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT on_hand, reorder_point, ingested_at
                FROM dwh.fact_inventory_daily
                WHERE warehouse_id = 'WH_TEST_REORDER' AND component_id = 'COMP_TEST_REORDER'
            """)
            row = cur.fetchone()
            assert row is not None
            assert row[0] == 150
            assert row[1] is None  # Must be NULL in database, not 0 and not failed
            assert row[2] is not None  # ingested_at timestamp must be populated
    finally:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM dwh.fact_inventory_daily WHERE warehouse_id = 'WH_TEST_REORDER' AND component_id = 'COMP_TEST_REORDER'"
                )
                cur.execute("DELETE FROM dwh.dim_warehouse WHERE warehouse_id = 'WH_TEST_REORDER'")
                cur.execute("DELETE FROM dwh.dim_component WHERE component_id = 'COMP_TEST_REORDER'")
            conn.commit()
        finally:
            conn.close()


def test_partial_validation_failure_retains_registry_counts(tmp_path, db_ready):
    """Verify that when an ERP batch fails validation, the registry retains exact incoming, valid, and rejected counts."""
    from supplypulse.db import get_connection
    erp_dir = tmp_path / "pending_erp_rejects"
    erp_dir.mkdir()

    uid = uuid.uuid4().hex[:6]
    # CSV with 2 valid suppliers and 2 invalid suppliers (invalid latitude/longitude)
    csv_content = (
        "supplier_id,supplier_name,country_iso3,tier,lat,lon\n"
        f"SUP_VAL_1_{uid},Valid One,DEU,1,20.0,70.0\n"
        f"SUP_VAL_2_{uid},Valid Two,FRA,2,21.0,71.0\n"
        f"SUP_INV_1_{uid},Bad Latitude,USA,1,999.0,70.0\n"
        f"SUP_INV_2_{uid},Bad Longitude,USA,1,20.0,999.0\n"
    )
    test_csv = erp_dir / "daily_suppliers.csv"
    test_csv.write_text(csv_content, encoding="utf-8")

    src_sys = f"test_reject_stats_{uid}"
    # Ingesting with raise_on_db_error=True must raise RuntimeError due to validation rejects
    with pytest.raises(RuntimeError, match="ERP ingestion failed"):
        ingest_pending_erp(
            entity_types=["suppliers"],
            erp_dir=erp_dir,
            source_system=src_sys,
            raise_on_db_error=True,
        )

    # Verify directly from PostgreSQL that row_count, valid_count, and rejected_count were NOT zeroed out
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT row_count, valid_count, rejected_count, status
                FROM dwh.erp_ingestion_registry
                WHERE source_system = %s AND entity_type = 'suppliers'
                ORDER BY ingested_at DESC LIMIT 1
            """, (src_sys,))
            row = cur.fetchone()
            assert row is not None
            assert row[0] == 4  # total received
            assert row[1] == 2  # valid count
            assert row[2] == 2  # rejected count
            assert row[3] == "FAILED"
    finally:
        conn.close()


def test_migration_backfill_entity_type_isolation(db_ready):
    """Verify that migration backfill groups by batch_id and strictly filters by entity_type across all 5 operational tables."""
    from supplypulse.db import get_connection
    shared_batch = f"shared_batch_{uuid.uuid4().hex[:8]}"
    ts_suppliers = dt.datetime(2026, 1, 10, 10, 0, 0, tzinfo=dt.timezone.utc)
    ts_orders = dt.datetime(2026, 1, 12, 11, 0, 0, tzinfo=dt.timezone.utc)
    ts_shipments = dt.datetime(2026, 1, 14, 12, 0, 0, tzinfo=dt.timezone.utc)
    ts_inventory = dt.datetime(2026, 1, 16, 13, 0, 0, tzinfo=dt.timezone.utc)
    ts_demand = dt.datetime(2026, 1, 18, 14, 0, 0, tzinfo=dt.timezone.utc)

    sup_id = f"SUP_ISO_{shared_batch}"
    ord_id = f"ORD_ISO_{shared_batch}"
    shp_id = f"SHP_ISO_{shared_batch}"
    wh_id = f"WH_ISO_{shared_batch}"
    cmp_id = f"CMP_ISO_{shared_batch}"

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            # 1. Seed registry with all 5 entity types sharing the exact same batch_id but distinct timestamps
            cur.execute("""
                INSERT INTO dwh.erp_ingestion_registry (
                    file_name, file_checksum, entity_type, source_system, batch_id,
                    row_count, valid_count, rejected_count, status, ingested_at
                ) VALUES
                ('batch_suppliers.csv', %s, 'suppliers', 'test_backfill', %s, 1, 1, 0, 'SUCCESS', %s),
                ('batch_orders.csv', %s, 'orders', 'test_backfill', %s, 1, 1, 0, 'SUCCESS', %s),
                ('batch_shipments.csv', %s, 'shipments', 'test_backfill', %s, 1, 1, 0, 'SUCCESS', %s),
                ('batch_inventory.csv', %s, 'inventory', 'test_backfill', %s, 1, 1, 0, 'SUCCESS', %s),
                ('batch_demand.csv', %s, 'demand', 'test_backfill', %s, 1, 1, 0, 'SUCCESS', %s)
                ON CONFLICT (file_checksum) DO NOTHING;
            """, (
                f"chk_sup_{shared_batch}", shared_batch, ts_suppliers,
                f"chk_ord_{shared_batch}", shared_batch, ts_orders,
                f"chk_shp_{shared_batch}", shared_batch, ts_shipments,
                f"chk_inv_{shared_batch}", shared_batch, ts_inventory,
                f"chk_dem_{shared_batch}", shared_batch, ts_demand,
            ))

            # 2. Seed dimension master records
            cur.execute("""
                INSERT INTO dwh.dim_component (component_id, component_name, category, criticality, unit_cost)
                VALUES (%s, 'Component Isolation', 'Mechanical', 'A', 25.0)
                ON CONFLICT (component_id) DO NOTHING;
                INSERT INTO dwh.dim_warehouse (warehouse_id, warehouse_name, country_iso3)
                VALUES (%s, 'Warehouse Isolation', 'IND')
                ON CONFLICT (warehouse_id) DO NOTHING;
            """, (cmp_id, wh_id))

            # 3. Seed records across all 5 operational tables with NULL ingested_at and shared batch_id
            cur.execute("""
                INSERT INTO dwh.dim_supplier (supplier_id, supplier_name, country_iso3, tier, batch_id, ingested_at)
                VALUES (%s, 'Supplier Isolation', 'IND', 1, %s, NULL)
                ON CONFLICT (supplier_id) DO UPDATE SET batch_id = EXCLUDED.batch_id, ingested_at = NULL;

                INSERT INTO dwh.fact_orders (order_id, supplier_id, component_id, warehouse_id, po_date, qty_ordered, unit_price, batch_id, ingested_at)
                VALUES (%s, %s, %s, %s, '2026-01-01', 100, 25.0, %s, NULL)
                ON CONFLICT (order_id) DO UPDATE SET batch_id = EXCLUDED.batch_id, ingested_at = NULL;

                INSERT INTO dwh.fact_shipments (shipment_id, order_id, ship_date, promised_arrival, batch_id, ingested_at)
                VALUES (%s, %s, '2026-01-02', '2026-01-08', %s, NULL)
                ON CONFLICT (shipment_id) DO UPDATE SET batch_id = EXCLUDED.batch_id, ingested_at = NULL;

                INSERT INTO dwh.fact_inventory_daily (date, warehouse_id, component_id, on_hand, on_order, safety_stock, avg_daily_usage, batch_id, ingested_at)
                VALUES ('2026-01-03', %s, %s, 100, 50, 20, 5.0, %s, NULL)
                ON CONFLICT (date, warehouse_id, component_id) DO UPDATE SET batch_id = EXCLUDED.batch_id, ingested_at = NULL;

                INSERT INTO dwh.fact_demand_daily (date, warehouse_id, component_id, demand_qty, promo_flag, batch_id, ingested_at)
                VALUES ('2026-01-03', %s, %s, 15.0, FALSE, %s, NULL)
                ON CONFLICT (date, warehouse_id, component_id) DO UPDATE SET batch_id = EXCLUDED.batch_id, ingested_at = NULL;
            """, (
                sup_id, shared_batch,
                ord_id, sup_id, cmp_id, wh_id, shared_batch,
                shp_id, ord_id, shared_batch,
                wh_id, cmp_id, shared_batch,
                wh_id, cmp_id, shared_batch,
            ))

            # 4. Execute all 5 entity-filtered grouped backfill queries from Migration 005
            cur.execute("""
                UPDATE dwh.dim_supplier s
                SET ingested_at = sub.max_ingested_at
                FROM (
                    SELECT batch_id, max(ingested_at) AS max_ingested_at
                    FROM dwh.erp_ingestion_registry
                    WHERE entity_type = 'suppliers' AND status = 'SUCCESS'
                    GROUP BY batch_id
                ) sub
                WHERE s.batch_id = sub.batch_id AND s.ingested_at IS NULL AND s.supplier_id = %s;

                UPDATE dwh.fact_orders o
                SET ingested_at = sub.max_ingested_at
                FROM (
                    SELECT batch_id, max(ingested_at) AS max_ingested_at
                    FROM dwh.erp_ingestion_registry
                    WHERE entity_type = 'orders' AND status = 'SUCCESS'
                    GROUP BY batch_id
                ) sub
                WHERE o.batch_id = sub.batch_id AND o.ingested_at IS NULL AND o.order_id = %s;

                UPDATE dwh.fact_shipments sh
                SET ingested_at = sub.max_ingested_at
                FROM (
                    SELECT batch_id, max(ingested_at) AS max_ingested_at
                    FROM dwh.erp_ingestion_registry
                    WHERE entity_type = 'shipments' AND status = 'SUCCESS'
                    GROUP BY batch_id
                ) sub
                WHERE sh.batch_id = sub.batch_id AND sh.ingested_at IS NULL AND sh.shipment_id = %s;

                UPDATE dwh.fact_inventory_daily i
                SET ingested_at = sub.max_ingested_at
                FROM (
                    SELECT batch_id, max(ingested_at) AS max_ingested_at
                    FROM dwh.erp_ingestion_registry
                    WHERE entity_type = 'inventory' AND status = 'SUCCESS'
                    GROUP BY batch_id
                ) sub
                WHERE i.batch_id = sub.batch_id AND i.ingested_at IS NULL AND i.warehouse_id = %s AND i.component_id = %s;

                UPDATE dwh.fact_demand_daily d
                SET ingested_at = sub.max_ingested_at
                FROM (
                    SELECT batch_id, max(ingested_at) AS max_ingested_at
                    FROM dwh.erp_ingestion_registry
                    WHERE entity_type = 'demand' AND status = 'SUCCESS'
                    GROUP BY batch_id
                ) sub
                WHERE d.batch_id = sub.batch_id AND d.ingested_at IS NULL AND d.warehouse_id = %s AND d.component_id = %s;
            """, (sup_id, ord_id, shp_id, wh_id, cmp_id, wh_id, cmp_id))

            # 5. Verify that each entity received ONLY its own entity-specific timestamp
            cur.execute("SELECT ingested_at FROM dwh.dim_supplier WHERE supplier_id = %s", (sup_id,))
            assert cur.fetchone()[0] == ts_suppliers

            cur.execute("SELECT ingested_at FROM dwh.fact_orders WHERE order_id = %s", (ord_id,))
            assert cur.fetchone()[0] == ts_orders

            cur.execute("SELECT ingested_at FROM dwh.fact_shipments WHERE shipment_id = %s", (shp_id,))
            assert cur.fetchone()[0] == ts_shipments

            cur.execute("SELECT ingested_at FROM dwh.fact_inventory_daily WHERE warehouse_id = %s AND component_id = %s", (wh_id, cmp_id))
            assert cur.fetchone()[0] == ts_inventory

            cur.execute("SELECT ingested_at FROM dwh.fact_demand_daily WHERE warehouse_id = %s AND component_id = %s", (wh_id, cmp_id))
            assert cur.fetchone()[0] == ts_demand

        conn.commit()
    finally:
        conn.close()


def test_csv_ingestion_cross_entity_checksum_isolation(tmp_path, db_ready):
    """Verify that identical CSV bytes submitted under different entity types produce distinct checksums and do not cross-block."""
    from supplypulse.db import get_connection
    from supplypulse.ingestion.erp_loader import compute_entity_checksum, ingest_pending_erp

    # Seed required reference dimensions so order insertion succeeds
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO dwh.dim_component (component_id, component_name, category, criticality, unit_cost)
                VALUES ('CMP_TEST_CSV', 'CSV Test Component', 'Electronics', 'A', 15.0)
                ON CONFLICT (component_id) DO NOTHING;
                INSERT INTO dwh.dim_warehouse (warehouse_id, warehouse_name, country_iso3)
                VALUES ('WH_TEST_CSV', 'CSV Test Warehouse', 'IND')
                ON CONFLICT (warehouse_id) DO NOTHING;
            """)
        conn.commit()
    finally:
        conn.close()

    uid = uuid.uuid4().hex[:6]
    erp_dir = tmp_path / f"pending_csv_{uid}"
    erp_dir.mkdir()

    # Exact same CSV content valid for both SupplierEntity and OrderEntity
    identical_content = (
        "supplier_id,supplier_name,country_iso3,order_id,component_id,warehouse_id,po_date,qty_ordered,unit_price\n"
        f"SUP_CSV_{uid},Dual CSV Supplier,IND,ORD_CSV_{uid},CMP_TEST_CSV,WH_TEST_CSV,2026-11-01,25,15.0\n"
    )

    sup_csv = erp_dir / "daily_suppliers.csv"
    ord_csv = erp_dir / "daily_orders.csv"
    sup_csv.write_text(identical_content, encoding="utf-8")
    ord_csv.write_text(identical_content, encoding="utf-8")

    # 1. Assert compute_entity_checksum produces distinct hashes despite identical file content
    chk_sup = compute_entity_checksum(sup_csv, "suppliers")
    chk_ord = compute_entity_checksum(ord_csv, "orders")
    assert chk_sup != chk_ord

    src_sys = f"test_csv_iso_{uid}"

    # 2. Ingest suppliers -> SUCCESS
    res_sup_1 = ingest_pending_erp(
        entity_types=["suppliers"],
        erp_dir=erp_dir,
        source_system=src_sys,
        raise_on_db_error=True,
    )
    assert res_sup_1["daily_suppliers.csv"]["status"] == "SUCCESS"
    assert res_sup_1["daily_suppliers.csv"]["checksum"] == chk_sup

    # 3. Ingest suppliers again -> ALREADY_INGESTED
    res_sup_2 = ingest_pending_erp(
        entity_types=["suppliers"],
        erp_dir=erp_dir,
        source_system=src_sys,
        raise_on_db_error=True,
    )
    assert res_sup_2["daily_suppliers.csv"]["status"] == "ALREADY_INGESTED"
    assert res_sup_2["daily_suppliers.csv"]["checksum"] == chk_sup

    # 4. Ingest orders -> SUCCESS (NOT blocked by suppliers having identical CSV bytes)
    res_ord_1 = ingest_pending_erp(
        entity_types=["orders"],
        erp_dir=erp_dir,
        source_system=src_sys,
        raise_on_db_error=True,
    )
    assert res_ord_1["daily_orders.csv"]["status"] == "SUCCESS"
    assert res_ord_1["daily_orders.csv"]["checksum"] == chk_ord

    # 5. Ingest orders again -> ALREADY_INGESTED
    res_ord_2 = ingest_pending_erp(
        entity_types=["orders"],
        erp_dir=erp_dir,
        source_system=src_sys,
        raise_on_db_error=True,
    )
    assert res_ord_2["daily_orders.csv"]["status"] == "ALREADY_INGESTED"
    assert res_ord_2["daily_orders.csv"]["checksum"] == chk_ord

    # 6. Verify in registry that both entities exist with status SUCCESS and distinct checksums
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT entity_type, status, file_checksum
                FROM dwh.erp_ingestion_registry
                WHERE source_system = %s
                ORDER BY entity_type
            """, (src_sys,))
            rows = cur.fetchall()
            assert len(rows) == 2
            assert rows[0] == ("orders", "SUCCESS", chk_ord)
            assert rows[1] == ("suppliers", "SUCCESS", chk_sup)
    finally:
        conn.close()


def test_registry_retry_preserves_row_metrics_on_first_write_failure(tmp_path, db_ready):
    """Verify that if the first registry write encounters a temporary DB error and fails, the retry preserves original row metrics."""
    from unittest.mock import patch

    import supplypulse.ingestion.erp_loader as erp_mod
    from supplypulse.db import get_connection
    from supplypulse.ingestion.erp_loader import ingest_pending_erp

    uid = uuid.uuid4().hex[:6]
    erp_dir = tmp_path / f"pending_retry_{uid}"
    erp_dir.mkdir()

    # 3 total suppliers: 2 valid, 1 invalid (bad latitude)
    csv_content = (
        "supplier_id,supplier_name,country_iso3,tier,lat,lon\n"
        f"SUP_RETRY_1_{uid},Valid One,DEU,1,20.0,70.0\n"
        f"SUP_RETRY_2_{uid},Valid Two,FRA,2,21.0,71.0\n"
        f"SUP_RETRY_3_{uid},Bad Lat,USA,1,999.0,70.0\n"
    )
    sup_csv = erp_dir / "daily_suppliers.csv"
    sup_csv.write_text(csv_content, encoding="utf-8")

    src_sys = f"test_retry_preserve_{uid}"

    real_record = erp_mod._record_registry_entry
    call_count = 0

    def flaky_record(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            # Simulate temporary database error on initial registry write
            return False
        # Second registry write succeeds
        return real_record(*args, **kwargs)

    with patch("supplypulse.ingestion.erp_loader._record_registry_entry", side_effect=flaky_record):
        with pytest.raises(RuntimeError, match="Failed to record registry entry"):
            ingest_pending_erp(
                entity_types=["suppliers"],
                erp_dir=erp_dir,
                source_system=src_sys,
                raise_on_db_error=True,
            )

    # Verify directly from PostgreSQL that the fallback write preserved total_received, valid_count, and rejected_count
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT row_count, valid_count, rejected_count, status, error_message
                FROM dwh.erp_ingestion_registry
                WHERE source_system = %s AND entity_type = 'suppliers'
                ORDER BY ingested_at DESC LIMIT 1
            """, (src_sys,))
            row = cur.fetchone()
            assert row is not None
            assert row[0] == 3  # total_received preserved (NOT 0!)
            assert row[1] == 2  # valid_count preserved (NOT 0!)
            assert row[2] == 1  # rejected_count preserved (NOT 0!)
            assert row[3] == "FAILED"
            assert "Failed to record registry entry" in row[4]
    finally:
        conn.close()


def test_no_new_data_registry_audit_failure_raises(tmp_path):
    """Verify that if recording NO_NEW_DATA audit record fails, RuntimeError is propagated under raise_on_db_error."""
    from unittest.mock import patch

    from supplypulse.ingestion.erp_loader import ingest_pending_erp

    empty_dir = tmp_path / "empty_erp"
    empty_dir.mkdir()

    with patch("supplypulse.ingestion.erp_loader._record_registry_entry", return_value=False):
        with pytest.raises(RuntimeError, match="Failed to record NO_NEW_DATA audit entry"):
            ingest_pending_erp(
                erp_dir=empty_dir,
                source_system="test_audit_fail",
                raise_on_db_error=True,
            )
