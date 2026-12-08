# Engineering notes by phase

## 1. Schema and constraints

**Decision and trade-off.** A mutable seat row stores one hold reference and
deadline. A permanent confirmation row per event and seat enforces lifetime
uniqueness. Composite foreign keys bind both records to a seat on the same
event and order. The confirmation table rejects updates, deletes, and
truncation. A PostgreSQL partial index with a predicate such as
`expires_at > now()` is the wrong choice. The function is unsuitable for an
index predicate, and the passage of time cannot remove an index entry. A
partial index on a persisted status would work only with a write to retire an
expired hold. The seat row avoids that dependency.

**Residual risk.** Schema privileges can bypass any table-level guard.
Production should separate migration ownership from the runtime role and
limit direct writes. Avoid treating an order status field by itself as the
booking constraint.

**Interview questions.** How would you enforce a lifetime uniqueness invariant
with multiple API replicas? When is a partial unique index appropriate? Why
does the same seat number across different events require a composite key?

## 2. Transactional hold and book

**Decision and trade-off.** PostgreSQL's default READ COMMITTED isolation,
stable row-lock ordering, conditional updates and a final uniqueness
constraint are sufficient for this invariant. Hold locks the user's row for
the global quota and then seat IDs in ascending order. Checkout, cancel,
expiry, and payment lock an existing order and then its seats in the same
ascending order. Hold can replace an expired reference without locking the old
order. Every path checks affected-row counts where an allocation can fail.
Seats are held only once the whole transaction commits. For an order with
multiple seats, a savepoint undoes partial allocation.

**Residual risk.** Contention still queues on highly popular seats and on a
single user's quota row. A new path that takes the same locks in reverse order
can introduce deadlocks. A seat map is a snapshot and availability can change
while the customer decides.

**Interview questions.** Describe how opposite lock order produces a deadlock.
What happens under READ COMMITTED after waiting on a row lock? Where does this
system make the all-or-nothing guarantee? Why sample the clock after locking?

## 3. Idempotency

**Decision and trade-off.** Scope a key to the user and operation, and bind it
to a canonical request hash. The unique-key insert makes concurrent retries
wait for the winner's transaction. The response and booking write commit
together. A savepoint permits retaining a deterministic conflict while
rolling back its tentative booking changes. Replays return the original
response even after the order changes state. A rate-limited request may
receive 429 before reaching idempotency lookup.

**Residual risk.** The idempotency table grows. Any retention policy must
specify how long a client can safely replay. The UI keeps retry keys for its
current session, so a refresh after an ambiguous response calls for checking
booking history.

**Interview questions.** What happens if the server dies after the commit but
before returning 201? Why bind a key to both the caller and the request
payload? How would you design safe expiration for the key?

## 4. Payments and webhooks

**Decision and trade-off.** The provider uses the order UUID as its idempotent
payment and refund identifier. Webhooks authenticate raw request bytes and
claim their unique event ID in the order transaction. The mock has immutable
terminal payment outcomes. A late success reacquires every seat in one
transaction or persists the refund obligation for the worker. A current
customer's hold takes precedence over the older payment.

**Residual risk.** The mock omits amounts, currencies, and payment-processor
settlement behavior. A real integration needs to verify those fields and
honor the provider's event-version contract. An unreachable provider can delay
refund completion. Provider secrets must stay out of browser code.

**Interview questions.** Why does a provider event ID differ from a payment
ID? How would you resolve contradictory terminal events from a real provider?
How do you avoid an external double refund when your database commit fails?

## 5. Expiry and reconciliation

**Decision and trade-off.** Deadline checks determine eligibility on request
paths. Cleanup can lag without changing eligibility. An indexed due time and
`SKIP LOCKED` let a worker claim batches. The claim has a finite retry time,
and provider calls run outside booking transactions. Durable intent and
provider idempotency cover failures before and after a network call.
Notifications are durable by order and transition, with at-least-once logging.

**Residual risk.** A backlog can increase reconciliation latency. Sequential
provider lookups in each worker and fixed retry intervals can be expensive
during a prolonged outage. A payment that stays pending indefinitely remains
eligible for reconciliation. Operators need to monitor queue age and
provider availability.

**Interview questions.** Why can expiry correctness tolerate a dead worker?
What if a reconciliation worker dies after a claim? Where would you add
backoff, jitter, and an alert? Why can the same log message appear twice?

## 6. Load and chaos tests

**Decision and trade-off.** Pytest covers contested seats, retries, late
success, replayed callbacks, provider declines, app SIGKILL, Redis flush and
outage, and the database's permanent uniqueness guard. k6 drives competing
holds through completed payments and samples HTTP latency and booking-journey
latency. Both load variants query the independently counted order history
and check expected confirmations.

**Residual risk.** This profile measures a single machine and a mock payment
provider. It does not measure a cross-region network, PostgreSQL failover,
power loss, or sustained overload. Duplicate callback tests can expose
regressions, but the database constraint supplies the lasting uniqueness
guarantee.

**Interview questions.** Why does zero HTTP failure alone tell you little
about double bookings? How would you measure queueing under open-loop load?
Which crash boundaries should a broader chaos suite cover?

## 7. Seat grid and admin

**Decision and trade-off.** HTMX refreshes the seat grid against the same
database-backed read endpoint as the API. JWT auth scopes booking history and
restricts admin data. The admin view shows booking and failure transitions,
hold expiry counts, outstanding refunds in recent orders, and Prometheus
histograms. Redis caches the static layout, while PostgreSQL supplies current
availability on each refresh.

**Residual risk.** Polling may show outdated availability between refreshes.
The latency histogram is process-local and resets on restart. A multi-worker
deployment should scrape each process or export aggregated metrics.

**Interview questions.** Why is displayed availability advisory? What may
Redis safely cache for a booking system? How would you find rising lock
contention from production metrics?
