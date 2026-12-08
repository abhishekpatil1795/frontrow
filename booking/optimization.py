import hashlib
import json
import os

from fastapi import HTTPException
from redis import Redis, RedisError

redis = Redis.from_url(os.getenv("REDIS_URL", "redis://redis:6379/0"), decode_responses=True,
                       socket_timeout=0.15, socket_connect_timeout=0.15, retry_on_timeout=False)
WINDOW = 60
USER_LIMIT = int(os.getenv("USER_RATE_LIMIT", "60"))
IP_LIMIT = int(os.getenv("IP_RATE_LIMIT", "180"))
increment = redis.register_script("""
    local count = redis.call('INCR', KEYS[1])
    if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
    return count
""")


def rate_limit(request, user_id=None):
    ip = request.client.host if request.client else "unknown"
    scopes = {"ip:" + hashlib.sha256(ip.encode()).hexdigest(): IP_LIMIT}
    if user_id is not None:
        scopes[f"user:{user_id}"] = USER_LIMIT
    try:
        for key, limit in scopes.items():
            if increment(keys=[f"booking:rate:{key}"], args=[WINDOW]) > limit:
                raise HTTPException(429, "Rate limit exceeded")
    except RedisError:
        return


def seat_layout(event_id, load):
    key = f"booking:layout:{event_id}"
    try:
        data = redis.get(key)
        if data is not None:
            return json.loads(data)
    except (RedisError, ValueError):
        pass
    layout = load()
    try:
        if layout:
            redis.setex(key, 60, json.dumps(layout))
    except RedisError:
        pass
    return layout
