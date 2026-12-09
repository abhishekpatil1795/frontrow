# Deploy Frontrow on Render and Neon

The Render web service serves the booking page and API over HTTPS. Neon supplies
PostgreSQL, and Render Key Value supplies the disposable Redis cache. The mock
payment service and worker run alongside the API. The provider binds to loopback
and stores its payment records and callback queue in a dedicated Neon schema.

1. Create a Neon project. Copy the **direct** connection string from the Connect
   dialog and retain `sslmode=require` and the rest of its query parameters.
   The app accepts the `postgresql://` string as supplied. Leave database
   credentials out of the repository.
2. Put the project at the root of a GitHub repo you control. In Render, create a
   Blueprint from that repository. Supply the Neon connection string for
   `DATABASE_URL` when prompted. The Blueprint generates the admin password
   and signing secrets.
3. After deployment, use the HTTPS URL Render assigns to the web service.
   The homepage opens on Frontrow’s sign-in screen. **Try demo sign-in** lets
   visitors verify a temporary demo identity. The seeded admin can use **I
   already use a password** with username `admin` and the initial
   `ADMIN_PASSWORD` in the service environment.
4. To use your domain, add it under the Render web service's **Custom Domains**
   settings and apply the DNS records Render gives you. Verify the domain over
   HTTPS, then share that URL.

The Blueprint uses a free Render web service and private Key Value instance.
Render may spin down the web service during inactivity, causing a cold start.
The expiry, notification, and reconciliation jobs resume after wake-up. Booking
eligibility still uses PostgreSQL deadlines on every request, and the provider's
payment and callback state survives instance restarts. The app applies Alembic
migrations before starting its processes.

## Optional live integrations

Set these secrets in the web service environment. `PUBLIC_SITE_URL` can provide
the canonical HTTPS origin for a custom domain. The default origin on Render
comes from `RENDER_EXTERNAL_URL`.

| Method | Environment variables | Provider setup |
| --- | --- | --- |
| Email OTP | `RESEND_API_KEY`, `OTP_EMAIL_FROM` | Verify the sender domain in Resend. |
| SMS OTP | `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM` | Configure an SMS-capable sender for the destinations you support. |
| Google | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Add the deployed origin plus `/auth/wizard/google/callback` as an authorized redirect URI. The Google account's verified identity completes sign-in. |
| Stripe Checkout | `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | Register `/webhooks/stripe` for `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed` and `checkout.session.expired`. Verify with a Stripe test-mode account before enabling live payments. |

Without these credentials, the walkthrough uses a clearly labeled demo code and
a simulated payment. Set `DEMO_LOGIN_ENABLED=false` after enabling at least one
real sign-in method if visitors should use verified contacts only. Set
`DEMO_PAYMENT_ENABLED=false` to disable browser-driven mock charges. The mock
provider control API remains reachable only from the Render web container.


## Runtime hardening

`APP_ENV=dev` enables local defaults. Every other value requires non-default
`JWT_SECRET`, `WEBHOOK_SECRET`, `PROVIDER_TOKEN` and `ADMIN_PASSWORD`.
Production starts with demo login, demo payments, and interactive API docs
disabled by default. Enable those features explicitly only for a suitable
environment. Set `ENABLE_DOCS=true` when the API schema should be available.

Rate limits use the socket peer unless forwarding is explicitly configured.
Launch Uvicorn with `--no-proxy-headers` so the app can validate the original
peer. Set `FORWARDED_ALLOW_IPS` to the trusted proxy CIDRs and
`TRUSTED_PROXY_COUNT` to the number of trusted entries at the right-hand end
of `X-Forwarded-For`. For a Render edge that guarantees one appended client
entry and prevents direct instance access, use `TRUSTED_PROXY_COUNT=1` and
verify the observed client address before permitting a wildcard peer. Leave
forwarding disabled on any listener that clients can reach directly.

An OTP outage is fail-closed. Configure Redis before enabling contact
verification. `OTP_DAILY_IP_LIMIT`, `DEMO_HOURLY_IP_LIMIT`, and
`OTP_MOBILE_COUNTRY_CODES` control verification sends. The existing
Redis rate-limit availability policy continues to apply to other routes.
