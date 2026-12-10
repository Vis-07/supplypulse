import json

import pandas as pd

from supplypulse.dashboard import app
from supplypulse.risk.case_public_context import SNAPSHOT


def test_every_displayed_site_has_a_dated_click_result(monkeypatch):
    rows = json.loads(SNAPSHOT.with_name("map_portwatch.json").read_text())
    by_id = {row["port_or_chokepoint_id"]: row for row in rows}
    monkeypatch.setattr(app, "api", lambda path: {"items": rows})
    fig = app.fig_global_map(pd.DataFrame())
    for trace, sites in zip(fig.data, (app.CHOKEPOINTS, app.MAJOR_PORTS), strict=True):
        for detail, site in zip(trace.customdata, sites, strict=True):
            observation = by_id[site["id"]]
            assert observation["name"] in detail and observation["record_date"] in detail
            assert str(observation["transit_calls"]) in detail
            assert app.selected_map_marker({"points": [{"customdata": detail}]}) == detail


def test_zero_traffic_without_baseline_is_still_an_observation(monkeypatch):
    monkeypatch.setattr(app, "api", lambda path: {"items": [{"port_or_chokepoint_id": "chokepoint1",
        "transit_calls": 0, "record_date": "2026-10-25", "pct_vs_baseline": None}]})
    details = app.fig_global_map(pd.DataFrame()).data[0].customdata
    assert "0 vessel transits" in details[0]
    assert "no dated observation" in details[1]
