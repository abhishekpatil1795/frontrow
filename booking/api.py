import hmac
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, Histogram
from pydantic import BaseModel, Field, ValidationError

from booking import admin_catalog, catalog, observability, orders, pagination, pricing, realtime, refunds, stripe_checkout, tickets, waitlist, wizard_auth
from booking.auth import admin_only, identity, password_hash, token, verify_password
from booking.config import DEV, flag, validate_secrets
from booking.db import engine, rows, sql
from booking.optimization import cached_json, rate_limit
from booking.payment import ProviderEvent, provider, signature, webhook
from booking.security import SECURITY_HEADERS, ip_key

@asynccontextmanager
async def lifespan(_):
    validate_secrets()
    observability.start()
    yield


docs = DEV or flag("ENABLE_DOCS")
app = FastAPI(title="Frontrow booking", lifespan=lifespan,
              docs_url="/docs" if docs else None, redoc_url="/redoc" if docs else None,
              openapi_url="/openapi.json" if docs else None)
app.include_router(catalog.router)
app.include_router(admin_catalog.router)
app.include_router(realtime.router)
app.include_router(refunds.router)
app.include_router(tickets.router)
app.include_router(waitlist.router)
app.include_router(wizard_auth.router)
STATIC = Path(__file__).with_name("static")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
DEMO_PAYMENT_ENABLED = flag("DEMO_PAYMENT_ENABLED", DEV)
User = Annotated[dict, Depends(identity)]
Admin = Annotated[dict, Depends(admin_only)]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]
latency = Histogram("booking_http_duration_seconds", "HTTP request latency", ["route", "status"])


@app.middleware("http")
async def measure(request, call_next):
    start = time.monotonic()
    status = 500
    trace = observability.request_id(request)
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers.update(SECURITY_HEADERS)
        response.headers["X-Request-ID"] = trace
        if request.url.path.startswith("/auth/"):
            response.headers["Cache-Control"] = "no-store"
        return response
    finally:
        route = getattr(request.scope.get("route"), "path", "unmatched")
        elapsed = time.monotonic() - start
        latency.labels(route, status).observe(elapsed)
        observability.log_request(request, route, status, elapsed, trace)


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=60, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=128)


class Hold(BaseModel):
    seat_ids: list[Annotated[int, Field(gt=0, le=2147483647)]] = Field(min_length=1, max_length=100)


class Checkout(BaseModel):
    meal: Literal["none", "popcorn", "combo"] = "none"
    promo: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{1,24}$")

    @property
    def code(self):
        return self.promo.upper() if self.promo else None


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(Path(__file__).with_name("index.html"))


@app.get("/booking-options")
def booking_options():
    return {"demo_payment_enabled": DEMO_PAYMENT_ENABLED, "stripe_enabled": stripe_checkout.ENABLED}


@app.get("/health")
def health():
    with engine.connect() as db:
        sql(db, "SELECT 1")
    return {"ok": True}


@app.post("/auth/register", status_code=201)
def register(credentials: Credentials, request: Request):
    if not DEV:
        raise HTTPException(404)
    rate_limit(request)
    digest = password_hash(credentials.password)
    with engine.begin() as db:
        user_id = sql(db, """
            INSERT INTO users (username, password_hash) VALUES (:username, :digest)
            ON CONFLICT DO NOTHING RETURNING id
        """, username=credentials.username, digest=digest).scalar_one_or_none()
        if user_id is None:
            raise HTTPException(409, "Username already exists")
    return {"access_token": token(user_id, False)}


@app.post("/auth/login")
def login(credentials: Credentials, request: Request):
    rate_limit(request)
    with engine.connect() as db:
        user = sql(db, "SELECT * FROM users WHERE username = :name",
                   name=credentials.username).mappings().one_or_none()
    if not verify_password(credentials.password, user["password_hash"] if user else None) or not user:
        raise HTTPException(401, "Invalid credentials")
    return {"access_token": token(user["id"], user["is_admin"])}


@app.get("/events")
def events():
    with engine.connect() as db:
        return [dict(r) for r in rows(db, "SELECT id, name FROM events ORDER BY id")]


def read_seats(event_id):
    with engine.connect() as db:
        states = rows(db, """
            WITH db_time AS MATERIALIZED (SELECT clock_timestamp() AS now)
            SELECT s.id, s.seat_class, l.column_count, l.row_count,
                   COALESCE(sc.ticket_paise,0) * CASE s.seat_class
                     WHEN 'premium' THEN 120 WHEN 'recliner' THEN 150 ELSE 100 END / 100 AS price_paise,
                   CASE
                       WHEN c.seat_id IS NOT NULL THEN 'BOOKED'
                       WHEN s.expires_at > db_time.now THEN 'HELD'
                       ELSE 'AVAILABLE' END AS state,
                   CASE WHEN c.seat_id IS NULL AND s.expires_at > db_time.now THEN s.expires_at END AS expires_at
            FROM seats s JOIN events e ON e.id=s.event_id JOIN layouts l ON l.id=e.layout_id
            LEFT JOIN screenings sc ON sc.event_id=e.id CROSS JOIN db_time
            LEFT JOIN confirmed_seats c ON (c.event_id, c.seat_id) = (s.event_id, s.id)
            WHERE s.event_id = :event ORDER BY s.id
        """, event=event_id)
    return [{**seat, "expires_at": seat["expires_at"].isoformat() if seat["expires_at"] else None}
            for seat in states]


@app.get("/events/{event_id}/seats")
def seats(event_id: int, request: Request):
    grid = cached_json(realtime.seat_key(event_id), 1, lambda: read_seats(event_id))
    headers = {"Vary": "HX-Request", "Cache-Control": "no-store"}
    if request.headers.get("HX-Request") == "true":
        return HTMLResponse(render_seat_grid(grid), headers=headers)
    return JSONResponse(grid, headers=headers)


def render_seat_grid(grid):
    fragments = []
    columns = grid[0]["column_count"] if grid else 8
    for offset in range(0, len(grid), columns):
        row = grid[offset:offset + columns]
        row_name = chr(65 + offset // columns)
        fragments.append(f'<div class="seat-row layout-{columns}"><span class="row-name" aria-hidden="true">{row_name}</span>')
        for index, seat in enumerate(row):
            column = index + 2 + (index >= columns // 2)
            label = f"{row_name}{index + 1}"
            state = seat["state"]
            seat_class = seat["seat_class"]
            pressed = 'aria-pressed="false"' if state == "AVAILABLE" else ""
            fragments.append(
                f'<button type="button" class="seat seat-column-{column}" '
                f'data-seat="{seat["id"]}" data-label="{label}" data-state="{state}" '
                f'data-seat-class="{seat_class}" data-price="{seat["price_paise"]}" '
                f'title="{seat_class.title()} · ₹{seat["price_paise"] / 100:g}" '
                f'aria-label="Seat {label}, {state.lower()}" {pressed}>'
                f'{index + 1}</button>'
            )
        fragments.append(f'<span class="row-name row-end" aria-hidden="true">{row_name}</span></div>')
    return "".join(fragments)


@app.post("/events/{event_id}/holds", status_code=201)
def hold(event_id: int, payload: Hold, user: User, key: Key, request: Request):
    rate_limit(request, user["id"])
    seats = sorted(payload.seat_ids)
    if len(set(seats)) != len(seats):
        raise HTTPException(422, "Duplicate seat IDs")
    status, body = orders.idempotent(
        user["id"], "hold", key, [event_id, seats],
        lambda db: orders.hold(db, user["id"], event_id, seats, ip_key(request)),
    )
    if status == 201:
        realtime.publish_seats(event_id)
    observability.HOLD.labels("held" if status == 201 else "conflict" if status == 409 else "rejected").inc()
    return JSONResponse(dict(sorted(body.items())), status_code=status)


@app.post("/orders/{order_id}/checkout", status_code=202)
def checkout(order_id: UUID, user: User, key: Key, request: Request, payload: Checkout | None = None):
    rate_limit(request, user["id"])
    meal = payload.meal if payload else "none"
    code = payload.code if payload else None
    payment_kind = "stripe" if stripe_checkout.ENABLED else "mock"
    fingerprint = [str(order_id), meal, code] if code else [str(order_id), meal] if meal != "none" else str(order_id)
    status, body = orders.idempotent(
        user["id"], "checkout", key, fingerprint,
        lambda db: orders.checkout(db, user["id"], order_id, meal, payment_kind, code),
    )
    if status == 202 and body.get("payment_kind", "mock") == "mock":
        provider("PUT", f"/payments/{order_id}")
    return JSONResponse(dict(sorted(body.items())), status_code=status)


@app.post("/orders/{order_id}/quote")
def quote(order_id: UUID, user: User, payload: Checkout):
    with engine.begin() as db:
        order = orders.lock_order(db, order_id)
        if not order or order["user_id"] != user["id"]:
            raise HTTPException(404, "Order not found")
        if order["status"] != "PENDING_PAYMENT" or order["expires_at"] <= orders.database_time(db):
            raise HTTPException(409, "The seat hold has expired")
        return pricing.quote(db, order, payload.meal, payload.code)


@app.post("/orders/{order_id}/payment-link")
def payment_link(order_id: UUID, user: User, request: Request):
    rate_limit(request, user["id"])
    order = stripe_checkout.active_order(order_id, user["id"])
    if not order:
        raise HTTPException(409, "This order has no active payment hold.")
    url = stripe_checkout.checkout_link(order)
    if not url:
        raise HTTPException(503, "Unable to open checkout. Try again if the hold is still active.")
    return {"url": url}


@app.post("/webhooks/stripe", status_code=204)
async def stripe_callback(request: Request):
    event = stripe_checkout.authentic_event(await request.body(), request.headers.get("stripe-signature", ""))
    if not event:
        raise HTTPException(401, "Invalid Stripe signature")
    if not await run_in_threadpool(stripe_checkout.webhook, event):
        raise HTTPException(422, "Payment details did not match the order")
    return Response(status_code=204)


@app.post("/orders/{order_id}/demo-payment", status_code=202)
def demo_payment(order_id: UUID, user: User, request: Request):
    if not DEMO_PAYMENT_ENABLED:
        raise HTTPException(404)
    rate_limit(request, user["id"])
    with engine.connect() as db:
        order = sql(db, """
            SELECT status, cancelled_at, refund_due
            FROM orders WHERE id = :id AND user_id = :user AND checkout_started_at IS NOT NULL
              AND payment_kind = 'mock'
        """, id=order_id, user=user["id"]).mappings().one_or_none()
    if not order:
        raise HTTPException(404, "Payment intent not found")
    if order["status"] == "CONFIRMED":
        return {"accepted": True}
    if order["status"] not in {"PENDING_PAYMENT", "EXPIRED"} or order["cancelled_at"] or order["refund_due"]:
        raise HTTPException(409, "This order cannot take a demo payment")
    result = provider("POST", f"/control/{order_id}", json={"status": "succeeded"})
    if not result:
        raise HTTPException(503, "The mock payment service is unavailable. Try again.")
    return {"accepted": True}


@app.post("/orders/{order_id}/cancel")
def cancel(order_id: UUID, user: User, request: Request):
    rate_limit(request, user["id"])
    with engine.begin() as db:
        status, body = orders.cancel(db, user["id"], order_id)
        event = sql(db, "SELECT event_id FROM orders WHERE id=:id", id=order_id).scalar_one() if status == 200 else None
    if event is not None:
        realtime.publish_seats(event)
    return JSONResponse(dict(sorted(body.items())), status_code=status)


@app.get("/orders")
def history(user: User, response: Response, cursor: str | None = Query(None, max_length=128),
            limit: int = Query(25, ge=1, le=50)):
    before = pagination.decode_cursor(cursor)
    with engine.connect() as db:
        records = orders.history(db, user["id"], limit=limit + 1, **before)
    items, next_cursor = pagination.page(records, limit)
    if next_cursor:
        response.headers["X-Next-Cursor"] = next_cursor
    return [dict(r) for r in items]


@app.get("/orders/{order_id}")
def order_detail(order_id: UUID, user: User):
    with engine.connect() as db:
        record = orders.history(db, user["id"], order_id=order_id, limit=1)
    if not record:
        raise HTTPException(404, "Order not found")
    return dict(record[0])


@app.post("/webhooks/payment", status_code=204)
async def callback(request: Request, x_signature: Annotated[str, Header()] = ""):
    raw = await request.body()
    if not hmac.compare_digest(signature(raw).encode(), x_signature.encode()):
        raise HTTPException(401, "Invalid signature")
    try:
        event = ProviderEvent.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(422, "Invalid provider event") from None
    if not await run_in_threadpool(webhook, event):
        raise HTTPException(404, "Payment intent not found")
    return Response(status_code=204)


@app.get("/admin/stats")
def stats(_: Admin, cursor: str | None = Query(None, max_length=128),
          limit: int = Query(25, ge=1, le=50)):
    before = pagination.decode_cursor(cursor)
    with engine.connect() as db:
        totals = rows(db, """
            SELECT kind AS status, count(*) AS count FROM notifications GROUP BY kind ORDER BY kind
        """)
        recent = rows(db, """
            SELECT id, event_id, user_id, status, refund_due, created_at FROM orders
            WHERE status <> 'PENDING_PAYMENT'
              AND (CAST(:before AS timestamptz) IS NULL OR (created_at,id) < (:before,:before_id))
            ORDER BY created_at DESC, id DESC LIMIT :limit
        """, limit=limit+1, **before)
        expiries = sql(db, """
            SELECT count(*) FROM orders o JOIN notifications n ON n.order_id = o.id
            WHERE n.kind = 'EXPIRED' AND o.cancelled_at IS NULL AND o.expires_at <= n.created_at
        """).scalar_one()
        metrics = sql(db, """
            SELECT COALESCE(sum(total_paise) FILTER (WHERE status='CONFIRMED' AND NOT refund_due),0) AS revenue_paise,
                   count(*) FILTER (WHERE refund_due) AS refunds_due,
                   count(*) FILTER (WHERE status='FAILED') AS failed_payments,
                   (SELECT count(*) FROM confirmed_seats) AS occupied_seats,
                   (SELECT count(*) FROM seats) AS seats
            FROM orders
        """).mappings().one()
    items, next_cursor = pagination.page(recent, limit)
    return {"overview": dict(metrics), "transitions": [dict(r) for r in totals], "hold_expiries": expiries,
            "recent_orders": [dict(r) for r in items], "next_cursor": next_cursor}


@app.get("/metrics")
def metrics(request: Request):
    authorization = request.headers.get("Authorization", "")
    kind, _, bearer = authorization.partition(" ")
    scrape = os.getenv("METRICS_BEARER_TOKEN", "")
    if kind.lower() != "bearer" or not bearer:
        raise HTTPException(401, "Bearer token required")
    if not scrape or not hmac.compare_digest(bearer.encode(), scrape.encode()):
        admin_only(identity(bearer))
    return Response(observability.render_metrics(), media_type=CONTENT_TYPE_LATEST)
