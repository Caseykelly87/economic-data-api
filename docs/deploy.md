# Deploying to Cloud Run

`.github/workflows/deploy.yml` builds this repository's image, pushes it to Artifact Registry and deploys a new revision to Cloud Run in project `knot-shore`, region `us-central1`. The revision starts with no traffic; it receives traffic only after it proves it reads the database (see [After a deploy](#after-a-deploy)). It runs after the Tests workflow passes for a push to this repository's `main`, or by hand from the Actions tab on `main`. After a push it deploys only when the tested commit changed `app/`, the `Dockerfile`, `requirements.txt`, `requirements-dev.txt`, `openapi.json` or `deploy.yml` itself, compared with its first parent (`scripts/deploy_paths.py`); for any other change the run ends after its `changes` job, and a run by hand deploys it if it should go out. A push of several commits is judged on its last commit. Runs started by pull requests or forks never reach the job: it requires the triggering run to be a `push` to `main` in this repository. Until the repository variable `GCP_PROJECT_ID` is set, the job is skipped, so merging it before the cloud setup produces no failed run. GitHub registers workflows, and the `workflow_run` trigger that starts this one, only from the repository's default branch, so the Deploy workflow is registered and triggered only while `main` is the default branch.

GitHub authenticates to Google Cloud with workload identity federation. No service account key is stored in GitHub or in this repository.

## Repository variables (GitHub, Settings > Secrets and variables > Actions > Variables)

| Name | Required | Used for |
|---|---|---|
| `GCP_PROJECT_ID` | yes | the project; also the switch that turns the workflow on |
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | yes | full resource name of the workload identity provider (below) |
| `GCP_DEPLOY_SERVICE_ACCOUNT` | yes | the account the workflow acts as |
| `GCP_RUNTIME_SERVICE_ACCOUNT` | yes | the account the Cloud Run service runs as |
| `PORTAL_URL` | yes | the portal's origin, the only origin allowed by CORS (`CORS_ORIGINS`) |
| `GCP_REGION` | no | defaults to `us-central1` |
| `ARTIFACT_REGISTRY_REPOSITORY` | no | Docker repository in Artifact Registry; defaults to `knot-shore` |
| `CLOUD_RUN_SERVICE` | no | service name; defaults to `economic-data-api` |
| `DATABASE_URL_SECRET_VERSION` | no | the Secret Manager version of `DATABASE_URL` the service reads (a number such as `3`); defaults to `latest` |
| `TRIAGE_DATABASE_URL_SECRET_VERSION` | no | the same for `TRIAGE_DATABASE_URL`; defaults to `latest` |

No GitHub secrets are needed.

## Which database the service reads

Each deploy sets the service's `DATABASE_URL` from the Secret Manager secret of that name, at the version `DATABASE_URL_SECRET_VERSION` names. With a version number the revision reads exactly that version: an instance that starts later (the service scales to zero, so every cold start is one) gets the same connection string, and adding a new version to the secret changes nothing until a deploy asks for it. Switching databases is then deliberate: add the new version, set the variable to its number, and run the Deploy workflow by hand (Actions, Deploy, Run workflow on `main`); to go back, set the variable to the previous number and deploy again.

Without the variable the deploy asks for `latest`, which Cloud Run resolves at each instance start: a newly added version reaches the live service at its next cold start, before any deploy. Set the variable before adding a version you do not want served yet.

## Roles

| Account | Role | Scope | Why |
|---|---|---|---|
| deploy account | `roles/run.developer` | the Cloud Run service | deploy revisions and move traffic between them; it cannot change who may invoke the service |
| deploy account | `roles/artifactregistry.writer` | the Artifact Registry repository | push images |
| deploy account | `roles/iam.serviceAccountUser` | the runtime account only | deploy a service that runs as the runtime account |
| deploy account | `roles/iam.workloadIdentityUser` | granted to the provider's principal for this repository | let the workflow act as the deploy account |
| runtime account | `roles/secretmanager.secretAccessor` | the `DATABASE_URL` and `TRIAGE_DATABASE_URL` secrets only | read the connection strings at start |
| `allUsers` | `roles/run.invoker` | the Cloud Run service | public, unauthenticated reads (granted once, by a person, not by the workflow) |

Neither account has a project-wide role.

## One-time setup

Run once by a person with project owner rights, in this order. The commands are named; the values are the names above and your own.

1. Enable the APIs: `gcloud services enable` for `run`, `artifactregistry`, `secretmanager`, `iamcredentials` and `sts`.
2. Create the two service accounts: `gcloud iam service-accounts create` (deploy, runtime).
3. Create the Docker repository: `gcloud artifacts repositories create` with `--repository-format=docker` in the region.
4. Create the workload identity pool and an OIDC provider for `https://token.actions.githubusercontent.com`: `gcloud iam workload-identity-pools create`, then `gcloud iam workload-identity-pools providers create-oidc` with an attribute mapping for `repository` and `ref` and an attribute condition that accepts only this repository and its main branch: `assertion.repository == '<owner>/economic-data-api' && assertion.ref == 'refs/heads/main'`. Tokens from forks, pull requests or other branches are then refused by Google Cloud as well as by the workflow.
5. Let the provider act as the deploy account: `gcloud iam service-accounts add-iam-policy-binding` on the deploy account, role `roles/iam.workloadIdentityUser`, member the provider's `principalSet` for `attribute.repository/<owner>/economic-data-api`.
6. Grant the deploy account its roles: `gcloud artifacts repositories add-iam-policy-binding` (writer) and `gcloud iam service-accounts add-iam-policy-binding` on the runtime account (`roles/iam.serviceAccountUser`).
7. Create the secret and its first version: `gcloud secrets create DATABASE_URL`, `gcloud secrets versions add DATABASE_URL --data-file=-` (note the version number it prints for `DATABASE_URL_SECRET_VERSION`), then `gcloud secrets add-iam-policy-binding DATABASE_URL` for the runtime account (`roles/secretmanager.secretAccessor`).
8. Create the service once, so its IAM can be set before the first workflow run: `gcloud run deploy <service>` with the public placeholder image `us-docker.pkg.dev/cloudrun/container/hello`, `--no-allow-unauthenticated`, `--service-account=<runtime account>`.
9. Make it public: `gcloud run services add-iam-policy-binding <service>` with member `allUsers` and role `roles/run.invoker`. Grant the deploy account `roles/run.developer` on the same service the same way.
10. Set the repository variables. The next push to `main` that passes Tests deploys; so does a manual run.

## Database role for the API

The API only reads. In Postgres, as the database owner, create one role for it and use the pooled connection string for that role as the `DATABASE_URL` secret (with `sslmode=require`):

- `CREATE ROLE <api role> LOGIN PASSWORD ...`
- `GRANT USAGE ON SCHEMA grocery, ops, raw, public_analytics TO <api role>`
- `GRANT SELECT ON ALL TABLES IN SCHEMA grocery, ops, raw, public_analytics TO <api role>`
- `ALTER DEFAULT PRIVILEGES FOR ROLE <role that runs migrations and dbt> IN SCHEMA grocery, ops, raw, public_analytics GRANT SELECT ON TABLES TO <api role>`.
- `ALTER ROLE <api role> SET statement_timeout = '5s'`. A query stuck behind a lock or a cold compute is cancelled after 5 s; the API answers it with 503 and `Retry-After: 5` and keeps reading the database for the next request. The setting is per role because a pooled connection cannot carry session options.

The `marts` schema does not exist until the first `dbt build` has run, so grant it afterwards, in the same way, as the owner:

- `GRANT USAGE ON SCHEMA marts TO <api role>`
- `GRANT SELECT ON ALL TABLES IN SCHEMA marts TO <api role>`
- `ALTER DEFAULT PRIVILEGES FOR ROLE <role that runs migrations and dbt> IN SCHEMA marts GRANT SELECT ON TABLES TO <api role>`. dbt rebuilds the mart tables by dropping and recreating them; without default privileges each rebuild removes the grant. The API survives that (it computes the summaries from the landing tables when a mart cannot be read, and `/health` shows `served_from: landing` with the mart `readable: false`) but loses the marts' speed.

The pipeline job and the migrations use a different, direct connection string (`DATABASE_URL_DIRECT`) for a role that can write; this service never sees it.

## Triage

The signed-in triage routes (`/triage/*`) are off until `TRIAGE_ENABLED` is `true`; while off they answer 404. They need, before the deploy that brings them:

1. A role `ks_app`, created by the owner with SQL (not on the Neon console's Roles page, where a role joins `neon_superuser`), and the ETL's revision `0008`, which grants it the triage schema and membership of the read role. The ETL's `docs/database.md` has the statement for a role created after the migration.
2. A Secret Manager secret `TRIAGE_DATABASE_URL` holding the pooled connection string for `ks_app` (with `sslmode=require`), readable by the runtime account like `DATABASE_URL` (`gcloud secrets add-iam-policy-binding TRIAGE_DATABASE_URL` for the runtime account, `roles/secretmanager.secretAccessor`). The deploy workflow mounts it, so a deploy fails while it does not exist or the runtime account cannot read it. Its value is not read until triage is on.
3. Service variables set once on the Cloud Run service (a deploy keeps them): `CLERK_ISSUER` (the Clerk instance's Frontend API URL), `CLERK_AUTHORIZED_PARTIES` (the portal's origin, `https://knotshore.caseykelly.dev`), `CLERK_JWT_KEY` (the instance's public key as PEM, from Clerk's API keys page; not secret) and `TRIAGE_ENABLED` (`false` until the portal is ready). While `TRIAGE_ENABLED` is unset or `false`, the three `CLERK_*` variables can stay unset: every triage route answers 404 before it reads them.

The triage pool is separate from the read pool: `TRIAGE_POOL_SIZE` 1 and `TRIAGE_MAX_OVERFLOW` 1, so the service holds at most 5 connections. Each triage request is one transaction with a 5 second statement timeout. Turning triage off is setting `TRIAGE_ENABLED=false`; nothing public changes either way. The portal has its own `TRIAGE_ENABLED`, which hides the sign-in link and its triage pages; turn both off together (the platform runbook has the order).

## What the service is configured with

| Setting | Value | Why |
|---|---|---|
| min / max instances | 0 / 1 | scales to zero when idle; one instance is enough for a portfolio portal that caches its pages |
| CPU / memory | 1 / 512 MiB | the bundled files and a cache of one entry per summary page (38 for 24 stores and 10 departments, plus 8) fit |
| startup CPU boost | on | 2 vCPU while an instance starts and for 10 s after. A cold start took about 12 s without it, and while the one instance is starting Cloud Run answers requests that waited too long with its own 500, which never reaches the API. The extra CPU is billed for that time only; at one cold start an hour it stays well inside Cloud Run's free tier of 180,000 vCPU-seconds a month |
| concurrency | 8 | each request holds one database connection at a time and the pool has 3 (`DB_POOL_SIZE` 2 + `DB_MAX_OVERFLOW` 1); 8 concurrent requests keep the wait for a connection well inside `DB_POOL_TIMEOUT` (10 s) |
| timeout | 30 s | |
| `LOG_FORMAT` | `json` | one JSON object per line for Cloud Logging |
| `CORS_ORIGINS` | `PORTAL_URL` | browsers on other origins cannot call the API |
| ingress | public, unauthenticated (step 9) | read-only synthetic data; the workflow's check calls `/health` on the new revision's tagged URL |

Other connection settings: pre-ping on every checkout, `DB_POOL_RECYCLE_SECONDS=300`, `DB_CONNECT_TIMEOUT=5`. How the API treats database trouble:

- a connection that cannot be made or is lost: `/health` and `/freshness` say `reason: unreachable` and `stale: true`; grocery requests that end on or before the bundled files' last date (2025-12-31) are answered from the files with `served_from: fixture`, and every other grocery request is a 503 with `reason`, the files' `data_through` and `Retry-After`. The database is tried again after `DB_RETRY_AFTER_SECONDS` (30);
- an error from the database itself, such as a missing grant on a landing table or a bad query: the same, with `reason: error`. The log line `grocery_database_unavailable` carries the exception class and the SQLSTATE (for example `42501` for a missing privilege), never the message, host or user;
- no free pooled connection within `DB_POOL_TIMEOUT`, a statement cancelled by `statement_timeout`, or a server that refuses the connection because it is starting up or has no slot free: 503 with `reason: busy` and `Retry-After: 5` for every grocery request, and the next request reads the database again;
- no grocery rows yet: the same as an unreachable database, with `reason: empty`;
- a `DATABASE_URL` that cannot be parsed: the bundled files with `reason: not_configured`, and one warning in the log that does not repeat the value.

## After a deploy

The deploy step creates the revision with `--no-traffic` and the tag `candidate`, which gives it its own URL. The next step calls `/health` on that URL (up to five tries, 15 seconds apart, for a cold start and a database waking up), prints the grocery mode, `served_from`, `on_target`, the reason and the data-through date (also to the job summary), and fails unless the answer is 200 with `grocery_pipeline.mode` `database` and `served_from` `mart` or `landing`. Marts behind the latest load do not block a deploy: the landing tables are still the database, and that is when a fix may need deploying. Only then does the last step move all traffic to the revision (`gcloud run services update-traffic --to-revisions <revision>=100`). If the check fails, traffic stays on the revision that had it and the run is red; `mode: fixture` with `reason: empty` means the tables exist but have not been loaded yet.

`--no-traffic` needs an existing service, which step 8 of the setup creates. The `candidate` tag moves to each new revision, so it always names the last one deployed.
