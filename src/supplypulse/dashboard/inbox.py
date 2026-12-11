"""Alert inbox query and export contracts shared with the Dash callbacks."""

from datetime import date

from supplypulse.dashboard.planning import url

PAGE_SIZE = 20


def filters(status=None, level=None, warehouse=None, entity=None, kind=None):
    return {
        key: str(value).strip()
        for key, value in (
            ("status", status),
            ("level", level),
            ("warehouse_id", warehouse),
            ("entity_id", entity),
            ("entity_type", kind),
        )
        if value and str(value).strip() not in ("", "ALL")
    }


def fetch(api, selected, page, size=PAGE_SIZE):
    return api(url("/v1/alerts", **selected, page=page, page_size=size, include_current="true"))


def figures(row):
    live = row["entity_type"] in ("component", "supplier") and row["status"] != "resolved" and not row.get("is_shadow")
    source = (row.get("current") or {}) if live else row
    return source.get("planning_context") or {}, source.get("expected_loss"), live


def export_all(api, selected):
    first = fetch(api, selected, 1, 1000)
    if "_error" in first:
        raise ValueError("Alert export unavailable. Retry after the service recovers.")
    rows = list(first["alerts"])
    total = first["total"]
    for page in range(2, (total + 999) // 1000 + 1):
        response = fetch(api, selected, page, 1000)
        if "_error" in response or response["total"] != total:
            raise ValueError("The alert list changed or became unavailable. Retry the export.")
        rows.extend(response["alerts"])
    if len(rows) != total or len({row["alert_id"] for row in rows}) != total:
        raise ValueError("The result changed during export. Refresh and retry.")
    return rows


def evidence_age(observation, reference):
    if not observation or not reference:
        return "Unknown"
    observed = date.fromisoformat(str(observation)[:10])
    days = (date.fromisoformat(str(reference)[:10]) - observed).days
    if days < 0:
        return f"{observed} (ahead of snapshot)"
    return f"{observed} · {days}d old"
