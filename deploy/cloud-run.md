# Cloudflare Pages, Cloud Run and Supabase

The React/Vite frontend uses a same-origin `/api` Pages Function. The Function
streams Cloud Run responses and forwards the original client IP over a shared
secret. The FastAPI service serves HTTPS through Cloud Run. A private Cloud Run
service receives an authenticated Cloud Scheduler request for reconciliation,
expiry, notifications and catalog maintenance. PostgreSQL persists everything
needed to recover after either service scales to zero.

## Prepare a new environment

1. In Supabase, make a project and save the **session-mode pooler** PostgreSQL
   URI with `sslmode=require`. The session pooler supports IPv4 and the
   session-level PostgreSQL behaviour used here. Use a private `frontrow`
   schema and keep it out of the Supabase Data API's exposed schemas. The
   setup job creates it and revokes public privileges.
2. Save `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET`, `WEBHOOK_SECRET`,
   `PROVIDER_TOKEN`, `ADMIN_PASSWORD`, and `FRONTROW_PROXY_SECRET` in
   Google Secret Manager. Redis should be a shared, TLS-protected instance
   reachable from Cloud Run. Contact OTP and demo OTP fail closed without it.
   The secret values belong in Secret Manager and Pages environment settings.
3. Enable Cloud Run, Cloud Build, Artifact Registry, Secret Manager, and Cloud
   Scheduler in your Google Cloud project. Enable billing and review the
   allowances for the selected region and project. Cloud Build, image
   storage, Scheduler, egress and Cloud Run can incur usage charges beyond
   their allowances. Set a budget alert. It alerts on spend and does not
   impose a spending ceiling.
4. Create an Artifact Registry Docker repository and execution identities.
   Grant the runtime identity access only to the required secrets. Grant a
   scheduler identity `roles/run.invoker` only on the private maintenance
   service.

## Build and deploy

Copy `deploy/cloud-run.env.example` to a local file outside the repository.
Set the Pages origin and, when using Google sign-in, the matching redirect URI.
Use the same values on web and maintenance services, adding the web service
URL as `PUBLIC_API_URL` for maintenance. Set credential values in Secret
Manager. This sketch assumes secret names equal environment variable names.

```sh
region=asia-southeast1
project="$(gcloud config get-value project)"
image="$region-docker.pkg.dev/$project/frontrow/app:$(git rev-parse --short HEAD)"
env_file=/path/to/cloud-run.env.yaml
secrets="DATABASE_URL=DATABASE_URL:latest,REDIS_URL=REDIS_URL:latest,JWT_SECRET=JWT_SECRET:latest,WEBHOOK_SECRET=WEBHOOK_SECRET:latest,PROVIDER_TOKEN=PROVIDER_TOKEN:latest,ADMIN_PASSWORD=ADMIN_PASSWORD:latest,FRONTROW_PROXY_SECRET=FRONTROW_PROXY_SECRET:latest"

gcloud builds submit --tag "$image"
gcloud run jobs deploy frontrow-migrate --image "$image" --region "$region" \
  --service-account "$runtime_account" --command bash --args deploy/start-cloud-run.sh,migrate \
  --env-vars-file "$env_file" --set-secrets "$secrets" --max-retries 0
gcloud run jobs execute frontrow-migrate --region "$region" --wait

gcloud run deploy frontrow-web --image "$image" --region "$region" \
  --service-account "$runtime_account" --allow-unauthenticated \
  --env-vars-file "$env_file" --set-secrets "$secrets" \
  --cpu 1 --memory 512Mi --min-instances 0 --max-instances 1 --concurrency 20

gcloud run deploy frontrow-maintenance --image "$image" --region "$region" \
  --service-account "$runtime_account" --no-allow-unauthenticated \
  --command bash --args deploy/start-cloud-run.sh,maintenance \
  --env-vars-file "$env_file" --set-secrets "$secrets" \
  --cpu 1 --memory 512Mi --min-instances 0 --max-instances 1
```

Use the service URL reported by Cloud Run. Configure a minutely Cloud Scheduler
HTTP job to POST to the private service's `/tick` path with an OIDC token.
Set the audience to the private service's base URL and the service account to
the one granted invoker. Use HTTP requests to the private service for recurring
work. Cloud Run Jobs bill each execution instance for a minimum duration.

In Cloudflare Pages, connect the repository and choose the `frontend` root
directory, `npm run build` as the build command, and `dist` as the output
directory. Use Node.js 22 or newer. Set the Pages Function's
`CLOUD_RUN_ORIGIN` to the verified HTTPS `.run.app` URL. Set
`FRONTROW_PROXY_SECRET` as an encrypted secret with the same value as in
Google Secret Manager. Check the deployed Pages origin and the proxied
`/api/health` and `/api/catalog` endpoints.

Set real contact verification and Stripe credentials separately as described
in the deployment guide. This setup defaults to production mode with demo
controls disabled.

## Move existing data

Launch the replacement against a staging Supabase project first. Move the
existing PostgreSQL booking and mock-provider data through a controlled
maintenance window, preserving user, order and seat identifiers. Freeze writes
on the old service before the final export. Keep the source snapshot and
verify counts, outstanding refunds and the confirmed-seat invariant before
changing traffic. A fresh schema install creates sample inventory and a new
admin account. It does not import the existing deployment.
