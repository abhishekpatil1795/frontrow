# Load-test report

Measured on 8 December 2026, around 15:20 IST. Each measured run completed
300 booking journeys with 50 k6 virtual users. Both runs recorded zero
duplicate confirmed bookings in PostgreSQL.

| Metric | Baseline | Redis flush |
| --- | ---: | ---: |
| Run duration | 38.734 s | 45.024 s |
| Confirmed bookings | 300 | 300 |
| Permanent seat confirmations | 300 | 300 |
| Booking throughput | 7.75 bookings/s | 6.66 bookings/s |
| HTTP requests | 5,380 | 5,362 |
| HTTP throughput | 138.90 requests/s | 119.09 requests/s |
| HTTP p50 | 277.52 ms | 339.36 ms |
| HTTP p95 | 575.07 ms | 675.87 ms |
| HTTP p99 | 1,006.92 ms | 923.25 ms |
| Booking journey p50 | 6,081.00 ms | 7,273.00 ms |
| Booking journey p95 | 7,570.25 ms | 8,285.30 ms |
| Booking journey p99 | 9,128.19 ms | 8,640.70 ms |
| Unexpected HTTP error rate | 0 / 5,380 (0%) | 0 / 5,362 (0%) |
| Failed k6 checks | 0 / 1,200 | 0 / 1,200 |
| Redis `FLUSHDB` commands acknowledged | 0 | 46 |
| Rows returned by the invariant query | 0 | 0 |

One journey sends two simultaneous holds with different keys for one seat
and expects HTTP 201 and 409. It checks out the winning order, schedules a
successful mock payment, and polls booking history at 100 ms intervals until
the order appears as confirmed. A journey's latency starts before the hold
requests and includes the payment and confirmation wait. HTTP latency and
request throughput include the hold, checkout, provider-control and history
requests issued by k6. Provider-to-app callbacks, worker traffic and health
checks are outside that HTTP sample. The 300 expected hold conflicts in each
run count as successful protocol responses. Booking throughput is measured
confirmed journeys divided by the k6 run duration.

The Redis run's first acknowledged flush occurred after the runner observed
two confirmations and before it next observed seven. The last flush call
bracketed confirmations 299 and 300. The independent
[invariant query](load/invariant.sql) counts confirmed orders by seat, then the
runner also checks the total number of permanent seat confirmations for the
run's event. Every booking in both workloads secured one seat.

## Hardware and conditions

- One KVM cloud VM. The guest identified the CPU as an AMD EPYC 7763 64-Core
  Processor and exposed 3 logical CPUs on x86-64. The app container reported a
  cgroup quota of 200,000 microseconds per 100,000-microsecond period and an
  8,589,934,592-byte memory ceiling. Docker reported 10,452,434,944 bytes of
  guest RAM. No additional CPU or RAM limits were set in Compose.
- Linux 6.18.64, Docker 29.9.2, Compose v2.40.3, k6 v1.2.3
  (linux/amd64), Python 3.12.16 in the app, PostgreSQL 16.16, Redis 7.4.12.
- The app, worker, database, Redis, provider and k6 shared the VM. The driver
  ran from the host shell. k6 used the Compose bridge to contact the app and
  provider. Each service ran one container. Uvicorn ran one API process with
  a 12-connection SQLAlchemy pool and a 2,048 connection backlog. The worker
  ran concurrently with the app.
- The hold deadline was 300 seconds, with a maximum of six live held seats
  per user. Both rate limits were set to 100,000 per minute for load. The mock
  used its default zero callback delay and one callback per success.
- Each run seeded a fresh 300-seat event and 50 users, with one user per
  virtual user. The integration suite had already run. Baseline ran first,
  followed by Redis flush on the same stack. There was no separate warm-up
  interval. The load executor used 300 shared iterations and a two-minute
  maximum duration.
- Application image digest `sha256:dfe8ca458db9e0d6d78bc9b96151fe9cd4f7f26240ceb90c5fd9b889dd4fde98`.
  PostgreSQL image digest `sha256:a0aa83bb6b608d6d3471e79745b6be0fd25f09d1ae6a2ad87bb4b0074816ffbf`.
  Redis image digest `sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe`.
  k6 image digest `sha256:4f82892217f3110cb233e2b2622bcc97fabc70f14bd241fbfbfe7305105c68aa`.

This is one run per condition on a shared compute budget. The differences
are observations from those runs. They cannot isolate the effect of Redis or
establish a production capacity target. See [README.md](README.md) for the
exact commands. The runner writes raw k6 output and JSON, including observed
flush windows, to `load/raw/`.

## Automated correctness checks

The local pytest run passed all 10 tests in 73.47 seconds. The 500-request
single-seat test observed one HTTP 201 and 499 HTTP 409 responses, then
confirmed the winning order. Twenty concurrent copies of each idempotent
request returned one original hold and one original checkout result. The
suite also verified atomic holds, the seat quota, payment callback replay and
ordering, payment decline, both late-payment outcomes, hold cancellation,
expiry cleanup, SIGKILL after durable checkout, Redis outage, and the database
constraints. A headless browser smoke run verified the demo and admin flows. Both
10-user, 60-journey CI load profiles also passed locally with zero
invariant violations.
