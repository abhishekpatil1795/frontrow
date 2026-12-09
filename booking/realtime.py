import json
import os

from fastapi import APIRouter, HTTPException
from redis import RedisError
from redis.asyncio import Redis
from starlette.responses import StreamingResponse

from booking.optimization import redis

router = APIRouter()
stream_redis = Redis.from_url(os.getenv("REDIS_URL", "redis://redis:6379/0"),
                              decode_responses=True, socket_connect_timeout=0.25)


def seat_key(event_id):
    return f"booking:seats:{event_id}"


def channel(event_id):
    return f"booking:seat-changes:{event_id}"


def publish_seats(event_id):
    try:
        with redis.pipeline(transaction=True) as pipe:
            pipe.delete(seat_key(event_id))
            pipe.publish(channel(event_id), json.dumps({"event_id": event_id}))
            pipe.execute()
    except RedisError:
        pass


@router.get("/events/{event_id}/seats/stream")
async def stream(event_id: int):
    subscription = stream_redis.pubsub()
    try:
        await subscription.subscribe(channel(event_id))
    except RedisError:
        await subscription.aclose()
        raise HTTPException(503, "Live seat updates are unavailable") from None

    async def events():
        try:
            # Refresh once after registration to catch any change during initial load.
            yield "event: ready\ndata: {}\n\n"
            while True:
                message = await subscription.get_message(ignore_subscribe_messages=True, timeout=15)
                if message:
                    yield f"event: seats\ndata: {message['data']}\n\n"
                else:
                    yield ": heartbeat\n\n"
        except RedisError:
            return
        finally:
            await subscription.aclose()

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
