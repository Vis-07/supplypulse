import json

import pandas as pd
import pytest

from supplypulse.api import main
from supplypulse.dashboard import app
from supplypulse.models import real_data_track


def test_raw_seller_limit_caps_both_lists_but_keeps_population(monkeypatch, tmp_path):
    sellers = [f"S{n}" for n in range(5)]
    orders = [f"O{n}" for n in range(5)]
    pd.DataFrame({"order_id": orders, "order_status": "delivered", "order_purchase_timestamp": "2020-01-01",
                  "order_estimated_delivery_date": "2020-02-01", "order_delivered_customer_date": "2020-02-03"
                  }).to_csv(tmp_path / "olist_orders_dataset.csv", index=False)
    pd.DataFrame({"order_id": orders, "seller_id": sellers, "price": 12, "freight_value": 1
                  }).to_csv(tmp_path / "olist_order_items_dataset.csv", index=False)
    pd.DataFrame({"seller_id": sellers, "seller_state": "SP", "seller_city": "Town"
                  }).to_csv(tmp_path / "olist_sellers_dataset.csv", index=False)
    monkeypatch.setattr(real_data_track, "find_file", lambda folder, filename: tmp_path / filename)
    result = real_data_track.score_olist_sellers(min_orders=1, limit=2)
    assert result["total_sellers_evaluated"] == 5
    assert len(result["top_high_risk_sellers"]) == len(result["top_reliable_sellers"]) == 2


@pytest.fixture
def without_olist_files(monkeypatch, tmp_path):
    def missing(**kwargs):
        raise FileNotFoundError("Olist inputs absent")

    monkeypatch.setattr(main, "_cache_get_or_set", lambda key, ttl, load: load())
    monkeypatch.setattr(real_data_track, "score_olist_sellers", missing)
    monkeypatch.setattr(real_data_track, "SUMMARY_PATH", tmp_path / "validation_summary.json")
    saved = {}
    monkeypatch.setattr(main, "saved_validation", saved.get)
    return saved


def test_olist_source_prefers_raw_results(monkeypatch, without_olist_files):
    def score(min_orders, limit):
        assert (min_orders, limit) == (8, 3)
        return {"total_sellers_evaluated": 9}
    monkeypatch.setattr(real_data_track, "score_olist_sellers", score)
    assert main.real_data_track(8, 3) == {"total_sellers_evaluated": 9, "source": "raw_olist"}


@pytest.mark.parametrize("name", ["olist_real_data_track", "public_benchmarks"])
def test_saved_seller_scores_retain_provenance_and_parameters(without_olist_files, name):
    scores = {"total_sellers_evaluated": 4, "top_high_risk_sellers": [{"seller_id": "test-seller"}]}
    saved = scores if name == "olist_real_data_track" else {"olist_real_seller_scorecard": scores}
    without_olist_files[name] = {**saved, "recorded_at": "2026-10-25", "source": "saved_validation"}
    assert main.real_data_track() == {**scores, "recorded_at": "2026-10-25", "source": "saved_validation"}
    assert main.real_data_track(min_orders=6)["status"] == "unavailable"
    assert main.real_data_track(limit=2)["status"] == "unavailable"


def test_packaged_olist_scorecard_shows_dated_aggregates_without_seller_rows(monkeypatch, without_olist_files):
    assert main.real_data_track()["status"] == "unavailable"
    aggregate = {"total_sellers_evaluated": 4, "low_avg_late_rate_pct": 1.2, "critical_avg_late_rate_pct": 47.9}
    report = {"generated_at": "2026-11-11 11:11 UTC", "olist_real_seller_scorecard": aggregate}
    real_data_track.SUMMARY_PATH.write_text(json.dumps(report), encoding="utf-8")
    result = main.real_data_track()
    assert result == {**aggregate, "source": "packaged_summary", "recorded_at": report["generated_at"]}
    monkeypatch.setattr(app, "api", lambda path: result if path == "/v1/real-data-track" else {})
    page = str(app.page_monitoring({}))
    assert all(text in page for text in ("Packaged benchmark summary", report["generated_at"], "4 sellers evaluated", "47.9%"))
    assert "Individual seller scores are unavailable" in page
    assert main.real_data_track(limit=2)["status"] == "unavailable"
