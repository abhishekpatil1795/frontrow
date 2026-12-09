import json
import os

from fastapi import HTTPException
from redis import Redis, RedisError

from booking.security import ip_key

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
    scopes = {"ip:" + ip_key(request): IP_LIMIT}
    if user_id is not None:
        scopes[f"user:{user_id}"] = USER_LIMIT
    try:
        for key, limit in scopes.items():
            if increment(keys=[f"booking:rate:{key}"], args=[WINDOW]) > limit:
                raise HTTPException(429, "Rate limit exceeded")
    except RedisError:
        return


def limit_otp(request, method):
    ip = ip_key(request)
    checks = [("otp", int(os.getenv("OTP_DAILY_IP_LIMIT", "20")), 86400)]
    if method == "demo":
        checks.append(("demo", int(os.getenv("DEMO_HOURLY_IP_LIMIT", "10")), 3600))
    try:
        for scope, limit, window in checks:
            if increment(keys=[f"booking:rate:{scope}:{ip}"], args=[window]) > limit:
                raise HTTPException(429, "Verification limit reached. Try again later.")
    except RedisError:
        raise HTTPException(503, "Verification is temporarily unavailable.") from None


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
