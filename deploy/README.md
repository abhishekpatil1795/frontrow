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
   The homepage is public. Visitors can browse the seat map without an account
   and create an application account to book. The seeded admin signs in with
   username `admin` and the initial `ADMIN_PASSWORD` in the service's environment. The local demo
   account is disabled in the Blueprint.
4. To use your domain, add it under the Render web service's **Custom Domains**
   settings and apply the DNS records Render gives you. Verify the domain over
   HTTPS, then share that URL.

The Blueprint uses a free Render web service and private Key Value instance.
Render may spin down the web service during inactivity, causing a cold start.
The expiry, notification, and reconciliation jobs resume after wake-up. Booking
eligibility still uses PostgreSQL deadlines on every request, and the provider's
payment and callback state survives instance restarts. The app applies Alembic
migrations before starting its processes.

The site offers a mock checkout with no real charges. To restrict payment
controls to the provider interface, set `DEMO_PAYMENT_ENABLED=false`. On the
Blueprint, the provider's HTTP API is reachable only from the web container.
