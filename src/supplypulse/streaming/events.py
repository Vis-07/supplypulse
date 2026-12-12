"""Versioned synthetic snapshots. Wall time orders events within a business day."""

import random
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy import text

TOPICS = {
    "shipment.delay": "shipment-events",
    "inventory.count": "inventory-events",
    "supplier.disruption": "supplier-events",
    "demand.update": "demand-events",
}
DLT = "supplypulse-dead-letter"
ID = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{1,80}$")]
Qty = Annotated[int, Field(strict=True, ge=0, le=10000000)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class Point(Strict):
    component_id: ID
    warehouse_id: ID
    supplier_id: ID


class Inventory(Point):
    on_hand: Qty
    safety_stock: Qty
    daily_usage: float = Field(gt=0)
    status: Literal["below_safety", "sufficient"]


class Demand(Point):
    quantity: Qty
    historical_average: float = Field(gt=0)
    change_pct: float


class Shipment(Point):
    shipment_id: ID
    status: Literal["delayed"]
    delay_days: int = Field(strict=True, ge=1, le=30)
    expected_date: date


class Supplier(Point):
    severity: int = Field(strict=True, ge=1, le=5)
    disrupted: Literal[True]
    otif_pct: float | None = Field(ge=0, le=100)
    contract_days: int = Field(ge=0)


class Event(Strict):
    event_id: UUID
    event_timestamp: AwareDatetime
    entity_id: str
    source: Literal["supplypulse.synthetic"]
    schema_version: Literal[1]
    snapshot: date


class StockEvent(Event):
    event_type: Literal["inventory.count"]
    payload: Inventory


class ShipmentEvent(Event):
    event_type: Literal["shipment.delay"]
    payload: Shipment


class SupplierEvent(Event):
    event_type: Literal["supplier.disruption"]
    payload: Supplier


class DemandEvent(Event):
    event_type: Literal["demand.update"]
    payload: Demand


Contract = TypeAdapter(Annotated[StockEvent | ShipmentEvent | SupplierEvent | DemandEvent, Field(discriminator="event_type")])


def key(kind, p):
    if kind == "shipment.delay":
        return p["shipment_id"]
    if kind == "supplier.disruption":
        return p["supplier_id"]
    return f"{p['component_id']}@{p['warehouse_id']}"


def decode(raw: bytes, topic: str, message_key: bytes) -> Event:
    e = Contract.validate_json(raw)
    if (
        TOPICS[e.event_type] != topic
        or key(e.event_type, e.payload.model_dump()) != e.entity_id
        or message_key != e.entity_id.encode()
        or e.event_timestamp > datetime.now(timezone.utc) + timedelta(minutes=2)
    ):
        raise ValueError("Invalid route, key or event time")
    return e


def generate(conn, index: int, seed: int, *, stamp=None, uid=None, entity=None) -> Event:
    """Seed and index select a repeatable payload on the same data. IDs are fresh by default."""
    kind = list(TOPICS)[index % len(TOPICS)]
    rng = random.Random(f"{seed}:{index}")
    ships = kind == "shipment.delay"
    query = (
        """SELECT i.date,i.component_id,i.warehouse_id,sc.supplier_id,i.safety_stock,i.avg_daily_usage,
               sc.contract_lead_time_days,f.otif_30d, hist.avg_qty"""
        + (",s.shipment_id,o.promised_date" if ships else "")
        + """
        FROM dwh.fact_inventory_daily i JOIN dwh.supplier_components sc USING(component_id)
        JOIN features.supplier_daily f ON f.as_of_date=i.date AND f.supplier_id=sc.supplier_id
        JOIN features.stockpoint_daily sp ON sp.as_of_date=i.date AND sp.component_id=i.component_id
            AND sp.warehouse_id=i.warehouse_id
        JOIN LATERAL (SELECT avg(demand_qty) avg_qty FROM dwh.fact_demand_daily d
            WHERE d.component_id=i.component_id AND d.warehouse_id=i.warehouse_id
            AND d.date BETWEEN i.date-28 AND i.date-1) hist ON true
        """
        + (
            """JOIN dwh.fact_orders o ON o.component_id=i.component_id AND o.warehouse_id=i.warehouse_id
            AND o.supplier_id=sc.supplier_id JOIN dwh.fact_shipments s ON s.order_id=o.order_id
            JOIN dwh.dim_carrier c ON c.carrier_id=s.carrier_id
            AND s.actual_arrival IS NULL AND s.ship_date<=i.date AND s.status IN ('in_transit','delayed')
            AND o.promised_date IS NOT NULL AND lower(o.status) NOT IN ('closed','cancelled','canceled','delivered')
            """
            if ships
            else ""
        )
        + """
        WHERE i.date=(SELECT max(date) FROM dwh.fact_inventory_daily) AND i.avg_daily_usage>0
            AND i.safety_stock>0 AND sc.is_primary AND hist.avg_qty>0
        ORDER BY i.component_id,i.warehouse_id,sc.supplier_id"""
        + (",s.shipment_id" if ships else "")
    )
    rows = [r for r in conn.execute(text(query)).mappings() if not entity or key(kind, r) == entity]
    if not rows:
        raise ValueError(f"No eligible synthetic rows for {kind}")
    r = rng.choice(rows)
    day = r["date"]
    p = {k: r[k] for k in ("warehouse_id", "component_id", "supplier_id")}
    if ships:
        delay = rng.randint(2, 14)
        p.update(
            shipment_id=r["shipment_id"],
            status="delayed",
            delay_days=delay,
            expected_date=max(day, r["promised_date"]) + timedelta(days=delay),
        )
    elif kind == "supplier.disruption":
        p.update(severity=rng.randint(1, 5), disrupted=True, otif_pct=r["otif_30d"], contract_days=r["contract_lead_time_days"])
    elif kind == "inventory.count":
        safety = r["safety_stock"]
        qty = rng.randint(0, 2 * safety)
        p.update(
            on_hand=qty,
            safety_stock=safety,
            daily_usage=r["avg_daily_usage"],
            status="below_safety" if qty < safety else "sufficient",
        )
    else:
        avg = float(r["avg_qty"])
        qty = round(avg * rng.uniform(1.2, 2.5))
        p.update(quantity=qty, historical_average=avg, change_pct=round(100 * (qty / avg - 1), 2))
    return Contract.validate_python(
        dict(
            event_id=uid or uuid4(),
            event_type=kind,
            event_timestamp=stamp or datetime.now(timezone.utc),
            entity_id=key(kind, p),
            source="supplypulse.synthetic",
            schema_version=1,
            snapshot=day,
            payload=p,
        )
    )
