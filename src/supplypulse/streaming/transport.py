"""DB commit before offset commit. Kafka is optional outside the worker image."""

import base64
import json
import logging
import time
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import text

from supplypulse.streaming.events import DLT, TOPICS, decode
from supplypulse.streaming.processing import process

log = logging.getLogger("streaming")


def retry(fn, sleep=time.sleep):
    for attempt in range(3):
        try:
            return fn()
        except Exception as exc:
            log.warning("attempt=%s error=%s", attempt + 1, type(exc).__name__)
            if attempt == 2:
                raise
            sleep(0.5 * 2**attempt)


def send(producer, topic, key, raw):
    result = []
    producer.produce(topic, key=key, value=raw, on_delivery=lambda error, _: result.append(error))
    if producer.flush(12) or not result or result[0] is not None:
        raise RuntimeError("Kafka delivery unconfirmed")
    log.info("published topic=%s key=%s", topic, key)


def publish(producer, event):
    raw = event.model_dump_json().encode()
    topic = TOPICS[event.event_type]
    key = event.entity_id.encode()
    decode(raw, topic, key)
    send(producer, topic, key, raw)


def quarantine(engine, producer, msg, meta, exc):
    identity = f"{meta['topic']}:{meta['part']}:{meta['pos']}"
    uid = str(uuid5(NAMESPACE_URL, identity))
    reason = type(exc).__name__
    record = dict(
        meta,
        error=reason,
        raw_base64=base64.b64encode(msg.value() or b"").decode(),
        key_base64=base64.b64encode(msg.key() or b"").decode(),
    )
    send(producer, DLT, uid.encode(), json.dumps(record).encode())
    with engine.begin() as conn:
        conn.execute(
            text("""INSERT INTO serving.processed_events(event_id,topic,partition_id,offset_id,
            processing_status,error_message) VALUES (:uid,:topic,:part,:pos,'failed',:reason) ON CONFLICT DO NOTHING"""),
            dict(meta, uid=uid, reason=reason),
        )


def handle(engine, consumer, producer, msg):
    meta = dict(topic=msg.topic(), part=msg.partition(), pos=msg.offset())
    try:
        event = decode(msg.value(), meta["topic"], msg.key())
        status = retry(lambda: process(engine, event, meta))
        log.info("event_id=%s status=%s", event.event_id, status)
    except Exception as exc:
        log.error("quarantining %s cause=%s", meta, type(exc).__name__)
        quarantine(engine, producer, msg, meta, exc)
    committed = consumer.commit(message=msg, asynchronous=False)
    if any(p.error for p in committed):
        raise RuntimeError("Offset commit failed")
