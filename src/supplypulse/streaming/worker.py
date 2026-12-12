"""Run one Compose-managed producer or consumer. API requests only toggle desired state."""

import argparse
import json
import logging
import os
import signal
import threading
import time
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.streaming.control import enabled
from supplypulse.streaming.events import DLT, TOPICS, generate
from supplypulse.streaming.transport import handle, publish, retry

stop = threading.Event()
log = logging.getLogger("streaming")
GROUP = "supplypulse-synthetic-v1"


def connect():
    from confluent_kafka import KafkaError, KafkaException, Producer
    from confluent_kafka.admin import AdminClient, NewTopic

    config = {"bootstrap.servers": os.environ["KAFKA_BOOTSTRAP"], "socket.timeout.ms": 10000}
    admin = AdminClient(config)
    retention = dict.fromkeys(TOPICS.values(), 3)
    retention[DLT] = 7
    topics = [NewTopic(name, 1, 1, config={"retention.ms": str(86400000 * days)}) for name, days in retention.items()]
    for f in admin.create_topics(topics, request_timeout=10).values():
        try:
            f.result(timeout=12)
        except KafkaException as exc:
            if exc.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
                raise
    producer = Producer(
        {
            **config,
            "enable.idempotence": True,
            "acks": "all",
            "message.timeout.ms": 9000,
            "request.timeout.ms": 5000,
            "message.max.bytes": 1000000,
        }
    )
    return config, producer


def heartbeat(engine, role, state, connected=True, lag=None):
    with engine.begin() as conn:
        conn.execute(
            text("""INSERT INTO serving.stream_workers(role,heartbeat,state,connected,lag)
            VALUES (:role,clock_timestamp(),:state,:connected,:lag) ON CONFLICT(role) DO UPDATE
            SET heartbeat=excluded.heartbeat,state=excluded.state,connected=excluded.connected,lag=excluded.lag"""),
            dict(role=role, state=state, connected=connected, lag=lag),
        )


def produce(engine, producer):
    interval = max(0.2, float(os.getenv("STREAM_INTERVAL", "5")))
    count = max(0, int(os.getenv("STREAM_COUNT", "0")))
    seed = int(os.getenv("STREAM_SEED", "7"))
    due = beat = 0
    with engine.connect() as lock:
        if not lock.scalar(text("SELECT pg_try_advisory_lock(7823463)")):
            raise RuntimeError("Simulator already active")
        lock.commit()
        while not stop.is_set():
            with engine.connect() as conn:
                state = conn.execute(text("SELECT * FROM serving.stream_control")).mappings().one()
            now = time.monotonic()
            if now >= beat:
                producer.list_topics(timeout=4)
                heartbeat(engine, "producer", "running" if state.running else "paused")
                beat = now + 3
            if not state.running or now < due:
                stop.wait(0.25)
                continue
            # Reuse the identity after an uncertain send or crash before accounting.
            lock.execute(text("SELECT 1"))
            lock.commit()
            uid = uuid5(NAMESPACE_URL, f"{engine.url.database}/{state.generation}/{state.sent}/{seed}")
            try:
                with engine.connect() as conn:
                    event = generate(conn, state.sent, seed, uid=uid)
                retry(lambda event=event: publish(producer, event))
            except Exception:
                with engine.begin() as conn:
                    conn.execute(text("UPDATE serving.stream_control SET send_errors=send_errors+1"))
                raise
            with engine.begin() as conn:
                conn.execute(
                    text("""UPDATE serving.stream_control SET generated=generated+1,last_sent=clock_timestamp(),
                    sent=sent+cast(generation=:gen AS int),
                    running=running AND NOT (generation=:gen AND :limit_n>0 AND sent+1>=:limit_n)"""),
                    {"gen": state.generation, "limit_n": count},
                )
            due = time.monotonic() + interval
            beat = 0


def consume(engine, config, producer):
    from confluent_kafka import Consumer

    consumer = Consumer(
        {
            **config,
            "group.id": GROUP,
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
            "enable.auto.offset.store": False,
            "max.poll.interval.ms": 180000,
        }
    )
    consumer.subscribe(list(TOPICS.values()))
    beat = 0
    try:
        while not stop.is_set():
            msg = consumer.poll(0.5)
            if msg is not None:
                if msg.error():
                    raise RuntimeError(str(msg.error()))
                handle(engine, consumer, producer, msg)
            if time.monotonic() >= beat:
                assigned = consumer.assignment()
                consumer.list_topics(timeout=4)
                lag = 0
                for part in consumer.committed(assigned, timeout=3) if assigned else []:
                    low, high = consumer.get_watermark_offsets(part, timeout=3)
                    lag += max(0, high - max(low, part.offset))
                heartbeat(engine, "consumer", "listening" if assigned else "joining", lag=lag if assigned else None)
                beat = time.monotonic() + 3
    finally:
        consumer.close()


class JsonLog(logging.Formatter):
    def format(self, record):
        return json.dumps(dict(level=record.levelname, message=super().format(record)))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=["producer", "consumer"])
    role = parser.parse_args().role
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLog())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    if not enabled():
        raise RuntimeError("Requires an enabled demo stream database")
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    engine = get_engine()
    with engine.connect() as conn:
        if not conn.scalar(
            text("""SELECT EXISTS(SELECT 1 FROM dwh.erp_ingestion_registry
                WHERE source_system='synthetic_demo_restore' AND entity_type='demo_snapshot'
                AND status='SUCCESS')""")
        ):
            raise RuntimeError("Restore the packaged synthetic portfolio before starting streaming")
    producer = None
    try:
        config, producer = retry(connect)
        if role == "producer":
            produce(engine, producer)
        else:
            consume(engine, config, producer)
    finally:
        if producer is not None:
            producer.flush(10)
        heartbeat(engine, role, "stopped", False)
        engine.dispose()


if __name__ == "__main__":
    main()
