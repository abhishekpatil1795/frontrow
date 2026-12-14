import json
import logging
import os
import re
from uuid import uuid4

from prometheus_client import Counter, CollectorRegistry, generate_latest
from prometheus_client.core import CounterMetricFamily

from booking.db import engine, rows

log = logging.getLogger("uvicorn.error")
HOLD = Counter("frontrow_holds", "Hold request outcomes", ["outcome"])
OTP = Counter("frontrow_otp_sends", "Verification requests accepted for delivery", ["method"])


def start():
    dsn = os.getenv("SENTRY_DSN")
    if dsn:
        import sentry_sdk
        sentry_sdk.init(dsn=dsn, send_default_pii=False, traces_sample_rate=0)


def request_id(request):
    incoming = request.headers.get("x-request-id", "")
    return incoming if re.fullmatch(r"[A-Za-z0-9_-]{8,64}", incoming) else uuid4().hex


def log_request(request, route, status, elapsed, identity):
    log.info(json.dumps({"event": "http_request", "request_id": identity, "method": request.method,
                         "route": route, "status": status, "duration_ms": round(elapsed * 1000, 1)}))


class OrderCounters:
    def collect(self):
        counter = CounterMetricFamily("frontrow_orders", "Durable booking state transitions", labels=["outcome"])
        with engine.connect() as db:
            for row in rows(db, "SELECT kind,count(*) AS count FROM notifications GROUP BY kind"):
                counter.add_metric([row["kind"].lower()], row["count"])
        yield counter


def render_metrics():
    durable = CollectorRegistry()
    durable.register(OrderCounters())
    return generate_latest() + generate_latest(durable)
