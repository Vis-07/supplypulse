"""Load warehouse, component and sourcing records before importing warehouse activity."""
import argparse
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text

from supplypulse.db import get_engine

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class MasterRow(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Warehouse(MasterRow):
    warehouse_id: Name
    warehouse_name: Name
    country_iso3: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class Component(MasterRow):
    component_id: Name
    component_name: Name
    category: Name
    criticality: Literal["A", "B", "C"]
    unit_cost: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class Source(MasterRow):
    supplier_id: Name
    component_id: Name
    is_primary: bool
    share_pct: float = Field(gt=0, le=100)
    contract_lead_time_days: int = Field(ge=1)

    def database_row(self):
        # The input uses percentages; exposure calculations multiply by a fraction.
        return {**self.model_dump(), "share_pct": self.share_pct / 100}


class MasterFile(MasterRow):
    warehouses: list[Warehouse] = Field(default_factory=list)
    components: list[Component] = Field(default_factory=list)
    sourcing: list[Source] = Field(default_factory=list)


def import_master_file(path: Path):
    records = MasterFile.model_validate_json(path.read_bytes())
    groups = (
        ("dim_warehouse", ("warehouse_id",), records.warehouses),
        ("dim_component", ("component_id",), records.components),
        ("supplier_components", ("supplier_id", "component_id"), records.sourcing),
    )
    if not any(rows for _, _, rows in groups):
        raise ValueError("The file contains no warehouse, component or sourcing records")
    with get_engine().begin() as conn:
        if records.sourcing:
            # Serialize changes so concurrent additions cannot both pass the total check.
            conn.execute(text("LOCK TABLE dwh.supplier_components IN SHARE ROW EXCLUSIVE MODE"))
        for table, keys, rows in groups:
            if not rows:
                continue
            payload = [row.database_row() if isinstance(row, Source) else row.model_dump() for row in rows]
            if len({tuple(row[key] for key in keys) for row in payload}) != len(rows):
                raise ValueError(f"Duplicate record in {table} for key {', '.join(keys)}")
            # Identifiers come from the fixed models above. Values are bound separately.
            columns = tuple(payload[0])
            values = ", ".join(":" + col for col in columns)
            updates = ", ".join(f"{col}=EXCLUDED.{col}" for col in columns if col not in keys)
            conn.execute(text(f"INSERT INTO dwh.{table} ({', '.join(columns)}) VALUES ({values}) "
                              f"ON CONFLICT ({', '.join(keys)}) DO UPDATE SET {updates}"), payload)
        if records.sourcing:
            invalid = conn.scalar(text("""
                SELECT component_id FROM dwh.supplier_components
                WHERE component_id = ANY(:ids) GROUP BY component_id
                HAVING abs(sum(share_pct) - 1) > 0.000001 OR count(share_pct) <> count(*)
                ORDER BY component_id LIMIT 1
            """), {"ids": sorted({row.component_id for row in records.sourcing})})
            if invalid is not None:
                raise ValueError(f"Sourcing shares for {invalid} must total 100%")
    return {table: len(rows) for table, _, rows in groups}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    print(import_master_file(parser.parse_args().file))
