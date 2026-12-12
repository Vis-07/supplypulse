"""Fast tests do not require librdkafka or a running broker."""

from datetime import datetime, timezone
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from supplypulse.streaming import api, transport
from supplypulse.streaming.events import DLT, TOPICS, decode, generate


def event(index=1):
    stamp = datetime(2026, 10, 31, tzinfo=timezone.utc)
    row = dict(
        component_id="C1",
        warehouse_id="W2",
        supplier_id="S3",
        shipment_id="SH4",
        safety_stock=30,
        avg_daily_usage=3,
        avg_qty=4,
        otif_30d=95,
        contract_lead_time_days=8,
        date=stamp.date(),
        promised_date=stamp.date(),
    )
    conn = Mock()
    conn.execute.return_value.mappings.return_value = [row]
    return generate(conn, index, 7, stamp=stamp, uid=uuid4())


def message(e):
    msg = Mock()
    msg.value.return_value = e.model_dump_json().encode()
    msg.topic.return_value = TOPICS[e.event_type]
    msg.key.return_value = e.entity_id.encode()
    msg.partition.return_value = 0
    msg.offset.return_value = 42
    return msg


@pytest.mark.parametrize(("index", "expected"), enumerate(["SH4", "C1@W2", "S3", "C1@W2"]))
def test_publish(index, expected):
    e = event(index)
    assert e.payload == event(index).payload
    producer = Mock()
    producer.produce.side_effect = lambda *a, **kw: kw["on_delivery"](None, None)
    producer.flush.return_value = 0
    transport.publish(producer, e)
    args, kw = producer.produce.call_args
    assert args[0] == list(TOPICS.values())[index]
    assert kw["key"] == expected.encode()
    assert decode(kw["value"], args[0], kw["key"]) == e


def test_reject_before_publish_and_broker_error():
    producer = Mock()
    e = event()
    e.payload.on_hand = -1
    with pytest.raises(ValueError):
        transport.publish(producer, e)
    producer.produce.assert_not_called()
    producer.flush.return_value = 1
    with pytest.raises(RuntimeError):
        transport.publish(producer, event())


@pytest.mark.parametrize("bad", [b"{", b"{}", b'{"schema_version":2}', None])
def test_invalid_message_must_quarantine_before_commit(monkeypatch, bad):
    msg = message(event())
    msg.value.return_value = bad
    consumer = Mock()
    consumer.commit.return_value = []
    dead = Mock(side_effect=RuntimeError("DLT offline"))
    monkeypatch.setattr(transport, "quarantine", dead)
    with pytest.raises(RuntimeError):
        transport.handle(None, consumer, None, msg)
    consumer.commit.assert_not_called()
    dead.side_effect = None
    transport.handle(None, consumer, None, msg)
    consumer.commit.assert_called_once_with(message=msg, asynchronous=False)


@pytest.mark.parametrize("failure", [ConnectionError("database"), RuntimeError("model")])
def test_retry_limit_and_dlt(monkeypatch, failure):
    process = Mock(side_effect=failure)
    monkeypatch.setattr(transport, "process", process)
    engine, consumer, producer = Mock(), Mock(), Mock()
    consumer.commit.return_value = []
    producer.produce.side_effect = lambda *a, **kw: kw["on_delivery"](None, None)
    producer.flush.return_value = 0
    engine.begin.return_value = MagicMock()
    transport.handle(engine, consumer, producer, message(event()))
    assert process.call_count == 3 and producer.produce.call_args.args[0] == DLT
    consumer.commit.assert_called_once()


def test_recovery_commits_duplicate_without_republishing(monkeypatch):
    process = Mock(side_effect=[ConnectionError(), "duplicate"])
    monkeypatch.setattr(transport, "process", process)
    consumer, producer = Mock(), Mock()
    consumer.commit.return_value = []
    transport.handle(None, consumer, producer, message(event()))
    assert process.call_count == 2
    consumer.commit.assert_called_once()
    producer.produce.assert_not_called()


def test_disabled_and_authorization(monkeypatch):
    monkeypatch.setenv("STREAMING_ENABLED", "false")
    app = FastAPI()
    permissions = []

    def require(permission):
        permissions.append(permission)
        return lambda: None

    app.include_router(api.router(None, require))
    client = TestClient(app)
    assert client.get("/streaming/status").json() == {"enabled": False}
    assert client.post("/streaming/simulator/start").status_code == 409
    assert "pipeline.manage" in permissions and "lineage.read" in permissions
