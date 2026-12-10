from supplypulse.auth import get_permissions_for_role
from supplypulse.dashboard import app as dashboard


def test_feed_dates_and_counts_preserve_their_source():
    rows = dashboard.feed_health_rows({
        "freshness": [{"source": "ERP suppliers", "last_date": "2026-12-05"},
                      {"source": "PortWatch ports", "last_date": "2026-07-24"},
                      {"source": "PortWatch chokepoints", "last_date": "2026-10-25"}],
        "feed_connections": {"suppliers": {}, "portwatch": {"rejected": 0, "age_hours": 0,
            "last_success_at": "2026-10-31", "event_max_date": "2026-07-24"},
            "orders": {"last_attempt_at": "2026-10-31", "status": "degraded", "rejected": 2}},
    })
    assert rows[0]["latest_stored_event"] == "Directory has no event date"
    assert rows[0]["rejected"] == "No recorded import"
    assert rows[1]["latest_stored_event"] == "2026-10-25" and rows[1]["import_event_date"] == "2026-07-24"
    assert rows[1]["rejected"] == 0 and rows[1]["age_hours"] == 0
    assert rows[2]["rejected"] == 2 and rows[2]["status"] == "degraded"


def test_data_health_exposes_only_available_operations(monkeypatch):
    calls = []

    def api(path):
        calls.append(path)
        return {"demo_scope": {"components": 6, "excluded_feeds": ["Weather"]}, "freshness": [
            {"source": "Weather", "status": "MISSING", "available_date": None},
            {"source": "PortWatch chokepoints", "status": "LAG", "available_date": "2026-10-31"},
        ]} if path == "/v1/dq/status" else {}

    monkeypatch.setattr(dashboard, "api", api)
    for role in ("viewer", "planner", "manager", "admin"):
        page = dashboard.page_health({"permissions": get_permissions_for_role(role)})
        assert "Excluded from fixture" in str(page) and "2026-10-31" in str(page)
        elements = {item.id: item for item in page._traverse() if isinstance(getattr(item, "id", None), str)}
        assert ("btn-export-powerbi" in elements) == (role != "viewer")
        assert ("pipeline-job-list" in elements) == (role == "admin")
        if role == "admin":
            assert [item["value"] for item in elements["pipeline-operation"].options] == ["summary"]
    assert "/v1/powerbi/export" not in calls


def test_pipeline_request_and_worker_result_are_connected(monkeypatch):
    calls = []

    def api(path, method="get", **kwargs):
        calls.append((method, path, kwargs))
        if method == "post":
            return {"job_id": 17}
        return {"jobs": [{"job_id": 17, "steps": ["score"], "requested_by": "admin", "status": "failed",
                          "failed_step": "score", "run_id": "22"}]}

    monkeypatch.setattr(dashboard, "api", api)
    message, job_id = dashboard.trigger_pipeline_cb(1, "score_alerts")
    assert job_id == 17 and "#17" in message
    assert calls == [("post", "/v1/pipeline/trigger", {"json": {"steps": ["score", "alerts", "summary"]}})]
    result = str(dashboard.show_pipeline_jobs(0, job_id))
    assert "#17" in result and "Failed at score" in result
    assert calls[-1][1] == "/v1/pipeline/jobs"
