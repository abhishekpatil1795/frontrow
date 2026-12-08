# Deploy Frontrow on Render and Neon

The Render web service serves the booking page and API over HTTPS. Neon supplies
PostgreSQL, and Render Key Value supplies the disposable Redis cache. The mock
payment service and worker run alongside the API. The provider binds to loopback
and persists its payment and callback queue on a Render disk.

1. Create a Neon project. Copy the **direct** connection string from the Connect
   dialog and retain `sslmode=require` and the rest of its query parameters.
   The app accepts the `postgresql://` string as supplied. Leave database
   credentials out of the repository.
2. Put the project at the root of a GitHub repo you control. In Render, create a
   Blueprint from that repository. Supply the Neon connection string for
   `DATABASE_URL` and a strong password for `ADMIN_PASSWORD` when prompted.
   The Blueprint generates the JWT and provider signing secrets.
3. After deployment, use the HTTPS URL Render assigns to the web service.
   The homepage is public. Visitors can browse the seat map without an account
   and create an application account to book. The seeded admin signs in with
   username `admin` and the password supplied at first launch. The local demo
   account is disabled in the Blueprint.
4. To use your domain, add it under the Render web service's **Custom Domains**
   settings and apply the DNS records Render gives you. Verify the domain over
   HTTPS, then share that URL.

The Blueprint specifies a paid Starter web service and a 1 GB persistent disk
to keep the mock payment state across restarts. It uses free private Render Key
Value. Verify the current plan pricing in your account before applying it. The
configuration uses one web instance because the attached disk is local to that
instance, and redeploying a disk-backed service can briefly interrupt traffic.
The application applies Alembic migrations before starting the three processes.

The site offers a mock checkout with no real charges. To restrict payment
controls to the provider interface, set `DEMO_PAYMENT_ENABLED=false`. On the
Blueprint, the provider's HTTP API is reachable only from the web container.
