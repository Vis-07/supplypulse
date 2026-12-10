from datetime import date
from unittest.mock import MagicMock

import pandas as pd
import pytest

from supplypulse.ingestion import indicators_loader as ind
from supplypulse.ingestion import logistics_loader as lg
from supplypulse.ingestion import portwatch_loader as pw
from supplypulse.ingestion import weather_api, worldbank_api
from supplypulse.ingestion import weather_loader as wx
from supplypulse.ingestion.common import haversine_km, rolling_pct_vs_baseline


def test_haversine_known_distance():
    # Paris -> London is about 344 km
    assert haversine_km(48.8566, 2.3522, 51.5074, -0.1278) == pytest.approx(344, abs=5)


# ------------------------------- weather ---------------------------------- #
def _write_open_meteo(path, multi=True):
    meta = "location_id,latitude,longitude,elevation\n0,31.25,121.5,3\n1,1.5,103.75,27\n" if multi \
        else "latitude,longitude,elevation\n52.5,13.5,38\n"
    hdr = ("location_id," if multi else "") + "time,temperature_2m (°C),rain (mm),snowfall (cm),wind_speed_10m (km/h)\n"
    rows = ""
    for loc in ([0, 1] if multi else [None]):
        for h in range(48):
            day, hour = divmod(h, 24)
            wind = 75.0 if (day == 1 and hour == 5) else 10.0
            rain = 0.5 if day == 0 else 0.0
            pre = f"{loc}," if multi else ""
            rows += f"{pre}2026-01-0{day + 1}T{hour:02d}:00,10.0,{rain},0.0,{wind}\n"
    path.write_text(meta + "\n" + hdr + rows, encoding="utf-8")


def test_read_open_meteo_multi_and_single(tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    _write_open_meteo(a, True)
    _write_open_meteo(b, False)
    m, h = wx.read_open_meteo(a)
    assert len(m) == 2 and h.location_id.nunique() == 2 and len(h) == 96
    m, h = wx.read_open_meteo(b)
    assert len(m) == 1 and (h.location_id == 0).all()


def test_to_daily_aggregates_and_flags(tmp_path):
    p = tmp_path / "a.csv"
    _write_open_meteo(p, True)
    meta, hourly = wx.read_open_meteo(p)
    meta = wx.assign_ids(meta)
    daily = wx.to_daily(hourly, dict(zip(meta.location_id, meta.wx_id)))
    d = daily[daily.location_id == "WX01"].sort_values("record_date")
    assert d.iloc[0].precip_mm == pytest.approx(12.0)       # 24 h x 0.5 mm
    assert bool(d.iloc[0].severe_weather_flag) is False      # below 20 mm
    assert d.iloc[1].wind_kmh == 75.0 and bool(d.iloc[1].severe_weather_flag) is True
    # observations are only usable the day after they were recorded (no look-ahead)
    assert (pd.to_datetime(d.available_date) - pd.to_datetime(d.record_date)).dt.days.eq(wx.WEATHER_LAG_DAYS).all()


def test_weather_current_watermark_avoids_fetch_and_snapshot_reload(monkeypatch):
    last = date(2026, 1, 2)
    conn = MagicMock()
    monkeypatch.setattr(weather_api, "get_connection", lambda: conn)
    monkeypatch.setattr(weather_api, "get_watermark", lambda *args: last)
    def unexpected(*args, **kwargs):
        pytest.fail("A current watermark must not fetch new data")
    monkeypatch.setattr(weather_api, "fetch_open_meteo_live", unexpected)
    monkeypatch.setattr(wx, "load", unexpected)
    assert weather_api.load_live_or_fallback(target_end_date=last) == {"mode": "up_to_date", "rows": 0, "watermark": last}
    conn.close.assert_called_once()


def test_weather_fallback_preserves_data_and_respects_requested_range(tmp_path, monkeypatch):
    sample = tmp_path / "weather.csv"
    _write_open_meteo(sample, False)
    monkeypatch.setattr(wx, "find_files", lambda *args: [sample])
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    cur.rowcount = 1
    monkeypatch.setattr(wx, "get_connection", lambda: conn)
    monkeypatch.setattr(wx, "link_locations", lambda *args: 0)
    day1, day2 = date(2026, 1, 1), date(2026, 1, 2)
    assert wx.load(after=day2, through=date(2026, 1, 3))["error"]
    assert not cur.execute.called
    result = wx.load(after=day1, through=day2)
    assert (result["first"], result["watermark"], result["rows"]) == (day2, day2, 1)
    sql = " ".join(call.args[0] for call in cur.execute.call_args_list)
    assert "ON CONFLICT(record_date,location_id) DO NOTHING" in sql and "TRUNCATE" not in sql


@pytest.mark.parametrize("response", [None, [], [{"date": "2027", "value": None}], [{"date": "2028", "value": 8}]])
def test_empty_worldbank_response_preserves_last_success(monkeypatch, response):
    conn = MagicMock()
    mark = MagicMock()
    checks = MagicMock()
    monkeypatch.setattr(worldbank_api, "get_connection", lambda: conn)
    monkeypatch.setattr(worldbank_api, "set_watermark", mark)
    monkeypatch.setattr(worldbank_api, "record_dq", checks)
    monkeypatch.setattr(worldbank_api, "load_commodity_file", pd.DataFrame)
    monkeypatch.setattr(worldbank_api, "fetch_worldbank_api", lambda *args, **kwargs: response)
    result = worldbank_api.load_indicators_and_commodities(date(2028, 2, 1))
    assert result["status"] == "degraded" and result["watermark"] is None
    mark.assert_not_called()
    assert all(not call.args[3] for call in checks.call_args_list)


def test_worldbank_marks_observed_date_and_uses_report_year(monkeypatch):
    conn = MagicMock()
    mark = MagicMock()
    def fetch(country, code, start_year, end_year):
        assert end_year == 2029
        return [{"date": "2028", "value": 7}, {"date": "2030", "value": 8}]
    monkeypatch.setattr(worldbank_api, "get_connection", lambda: conn)
    monkeypatch.setattr(worldbank_api, "set_watermark", mark)
    monkeypatch.setattr(worldbank_api, "load_commodity_file", pd.DataFrame)
    monkeypatch.setattr(worldbank_api, "fetch_worldbank_api", fetch)
    result = worldbank_api.load_indicators_and_commodities(date(2029, 2, 1))
    assert result["status"] == "success" and result["watermark"] == date(2028, 1, 1)
    mark.assert_called_once_with("worldbank_indicators", date(2028, 1, 1), result["macro_indicator_rows"], "ok", conn,
                                 replace_date=True)


def test_refresh_records_degraded_indicators_with_offline_rows(monkeypatch):
    from supplypulse import pipeline
    from supplypulse.ingestion import health, load_all
    record = MagicMock()
    monkeypatch.setattr(health, "record", record)
    monkeypatch.setenv("FEED_INDICATORS_REQUIRED", "false")
    for name in ("weather", "portwatch"):
        monkeypatch.setitem(load_all.STEPS, name, lambda: {"rows": 0})
    stamp = date(2026, 1, 1)
    monkeypatch.setitem(load_all.STEPS, "indicators", lambda: {"rows": 5, "status": "degraded", "gscpi_last": stamp})
    assert pipeline._context_refresh()["indicators"]["status"] == "degraded"
    assert record.call_args.args == ("indicators", False)
    assert record.call_args.kwargs["accepted"] == 5 and record.call_args.kwargs["event_max_date"] == stamp


# ------------------------------- PortWatch -------------------------------- #
def test_pct_vs_baseline_detects_drop():
    s = pd.Series([100.0] * 120 + [50.0] * 10)
    pct = rolling_pct_vs_baseline(s)
    assert abs(pct.iloc[100]) < 1e-6
    assert pct.iloc[-1] < -40
    assert pct.iloc[:6].isna().all()


def test_add_activity_columns_is_per_entity():
    df = pd.DataFrame({
        "pid": ["a"] * 130 + ["b"] * 130,
        "record_date": list(pd.date_range("2026-01-01", periods=130).date) * 2,
        "transit_calls": [10.0] * 130 + [1000.0] * 130})
    out = pw.add_activity_columns(df, "pid", "transit_calls")
    assert out.pct_vs_baseline.dropna().abs().max() < 1e-6     # constant series -> 0 for both


def test_port_map_covers_generator_ports():
    from supplypulse.data_gen.erp_generator import COUNTRIES, WAREHOUSES
    gen = {v[4] for v in COUNTRIES.values()} | {w[5] for w in WAREHOUSES}
    assert gen <= set(pw.PORT_MAP), gen - set(pw.PORT_MAP)


def test_generator_chokepoints_use_portwatch_names():
    from supplypulse.data_gen.erp_generator import route_chokepoints
    r = route_chokepoints("CHN", "Asia", "Europe", "DEU", "Hamburg", "sea")
    assert r == ["Malacca Strait", "Bab el-Mandeb Strait", "Suez Canal"]


# ------------------------------ indicators -------------------------------- #
def test_lpi_to_long_and_availability():
    wide = pd.DataFrame({
        "Country Code": ["IND", "IND", "XX"], "Indicator Code": ["LP.LPI.OVRL.XQ", "LP.LPI.OVRL.RK", "LP.LPI.OVRL.XQ"],
        "2018": [3.18, 44.0, 3.0], "2023": [3.4, 38.0, None]})
    out = ind.lpi_to_long(wide)
    assert len(out) == 4                                   # 'XX' is not an ISO3 code -> dropped; NaN 2023 value dropped
    assert (pd.to_datetime(out.available_date) > pd.to_datetime(out.record_date)).all()
    assert set(out.indicator_code) == {"LP.LPI.OVRL.XQ", "LP.LPI.OVRL.RK"}


def test_parse_gscpi_and_lag():
    sheet = pd.DataFrame({0: ["Date", None, "31-Jul-2026", "31-Aug-2026"], 1: ["GSCPI", None, 0.93, 1.2]})
    out = ind.parse_gscpi(sheet)
    assert list(out.value) == [0.93, 1.2]
    assert out.iloc[0].record_date == date(2026, 7, 31)
    assert out.iloc[0].available_date == date(2026, 8, 7)
    assert (out.country_iso3 == "WLD").all()


# ------------------------------- logistics -------------------------------- #
def test_clean_dataco_has_no_pii_and_computes_delay():
    cols = {k: [1] for k in lg.DATACO_COLS}
    raw = pd.DataFrame(cols)
    raw["order date (DateOrders)"] = ["1/31/2018 22:56"]
    raw["shipping date (DateOrders)"] = ["2/3/2018 10:00"]
    raw["Days for shipping (real)"] = [6]
    raw["Days for shipment (scheduled)"] = [4]
    out = lg.clean_dataco(raw)
    assert out.delay_days.iloc[0] == 2
    assert out.order_date.iloc[0] == pd.Timestamp("2018-01-31 22:56")
    banned = {"Customer Email", "Customer Password", "Customer Fname", "Customer Lname", "Customer Street"}
    assert banned.isdisjoint(lg.DATACO_COLS) and banned.isdisjoint(out.columns)


def test_build_olist_delay_distance_and_filter():
    orders = pd.DataFrame({
        "order_id": ["o1", "o2"], "customer_id": ["c1", "c2"], "order_status": ["delivered", "canceled"],
        "order_purchase_timestamp": ["2018-01-01 10:00:00"] * 2, "order_approved_at": ["2018-01-01 11:00:00"] * 2,
        "order_delivered_carrier_date": ["2018-01-02 09:00:00"] * 2,
        "order_delivered_customer_date": ["2018-01-12 12:00:00", None],
        "order_estimated_delivery_date": ["2018-01-10 00:00:00"] * 2})
    items = pd.DataFrame({"order_id": ["o1", "o1"], "order_item_id": [1, 2], "product_id": ["p", "p"],
                          "seller_id": ["s1", "s1"], "price": [10.0, 5.0], "freight_value": [2.0, 1.0]})
    cust = pd.DataFrame({"customer_id": ["c1"], "customer_state": ["RJ"], "customer_zip_code_prefix": [20000]})
    sell = pd.DataFrame({"seller_id": ["s1"], "seller_state": ["SP"], "seller_zip_code_prefix": [1000]})
    prod = pd.DataFrame({"product_id": ["p"], "product_weight_g": [500.0]})
    geo = pd.DataFrame({"geolocation_zip_code_prefix": [1000, 20000],
                        "geolocation_lat": [-23.55, -22.90], "geolocation_lng": [-46.63, -43.17]})
    out = lg.build_olist(orders, items, cust, sell, prod, geo)
    assert list(out.order_id) == ["o1"]                      # canceled order dropped
    r = out.iloc[0]
    assert r.delay_days == pytest.approx(2.5) and bool(r.is_late) is True
    assert r.n_items == 2 and r.price_total == 15.0 and r.weight_g == 1000.0
    assert r.distance_km == pytest.approx(360, abs=15)        # Sao Paulo -> Rio
