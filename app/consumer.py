"""Kafka consumer: reads 'paste-views' events and increments pastes.views in Postgres."""
import json
import logging
import os
import time
from collections import Counter

import psycopg2
from kafka import KafkaConsumer

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("consumer")


def connect_db():
    while True:
        try:
            return psycopg2.connect(host=os.environ.get("DB_HOST", "localhost"), dbname="pastebin",
                                    user="pastebin", password=os.environ.get("DB_PASSWORD", "pastebin"))
        except Exception as e:
            log.warning("db not ready: %s", e)
            time.sleep(2)


def connect_kafka():
    while True:
        try:
            return KafkaConsumer("paste-views", group_id="view-counter",
                                 bootstrap_servers=os.environ.get("KAFKA_HOST", "localhost:9092"),
                                 value_deserializer=lambda b: json.loads(b),
                                 auto_offset_reset="earliest", enable_auto_commit=False,
                                 session_timeout_ms=30000, heartbeat_interval_ms=5000)
        except Exception as e:
            log.warning("kafka not ready: %s", e)
            time.sleep(2)


def main():
    db, consumer = connect_db(), connect_kafka()
    log.info("consumer started")
    while True:
        # take a batch, count views per paste, write once per paste, then commit offsets
        batch = consumer.poll(timeout_ms=1000, max_records=500)
        counts = Counter(m.value["id"] for msgs in batch.values() for m in msgs)
        if not counts:
            continue
        with db, db.cursor() as cur:
            for pid, n in counts.items():
                cur.execute("UPDATE pastes SET views = views + %s WHERE id = %s", (n, pid))
        consumer.commit()  # after the DB write: at-least-once
        log.info("counted %d views for %d pastes", sum(counts.values()), len(counts))


if __name__ == "__main__":
    main()
