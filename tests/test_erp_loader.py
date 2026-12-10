"""Unit tests for operational ERP ingestion, Pydantic schemas, and date consistency."""

import datetime as dt

import pandas as pd
import pytest

from supplypulse.ingestion.erp_loader import (
    DemandEntity,
    ERPLoader,
    IngestionResult,
    OrderEntity,
    ShipmentEntity,
    SupplierEntity,
    verify_pipeline_date_consistency,
)


def test_pydantic_schemas_validation():
    # 1. SupplierEntity
    sup = SupplierEntity(supplier_id="S099", supplier_name="Apex Global", country_iso3="ind")
    assert sup.country_iso3 == "IND"
    assert sup.financial_health_score == 80.0

    # 2. OrderEntity
    order = OrderEntity(
        order_id="PO999", supplier_id="S099", component_id="C101",
        warehouse_id="W01", po_date=dt.date(2026, 10, 1), qty_ordered=500, unit_price=45.0
    )
    assert order.qty_ordered == 500

    # 3. ShipmentEntity
    shipment = ShipmentEntity(
        shipment_id="SH999", order_id="PO999", mode="air",
        ship_date=dt.date(2026, 10, 2), promised_arrival=dt.date(2026, 10, 8)
    )
    assert shipment.mode == "air"

    # 4. DemandEntity
    demand = DemandEntity(
        date=dt.date(2026, 10, 15), warehouse_id="W01", component_id="C101", demand_qty=120.5
    )
    assert demand.demand_qty == 120.5


def test_validate_and_clean_suppliers_dedup():
    loader = ERPLoader(source_system="sap_feed")
    df = pd.DataFrame({
        "supplier_id": ["S001", "S002", "S001"],  # S001 is duplicated
        "supplier_name": ["Alpha Ltd", "Beta Corp", "Alpha Ltd Updated"],
        "country_iso3": ["IND", "VNM", "IND"],
        "tier": [1, 2, 1],
    })

    clean_df, result = loader.ingest_records("suppliers", df, upsert_to_db=False)

    assert isinstance(result, IngestionResult)
    assert result.total_received == 3
    assert result.valid_count == 2  # duplicate S001 dropped
    assert result.duplicate_count == 1
    assert result.rejected_count == 0
    assert "source_system" in clean_df.columns
    assert "ingested_at" in clean_df.columns
    assert clean_df["supplier_name"].tolist() == ["Beta Corp", "Alpha Ltd Updated"]


def test_demand_ingestion_and_cleaning():
    loader = ERPLoader(source_system="wms_feed")
    df = pd.DataFrame({
        "date": ["2026-10-01", "2026-10-01", "2026-10-01"],
        "warehouse_id": ["W01", "W01", "W02"],
        "component_id": ["C101", "C101", "C102"],  # First two are duplicate key (date, W01, C101)
        "demand_qty": [100.0, 150.0, 80.0],
    })

    clean_df, res = loader.ingest_records("demand", df, upsert_to_db=False)
    assert res.total_received == 3
    assert res.valid_count == 2
    assert res.duplicate_count == 1
    assert res.entity_type == "demand"
    assert clean_df[clean_df["component_id"] == "C101"]["demand_qty"].iloc[0] == 150.0


def test_shipment_column_canonical_mapping():
    loader = ERPLoader(source_system="tms_feed")
    df = pd.DataFrame({
        "shipment_id": ["SH001"],
        "order_id": ["PO001"],
        "shipped_date": ["2026-10-01"],  # Alias for ship_date
        "promised_arrival": ["2026-10-15"],
        "shipping_mode": ["air"],        # Alias for mode
    })

    clean_df, res = loader.ingest_records("shipments", df, upsert_to_db=False)
    assert res.valid_count == 1
    assert "ship_date" in clean_df.columns
    assert "mode" in clean_df.columns
    assert clean_df["mode"].iloc[0] == "air"
    assert clean_df["ship_date"].iloc[0] == dt.date(2026, 10, 1)


def test_order_column_canonical_mapping():
    loader = ERPLoader(source_system="sap_feed")
    df = pd.DataFrame({
        "order_id": ["PO001"],
        "supplier_id": ["S001"],
        "component_id": ["C101"],
        "warehouse_id": ["W01"],
        "po_date": ["2026-10-01"],
        "promised_delivery_date": ["2026-10-20"],  # Alias for promised_date
        "qty_ordered": [200],
        "unit_price": [50.0],
    })

    clean_df, res = loader.ingest_records("orders", df, upsert_to_db=False)
    assert res.valid_count == 1
    assert "promised_date" in clean_df.columns
    assert clean_df["promised_date"].iloc[0] == dt.date(2026, 10, 20)


def test_database_write_failure_propagation(monkeypatch):
    loader = ERPLoader(source_system="sap_feed", raise_on_db_error=True)
    df = pd.DataFrame({
        "supplier_id": ["S001"],
        "supplier_name": ["Alpha Ltd"],
        "country_iso3": ["IND"],
    })

    def mock_upsert_fail(*args, **kwargs):
        raise ConnectionRefusedError("PostgreSQL connection refused on port 5432")

    monkeypatch.setattr(loader, "_upsert_to_db", mock_upsert_fail)

    # When raise_on_db_error=True, database write errors must be fatal
    with pytest.raises(RuntimeError, match="Database write error"):
        loader.ingest_records("suppliers", df, upsert_to_db=True)

    # When raise_on_db_error=False, it records failed writes and marks is_valid=False
    loader_silent = ERPLoader(source_system="sap_feed", raise_on_db_error=False)
    monkeypatch.setattr(loader_silent, "_upsert_to_db", mock_upsert_fail)
    _, res = loader_silent.ingest_records("suppliers", df, upsert_to_db=True)
    assert res.failed_db_writes == 1
    assert res.is_valid is False
    assert len(res.errors) > 0


def test_verify_pipeline_date_consistency_pass():
    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            pass

        def execute(self, statement):
            class FakeResult:
                def scalar(self):
                    return "2026-10-31"
            return FakeResult()

    class FakeEngine:
        def connect(self):
            return FakeConnection()

    fake_engine = FakeEngine()
    report = verify_pipeline_date_consistency(eng=fake_engine, stage="features")
    assert report["status"] == "PASS"
    assert len(report["mismatches"]) == 0
    assert report["dates"]["inventory_latest"] == "2026-10-31"


def test_verify_pipeline_date_consistency_missing_data():
    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            pass

        def execute(self, statement):
            stmt_str = str(statement)
            class FakeResult:
                def __init__(self, val):
                    self.val = val
                def scalar(self):
                    return self.val

            if "fact_inventory_daily" in stmt_str:
                return FakeResult("2026-10-31")
            elif "supplier_daily" in stmt_str:
                return FakeResult(None)  # Missing supplier features!
            return FakeResult("2026-10-31")

    class FakeEngine:
        def connect(self):
            return FakeConnection()

    fake_engine = FakeEngine()
    report = verify_pipeline_date_consistency(eng=fake_engine, stage="features")
    assert report["status"] == "FAIL_MISSING_DATA"
    assert any("features.supplier_daily" in m for m in report["mismatches"])


def test_verify_pipeline_date_consistency_mismatch():
    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            pass

        def execute(self, statement):
            stmt_str = str(statement)
            class FakeResult:
                def __init__(self, val):
                    self.val = val
                def scalar(self):
                    return self.val

            if "fact_inventory_daily" in stmt_str:
                return FakeResult("2026-10-31")
            elif "stockpoint_daily" in stmt_str:
                return FakeResult("2026-10-25")  # Mismatched date
            return FakeResult("2026-10-31")

    class FakeEngine:
        def connect(self):
            return FakeConnection()

    fake_engine = FakeEngine()
    report = verify_pipeline_date_consistency(eng=fake_engine, stage="features")
    assert report["status"] == "FAIL_MISMATCH"
    assert len(report["mismatches"]) > 0


def test_negative_demand_rejected_by_pydantic():
    loader = ERPLoader(source_system="wms_feed")
    df = pd.DataFrame({
        "date": ["2026-10-01", "2026-10-02"],
        "warehouse_id": ["W01", "W01"],
        "component_id": ["C101", "C102"],
        "demand_qty": [100.0, -25.0],  # Negative demand must be rejected!
    })

    clean_df, res = loader.ingest_records("demand", df, upsert_to_db=False)
    assert res.total_received == 2
    assert res.valid_count == 1
    assert res.rejected_count == 1
    assert any("greater than or equal to 0" in e for e in res.errors)
    assert clean_df["component_id"].tolist() == ["C101"]


def test_supplier_full_attributes_and_lineage():
    loader = ERPLoader(source_system="sap_ecc")
    df = pd.DataFrame({
        "supplier_id": ["S001"],
        "supplier_name": ["Apex Logistics"],
        "country_iso3": ["IND"],
        "region": ["South Asia"],
        "lat": [18.95],
        "lon": [72.82],
        "payment_terms_days": [45],
        "backup_supplier_id": ["S002"],
        "tier": [2],
    })

    clean_df, res = loader.ingest_records("suppliers", df, upsert_to_db=False)
    assert res.valid_count == 1
    assert clean_df["region"].iloc[0] == "South Asia"
    assert clean_df["lat"].iloc[0] == 18.95
    assert clean_df["payment_terms_days"].iloc[0] == 45
    assert clean_df["backup_supplier_id"].iloc[0] == "S002"
    assert clean_df["source"].iloc[0] == "sap_ecc"
    assert clean_df["batch_id"].iloc[0] == loader.batch_id


def test_verify_pipeline_date_consistency_full_stage_forecast():
    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            pass

        def execute(self, statement):
            stmt = str(statement)
            class Res:
                def __init__(self, val):
                    self.val = val
                def scalar(self):
                    return self.val

            if "forecasts" in stmt:
                return Res("2026-10-28")  # Mismatched forecast date
            return Res("2026-10-31")

    class FakeEng:
        def connect(self):
            return FakeConnection()

    report = verify_pipeline_date_consistency(eng=FakeEng(), stage="full")
    assert report["status"] == "FAIL_MISMATCH"
    assert any("Forecasts generated_on" in m for m in report["mismatches"])

