from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from supplypulse.api import main


@pytest.fixture
def approval(monkeypatch):
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.rowcount = 1
    open_connection = MagicMock(return_value=connection)
    monkeypatch.setattr(main, "get_connection", open_connection)
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user,
                        lambda: main.UserContext(user="manager-test", role="manager"))
    options = []
    monkeypatch.setattr(main, "_get_alert_or_404", lambda _: {"prescriptive_action_options": options})
    return TestClient(main.app), options, open_connection, cursor


@pytest.mark.parametrize("options,choice", [
    ([], None),
    ([{"action_type": "air_expedite", "estimated_cost": None, "is_recommended": True, "feasibility": "unavailable"}], "air_expedite"),
    ([{"action_type": "accept_risk", "estimated_cost": 0, "is_recommended": True}], "missing"),
    ([{"action_type": "accept_risk", "estimated_cost": 0, "is_recommended": False}], None),
])
def test_invalid_selection_cannot_write_mitigation_or_audit(approval, options, choice):
    client, stored, open_connection, _ = approval
    stored.extend(options)
    response = client.post("/v1/alerts/1/approve-action", json={"decision": "approve", "confirm": True, "action_type": choice})
    assert response.status_code == 422
    open_connection.assert_not_called()


@pytest.mark.parametrize("choice", ["accept_risk", None])
def test_valid_explicit_or_recommended_selection_is_audited(approval, choice):
    client, stored, open_connection, cursor = approval
    stored.append({"action_type": "accept_risk", "is_recommended": True, "estimated_cost": 0.0})
    response = client.post("/v1/alerts/1/approve-action", json={"decision": "approve", "confirm": True, "action_type": choice})
    assert response.status_code == 200, response.text
    assert cursor.execute.call_count == 2
    assert '"action_type": "accept_risk"' in str(cursor.execute.call_args)
    open_connection.return_value.commit.assert_called_once()


@pytest.mark.parametrize("kind", ["switch_backup_supplier", "transfer_buffer_stock"])
def test_shared_resources_require_the_reservation_workflow(approval, kind):
    client, stored, open_connection, _ = approval
    stored.append(dict(action_type=kind, estimated_cost=850, quote_id="SIMQ-test", is_recommended=True))
    response = client.post("/v1/alerts/1/approve-action", json={"decision": "approve", "confirm": True})
    assert response.status_code == 409
    open_connection.assert_not_called()
