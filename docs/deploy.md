# Deploying to Cloud Run

`.github/workflows/deploy.yml` is designed to build this repository's image, push it to Artifact Registry and deploy it to Cloud Run in project `knot-shore`, region `us-central1`. It runs after the Tests workflow passes on `main`, or by hand from the Actions tab. Until the repository variable `GCP_PROJECT_ID` is set, its job is skipped, so merging it before the cloud setup produces no failed run.

GitHub authenticates to Google Cloud with workload identity federation. No service account key is stored in GitHub or in this repository.

## Repository variables (GitHub, Settings > Secrets and variables > Actions > Variables)

| Name | Required | Used for |
|---|---|---|
| `GCP_PROJECT_ID` | yes | the project; also the switch that turns the workflow on |
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | yes | full resource name of the workload identity provider that trusts this repository |
| `GCP_DEPLOY_SERVICE_ACCOUNT` | yes | service account the workflow acts as: pushes to Artifact Registry, deploys to Cloud Run, acts as the runtime account |
| `GCP_RUNTIME_SERVICE_ACCOUNT` | yes | service account the Cloud Run service runs as; needs read access to the `DATABASE_URL` secret and nothing else |
| `PORTAL_URL` | yes | the portal's origin, the only origin allowed by CORS (`CORS_ORIGINS`) |
| `GCP_REGION` | no | defaults to `us-central1` |
| `ARTIFACT_REGISTRY_REPOSITORY` | no | Docker repository in Artifact Registry; defaults to `knot-shore` |
| `CLOUD_RUN_SERVICE` | no | service name; defaults to `economic-data-api` |

No GitHub secrets are needed.

## Secret Manager

| Secret name | Contents |
|---|---|
| `DATABASE_URL` | the pooled connection string for a read-only database role, with `sslmode=require` |

The service reads it as the environment variable `DATABASE_URL` when an instance starts. The pipeline job and the schema migrations use a different, direct connection string (`DATABASE_URL_DIRECT`), which this service never sees.

## What the service is configured with

| Setting | Value | Why |
|---|---|---|
| min / max instances | 0 / 1 | scales to zero when idle; one instance is enough for a portfolio portal that caches its pages |
| CPU / memory | 1 / 512 MiB | the bundled files and the response cache fit comfortably |
| concurrency / timeout | 40 / 30 s | the summaries answer in well under a second once cached |
| `LOG_FORMAT` | `json` | one JSON object per line for Cloud Logging |
| `CORS_ORIGINS` | `PORTAL_URL` | browsers on other origins cannot call the API |
| ingress | public, unauthenticated | read-only synthetic data; `/health` is used by the workflow's final check |

Connection pool defaults (`DB_POOL_SIZE=2`, `DB_MAX_OVERFLOW=1`, `DB_POOL_RECYCLE_SECONDS=300`, `DB_CONNECT_TIMEOUT=5`, pre-ping on every checkout) suit a pooled serverless Postgres. If the database does not answer or has no grocery rows, the service serves the bundled files and `/health` and `/freshness` say so (`reason`), retrying the database after `DB_RETRY_AFTER_SECONDS` (30).

## After a deploy

The workflow's last step calls `/health` on the new revision and prints the grocery mode, the reason and the data-through date. `mode: database` with a recent `data_through` means the service reads the pipeline's tables; `mode: fixture` with `reason: empty` means the tables exist but have not been loaded yet.
