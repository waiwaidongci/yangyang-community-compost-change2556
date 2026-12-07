"""Lease jobs from PostgreSQL. A Redis hint reduces idle latency."""
import logging
import signal
from pathlib import Path
from threading import Event
from time import time

import redis
from psycopg import OperationalError
from psycopg_pool import PoolTimeout

from src.cache import WAKE_LIST, client
from src.database import pool
from src.services.compute import process_one


heartbeat = Path("/tmp/worker-heartbeat")
stop = Event()
logger = logging.getLogger(__name__)


def tick():
    # Replace atomically so the health probe cannot read a partially written heartbeat.
    temporary = heartbeat.with_suffix(".tmp")
    temporary.write_text(str(time()), encoding="utf-8")
    temporary.replace(heartbeat)


def idle():
    try:
        client.blpop(WAKE_LIST, timeout=2)
    except redis.RedisError:
        stop.wait(2)


def main():
    logging.basicConfig(level=logging.INFO)
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    pool.open(wait=True)
    try:
        while not stop.is_set():
            try:
                processed = process_one()
                tick()
                if not processed:
                    idle()
            except (OperationalError, PoolTimeout):
                logger.warning("Database unavailable. Worker will retry.", exc_info=True)
                stop.wait(2)
    finally:
        heartbeat.unlink(missing_ok=True)
        client.close()
        pool.close()


if __name__ == "__main__":
    main()
