"""Redis provides a bounded wake-up hint and fixed-window write quotas."""
import logging
from time import time

import redis

from src.config import settings


client = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=4)
WAKE_LIST = "runs:wake"
logger = logging.getLogger(__name__)

QUOTA = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return count
"""


def write_allowed(key: str, limit: int, window: int = 60) -> bool:
    bucket = int(time()) // window
    return client.eval(QUOTA, 1, f"quota:{key}:{bucket}", window) <= limit


def wake_worker() -> None:
    try:
        with client.pipeline() as pipeline:
            pipeline.lpush(WAKE_LIST, "queued").ltrim(WAKE_LIST, 0, 63).execute()
    except redis.RedisError:
        logger.warning("Redis wake-up skipped. The worker also polls PostgreSQL.")
