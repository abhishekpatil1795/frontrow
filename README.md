# Frontrow ticket booking

FastAPI serves a guided booking flow and an HTMX seat grid. PostgreSQL owns
account verification, showtimes, orders, seat holds, confirmations and
idempotency records. Redis caches seat layout and applies rate limits. The mock
payment provider uses a dedicated PostgreSQL schema in Compose and on hosted deployments. A configured Stripe Checkout account can process real payments.

## Run locally

```sh
docker compose up --build
```

Open `http://localhost:3000/` and choose **Try demo sign-in**. Enter the practice
code shown on the verification screen. Choose a city, movie or live show,
venue, date, time and format. Select seats to preview the screen from their
perspective, hold the seats, choose an optional snack, and select **Pay in
demo**. Confirmation appears in the booking flow.

The catalog contains fictional listings in Mumbai, Bengaluru and New Delhi.
It maintains a rolling seven-day calendar in India Standard Time. The 3D seat
preview illustrates the seating angle. The catalog and visualization represent
a demonstration rather than a venue inventory integration.

The API docs are at `http://localhost:3000/docs`. Use **I already use a
password** to sign in as `admin` / `admin-booking` locally. Default local
credentials and signing keys are for development.

To drive mock callbacks yourself, hold seats and call
`POST /orders/{id}/checkout` with the user's token and an idempotency key.
The loopback provider at `http://localhost:3101` accepts callback scenarios
through its control endpoint. This example schedules three deliveries after
two seconds.

```sh
curl -fsS -X POST "http://localhost:3101/control/$ORDER_ID" \
  -H 'Content-Type: application/json' \
  -H 'X-Provider-Token: local-provider-control' \
  -d '{"status":"succeeded","delay":2,"copies":3}'
```

Use `failed` to decline a payment or `pending` to emit an earlier state after
success. `copies: 0` updates the provider state without scheduling a callback,
which exercises reconciliation. Delay controls delivery timing. To simulate a
payment that succeeds after expiry, wait past the hold deadline before
submitting `succeeded`. The local demo defaults to a 300-second hold and six
live seats per user. The provider control endpoint is published to loopback.

## Architecture

```mermaid
flowchart LR
    Browser["HTMX page / API client"] --> API["FastAPI"]
    API --> PG[("PostgreSQL")]
    API -. layout and rate limits .-> Redis[("Redis")]
    API --> Provider["Mock payment service"]
    Provider --> PDB[("SQLite or PostgreSQL")]
    Provider -->|signed webhook| API
    Browser -. optional hosted checkout .-> Stripe
    Stripe -. signed webhook .-> API
    Worker["Expiry, reconciliation, notifications"] --> PG
    Worker -->|status and idempotent refund| Provider
```

```mermaid
stateDiagram-v2
    state Seat {
        [*] --> AVAILABLE
        AVAILABLE --> HELD: Atomic hold
        HELD --> AVAILABLE: Deadline or cancel
        HELD --> BOOKED: Successful payment owns live hold
        AVAILABLE --> BOOKED: Late payment reclaims all seats
    }
    state Order {
        [*] --> PENDING_PAYMENT
        PENDING_PAYMENT --> CONFIRMED: Provider success and all seats won
        PENDING_PAYMENT --> FAILED: Provider failure
        PENDING_PAYMENT --> EXPIRED: Deadline or cancel
        EXPIRED --> CONFIRMED: Uncancelled late success and all seats won
        EXPIRED --> FAILED: Provider reports failure on uncancelled order
        EXPIRED --> REFUNDED: Successful payment cannot book and refund acknowledged
    }
```

An order is created when the hold succeeds. Checkout records the payment intent
without extending the hold. A late success can confirm from `EXPIRED` while every seat is still available
and the screening is upcoming. A successful payment on a cancelled order or
a screening that has started is refunded. While a refund is outstanding, the order is `EXPIRED` with
`refund_due = true`. Admin can see the outstanding obligation.

## Failure scenarios and how the system handles each

| Scenario | Handling |
| --- | --- |
| Two customers request the same seat | PostgreSQL serializes their seat-row locks. The loser gets HTTP 409. A permanent primary key on `confirmed_seats(event_id, seat_id)` protects the final allocation. |
| Multi-seat request meets one occupied seat | The transaction rolls back the hold or the tentative confirmation for every seat. A successful payment that cannot win every seat schedules a full refund. |
| Deadline passes while a request waits for locks | The transaction samples `clock_timestamp()` after acquiring the relevant locks. Seat-map reads derive live holds from the database clock. |
| Client retries after a lost response | The unique idempotency key, request fingerprint, and response are committed with the order change. A reused key with different input returns 409. |
| Provider sends repeated or stale callbacks | HMAC covers the raw request body. A unique provider event ID deduplicates deliveries. An order lock serializes processing, and stale pending events leave a terminal outcome intact. |
| Provider succeeds after expiry | Booking succeeds only if every seat is still free. A live replacement hold or permanent confirmation blocks it. The refund obligation persists until the provider acknowledges refund. |
| App dies during checkout | The durable checkout intent lets reconciliation create or look up the same provider payment ID. A retry returns the recorded 202 and the provider creates one payment per order. |
| App dies after refund at the provider | Reconciliation repeats the refund with the same provider payment ID. The provider returns the existing refund and PostgreSQL records `REFUNDED`. |
| Expiry or notification worker stops | Allocation and reads continue to enforce deadlines. Work resumes from PostgreSQL. Log notifications can repeat after a crash between the log line and commit. |
| Redis is flushed or unavailable | Cached layout rebuilds and counters reset. Rate limiting fails open during an outage. PostgreSQL continues to enforce the seat quota, expiry, and allocation. |

## Test and reproduce

Start the isolated local test stack with high rate limits so the contention
tests reach PostgreSQL. The test override publishes PostgreSQL to loopback;
run these commands on a test instance. Stop any demo stack using ports 3000
and 3101 before starting the test stack. Pytest intentionally sends SIGKILL to
the app container and pauses Redis and the worker during specific tests.

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
export APP_ENV=dev
export DATABASE_URL=postgresql+psycopg://booking:booking@127.0.0.1:5433/booking
export IP_RATE_LIMIT=100000 USER_RATE_LIMIT=100000
docker compose -f compose.yaml -f compose.test.yaml up -d --build --wait
python -m pytest -q
python -m load.run --vus 50 --iterations 300
python -m load.run --vus 50 --iterations 300 --flush
```

On a proxy-backed build host, provide a trusted CA bundle with
`docker build --secret id=proxy_ca,src=/path/to/ca-bundle.pem -t ticket-booking:local .`
and use `up --no-build`. The build secret is used for package installation.

Each load run seeds fresh seats and independently checks order history with
[load/invariant.sql](load/invariant.sql), then verifies the count in the
permanent confirmation table. The runner fails on a missing booking, a
duplicate, or a bad k6 threshold. GitHub Actions uses the same integration suite
and smaller k6 runs. See [LOAD-TEST-REPORT.md](LOAD-TEST-REPORT.md) for the
measured figures and [PHASES.md](PHASES.md) for implementation notes and interview
questions.

## Public deployment

Use the [Render and Neon deployment guide](deploy/README.md) to publish Frontrow
under a Render URL or your own domain.
