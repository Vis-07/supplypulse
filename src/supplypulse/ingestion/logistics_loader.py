"""DataCo and Olist -> shipment-delay training tables (dwh.train_*).

Only the columns needed for modelling are read. DataCo's customer PII columns
(email, password, name, street ...) are never loaded.
"""
from __future__ import annotations

import logging

import pandas as pd

from supplypulse.db import get_connection
from supplypulse.ingestion.common import copy_df, find_file, haversine_km, record_dq, truncate

log = logging.getLogger("supplypulse.logistics")

DATACO_COLS = {
    "Order Id": "order_id", "Order Item Id": "order_item_id",
    "order date (DateOrders)": "order_date", "shipping date (DateOrders)": "shipping_date",
    "Days for shipping (real)": "days_shipping_real",
    "Days for shipment (scheduled)": "days_shipping_scheduled",
    "Late_delivery_risk": "late_delivery_risk", "Delivery Status": "delivery_status",
    "Shipping Mode": "shipping_mode", "Market": "market", "Order Region": "order_region",
    "Order Country": "order_country", "Category Name": "category_name",
    "Order Item Quantity": "order_item_quantity", "Sales": "sales",
    "Order Status": "order_status", "Latitude": "latitude", "Longitude": "longitude",
}
DATACO_OUT = ["order_id", "order_item_id", "order_date", "shipping_date", "days_shipping_real",
              "days_shipping_scheduled", "delay_days", "late_delivery_risk", "delivery_status",
              "shipping_mode", "market", "order_region", "order_country", "category_name",
              "order_item_quantity", "sales", "order_status", "latitude", "longitude"]

OLIST_OUT = ["order_id", "purchase_ts", "approved_at", "carrier_date", "delivered_date",
             "estimated_date", "delay_days", "is_late", "seller_id", "seller_state",
             "customer_state", "n_items", "price_total", "freight_total", "weight_g", "distance_km"]


def clean_dataco(raw: pd.DataFrame) -> pd.DataFrame:
    d = raw.rename(columns=DATACO_COLS)[list(DATACO_COLS.values())].copy()
    d["order_date"] = pd.to_datetime(d["order_date"], format="%m/%d/%Y %H:%M", errors="coerce")
    d["shipping_date"] = pd.to_datetime(d["shipping_date"], format="%m/%d/%Y %H:%M", errors="coerce")
    d["delay_days"] = d["days_shipping_real"] - d["days_shipping_scheduled"]
    d = d.dropna(subset=["order_id", "order_item_id"]).drop_duplicates(["order_id", "order_item_id"])
    return d[DATACO_OUT]


def build_olist(orders, items, customers, sellers, products, geo) -> pd.DataFrame:
    o = orders[(orders["order_status"] == "delivered") & orders["order_delivered_customer_date"].notna()].copy()
    for c in ["order_purchase_timestamp", "order_approved_at", "order_delivered_carrier_date",
              "order_delivered_customer_date", "order_estimated_delivery_date"]:
        o[c] = pd.to_datetime(o[c], errors="coerce")

    it = items.merge(products[["product_id", "product_weight_g"]], on="product_id", how="left")
    agg = it.groupby("order_id").agg(
        seller_id=("seller_id", "first"), n_items=("order_item_id", "count"),
        price_total=("price", "sum"), freight_total=("freight_value", "sum"),
        weight_g=("product_weight_g", "sum")).reset_index()

    o = o.merge(agg, on="order_id", how="inner")
    o = o.merge(customers[["customer_id", "customer_state", "customer_zip_code_prefix"]],
                on="customer_id", how="left")
    o = o.merge(sellers[["seller_id", "seller_state", "seller_zip_code_prefix"]],
                on="seller_id", how="left")

    zip_xy = geo.groupby("geolocation_zip_code_prefix")[["geolocation_lat", "geolocation_lng"]].mean()
    for who in ("customer", "seller"):
        z = o[f"{who}_zip_code_prefix"]
        o[f"{who}_lat"] = z.map(zip_xy["geolocation_lat"])
        o[f"{who}_lng"] = z.map(zip_xy["geolocation_lng"])
    o["distance_km"] = haversine_km(o["seller_lat"], o["seller_lng"], o["customer_lat"], o["customer_lng"]).round(1)

    o["delay_days"] = ((o["order_delivered_customer_date"] - o["order_estimated_delivery_date"])
                       .dt.total_seconds() / 86400).round(2)
    o["is_late"] = (o["order_delivered_customer_date"].dt.normalize()
                    > o["order_estimated_delivery_date"].dt.normalize())
    o = o.rename(columns={
        "order_purchase_timestamp": "purchase_ts", "order_approved_at": "approved_at",
        "order_delivered_carrier_date": "carrier_date",
        "order_delivered_customer_date": "delivered_date",
        "order_estimated_delivery_date": "estimated_date"})
    return o[OLIST_OUT]


def load_dataco() -> dict:
    p = find_file("dataco", "DataCoSupplyChainDataset.csv")
    raw = pd.read_csv(p, encoding="latin-1", usecols=list(DATACO_COLS))
    d = clean_dataco(raw)
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            truncate(cur, ["dwh.train_dataco_shipments"])
            n = copy_df(cur, d, "dwh.train_dataco_shipments", DATACO_OUT)
            record_dq(cur, "dwh.train_dataco_shipments", "row_count>0", n > 0,
                      f"{n} rows, late share {d.late_delivery_risk.mean():.3f}")
        conn.commit()
    finally:
        conn.close()
    return dict(rows=n, late_share=round(float(d.late_delivery_risk.mean()), 3))


def load_olist() -> dict:
    def rd(name, **kw):
        return pd.read_csv(find_file("olist", name), **kw)

    df = build_olist(
        rd("olist_orders_dataset.csv"), rd("olist_order_items_dataset.csv"),
        rd("olist_customers_dataset.csv"), rd("olist_sellers_dataset.csv"),
        rd("olist_products_dataset.csv"),
        rd("olist_geolocation_dataset.csv",
           usecols=["geolocation_zip_code_prefix", "geolocation_lat", "geolocation_lng"]))
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            truncate(cur, ["dwh.train_olist_deliveries"])
            n = copy_df(cur, df, "dwh.train_olist_deliveries", OLIST_OUT)
            record_dq(cur, "dwh.train_olist_deliveries", "row_count>0", n > 0,
                      f"{n} rows, late share {df.is_late.mean():.3f}")
        conn.commit()
    finally:
        conn.close()
    return dict(rows=n, late_share=round(float(df.is_late.mean()), 3))
