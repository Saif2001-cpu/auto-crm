# Fieldwork Automotive CRM

A dealership CRM built with React, FastAPI and MongoDB.

- [Requirements document](docs/Automotive-CRM-Requirements.docx)
- [Interactive UX reference](docs/automotive-ux-prototype.html)
- [Database schema](docs/database-schema.md) and [ERD](docs/database-erd.md)

## Run locally

Use Node 22.12+, Python 3.12+ and uv. The API needs a MongoDB deployment that supports transactions.

### Use the configured Atlas database

Keep the connection URI in the repository root's private `.env` under `MONGODB_URI`. The API loads that file even when started from `backend`. A process-level `MONGO_URI` or `MONGODB_URI` takes precedence. Set `MONGO_DATABASE` or `MONGODB_DATABASE` to override the URI's database. If neither specifies a database, the API uses `fieldwork_auto`.

### Use a local database

Without a configured URI, start the included MongoDB replica set with `docker compose up -d` and wait for `docker compose ps mongo` to show healthy. If Atlas is configured and you want to override it for a local run, set `MONGO_URI='mongodb://127.0.0.1:27017/?directConnection=true'` for both the API and the worker.

### Start the services

Use separate terminals for the API, frontend and optional import/export worker.

```sh
cd backend
uv sync --locked
uv run uvicorn app.main:app --host 127.0.0.1 --reload
```

```sh
cd frontend
npm ci
npm run dev
```

```sh
cd backend
uv run python -m app.worker
```

Open http://127.0.0.1:5173. Health is available at http://127.0.0.1:8000/api/v1/health and the API reference is at http://127.0.0.1:8000/docs. Set Vite's `API_ORIGIN` if the API uses a different port. Keep the development server on loopback and use fictional records.

## Pilot workflow

1. Capture an enquiry, review shared-contact matches, assign an advisor and log contact attempts. Qualify the enquiry and convert it to a deal. The Customers workspace shows purchase and ownership history, consent decisions and fleet contacts.
2. Schedule or reschedule a test drive. A slot conflict offers alternatives. Check in the buyer, record feedback or a no-show, then review the follow-up task.
3. Add a compatible vehicle to stock. In Deals and bookings, create a quote revision, approve an above-limit discount when needed, issue the quote, download the fixed revision and record acceptance. Record a verified fictional deposit or a waiver, then confirm the booking with optional allocation.
4. Record outstanding payment and applicable underwriting, insurance, appraisal and delivery evidence. The readiness checklist names outstanding gates. Handover creates ownership and a satisfaction task. Aftersales tracks satisfaction feedback, workshop evidence for service requests and consent-checked renewal or upgrade enquiries.
5. Use Reports for branch sales activity. Imports and exports require the worker. The enquiry CSV accepts the headers `name,phone,email,model,source,source_reference,owner,company,received_at`. Include `name`, `model`, `source` and `source_reference`, plus a phone or email. Preview shows validation errors before records are written.

The pilot defaults use INR, IST, Monday–Friday response hours, a ₹25,000 standard deposit and a ₹25,000 advisor discount ceiling. The sample catalogue and manual evidence are fictional. Retail bookings allocate one unit. Fleet deals support multiple requested variants, allocation by stock unit, per-unit readiness, and partial handovers whose attributed values reconcile to the accepted quote.

## Worklists and production startup

Enquiries, customers, test drives, stock, deals, and bookings use the scoped `/api/v1/worklists/{resource}` endpoints. The API returns `items` and `next_cursor` with a maximum of 100 rows per request. Existing list endpoints are still available for clients that use their original response format.

Set `FIELDWORK_ENV=production` for an HTTPS deployment. Production startup requires an explicit MongoDB connection, a configured OIDC provider, and a transaction-capable database. Before starting API or worker replicas, run schema setup with an account permitted to manage database indexes. The setup records its version on success. Run the scoped backfill for each existing branch once the new write paths are deployed. Both commands are safe to rerun.

```sh
cd backend
uv run python -m app.schema_setup
uv run python -m app.backfill_worklists --organization horizon-motors --branch indiranagar
```

Workspace links preserve branch, selected records, and worklist filters in the URL fragment. The server checks the selected workspace and record permissions whenever the recipient opens the link. Search terms are visible to anyone who receives the link.

API documentation routes are available in development. Use `/api/v1/health/live` for process liveness and `/api/v1/health/ready` for database readiness.

Under **Administration → Branch roster**, staff with branch rules permissions can set active advisors and choose manual, team queue, or rotation routing. Branch settings also define the appointment time zone, opening hours, and test-drive locations. A new production branch starts with an empty roster. Configure the roster before assigning staff or scheduling appointments. The web app reads active options from `GET /api/v1/workspace/options`.

Under **Catalogue**, staff with catalogue permissions can maintain branch variants and publish effective-dated INR prices. Use the same stable variant identifiers for every branch that handles that stock. Before switching an existing branch to production mode, provision variants with the identifiers used in its existing records and publish the approved prices. For test drives, register available demonstrators against the relevant variants in Vehicle stock.

## Configure sign-in

For an HTTPS environment, set `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` and `FIELDWORK_WEB_ORIGIN`. Register `/api/v1/access/callback` at the application origin with the identity provider and enforce the dealership's MFA policy there. Start with a provisioned membership in MongoDB containing the issuer, subject, organization, branch, active status and explicit permissions. The scoped access API can then manage memberships for an authorized administrator.

For a separately hosted web client, set the API's `CORS_ALLOWED_ORIGINS` to a comma-separated list of exact HTTPS frontend origins, such as `https://auto-crm-alpha.vercel.app`. Add production and preview origins explicitly. The API does not enable cross-origin access when this setting is empty.

Memberships with `record_scope=Assigned` require an `advisor` and restrict sales records to that advisor’s assigned work. Branch-scoped memberships still require explicit endpoint permissions. For approved cross-branch access, grant `customers.share` to the responsible staff. Customer shares provide a revocable summary, while a handoff records the reason and keeps the original enquiry in its home branch. Finance files require the finance and document permissions. Access changes take effect on subsequent requests and downloads.

## Connect dealership services

- **Private evidence.** Set `EVIDENCE_BUCKET`, `EVIDENCE_KMS_KEY`, `CLAMD_HOST`, and, if needed, `EVIDENCE_S3_ENDPOINT` and `CLAMD_PORT`. Provide the API an IAM role with access to the private bucket and key. Keep ClamAV on a private network. Uploads fail if scanning or storage is unavailable. The application serves reviewed files through short-lived, single-use download tickets.
- **Inbound events.** The payment, lender, workshop, stock and lead adapters can post to `/api/v1/integrations/{source}/events`. Set `INTEGRATION_ORGANIZATION`, `INTEGRATION_BRANCH` and the relevant `INTEGRATION_PAYMENT_SECRET`, `INTEGRATION_LENDER_SECRET`, `INTEGRATION_WORKSHOP_SECRET`, `INTEGRATION_STOCK_SECRET`, or `INTEGRATION_LEAD_SECRET`. The adapter normalizes vendor events to the API schema. Send an event ID, occurrence timestamp and payload. The signature is the lowercase HMAC-SHA256 hex digest of the Unix timestamp, a dot and the raw body. Use `X-Event-Timestamp` and `X-Event-Signature`. The worker applies accepted callbacks. Staff with `integrations.read` can inspect outcomes. Lead events accept website or referral enquiries with name, variant, and at least one contact method. They use branch routing and deduplicate by event ID. The worker clears the original lead payload on completion or terminal failure.
- **Drive reminders.** Set `MESSAGING_ENDPOINT` and `MESSAGING_TOKEN` for an approved HTTPS adapter that accepts the reminder payload and honours its idempotency key. The worker only sends for a scheduled appointment with current contact permission.
- **Operations.** Staff with `audit.read` can search redacted activity at `/api/v1/audit/events`. Use `operations.read` for job counts, provider backlog age, and the latest report snapshot. The API emits structured request duration, route template, and status. Use Uvicorn’s `--no-access-log` for production to suppress its raw URL log. The report export uses the same saved snapshot as the on-screen report.

## Branch policy and privacy

- **Branch rules.** Read `GET /api/v1/branch-rules` with `branch.rules.read`. Replace the policy with `PUT /api/v1/branch-rules` using `branch.rules.write` and the returned `If-Match` revision. The initial revision is `"0"`. Settings cover intake routing, response hours and time zone, quote validity and approvals, booking deposit and waivers, stock freshness, delivery gate waivers, satisfaction follow-up, and archive recovery. Optional registration and tax rates apply to the vehicle subtotal before other charges or discounts. Configured rates require an approved reference. Quote revisions snapshot the charges, and reviewers can compare totals and discounts with the previous revision. Explicitly assigned enquiries retain their chosen owner. For default intake through the API, omit `owner` to use branch routing.
- **Live stock revalidation.** For units marked as dealership-provider managed, configure `DMS_VERIFY_ENDPOINT` and `DMS_VERIFY_TOKEN`. The API posts the organization, branch, stock number, and last known source version over HTTPS during allocation. The adapter returns `stock_number`, `source_version`, `available`, and an aware ISO timestamp `valid_until`. Return the version and validity guaranteed by the inventory source. Stale, unavailable, changed, and unverifiable units leave the booking or allocation uncommitted. A provider can return a version through its stock callback payload; older feeds can use the event ID. The local transaction and index prevent duplicate local allocation. Cross-system guarantees depend on the provider honoring the verification window.
- **Customer privacy.** With `privacy.manage`, open a request at `POST /api/v1/privacy/customers/{customer_id}/requests`. Archive only after open work and collected funds are resolved. Review cases with `privacy.read`, and restore or place and release a hold through the case action endpoints. Erasure requires `privacy.erase`, an elapsed recovery period, and a second reviewer with sign-in enabled. It removes identifying fields, records the decision, and keeps operational and financial event references for reconciliation.
- **Evidence retention.** Archive, restore, and hold individual evidence through `POST /api/v1/privacy/evidence/{evidence_id}/{action}`. Archiving blocks downloads immediately. The worker purges eligible objects after the recovery period and verifies that no hold became active first. A stalled purge can be retried by an authorized privacy reviewer. The worker needs permission to list and delete versions of objects in the evidence bucket, including delete markers. Production backup retention, provider-side deletion, and reapplication of erasure decisions after a restore follow the approved operational policy.

## Customer activity, ownership, and reporting

Open a customer’s history to record a note, schedule a follow-up, or complete an open follow-up. Staff with `ownership.transfer` can transfer an active vehicle from Aftersales using a transfer evidence reference. The vehicle history preserves the previous ownership period. A confirmed or attended workshop appointment must be resolved before transfer. Production workshop confirmation comes through the signed workshop integration.

Sales reports include stock ageing, configurable late drive cancellations, and paginated source records for each supported measure. Include an optional offset-aware `received_at` timestamp in CSV imports to preserve the original enquiry date and include it in the appropriate intake and response cohorts. Source links use the current workspace and require the destination’s read permission. Overview displays today’s drives, bookings awaiting stock, and readiness for recent allocated bookings.

## Finance controls and operations

Record finance-sharing consent in the customer workspace before opening or submitting a lender application. The finance panel preserves dated evidence for each status. Staff with `finance.funding` can approve an undertaking or credit arrangement against an approved lender case when branch settings permit it. Readiness counts valid approved funding separately from money already received. Staff with `reports.read` and `payments.read` can run period reconciliation. CSV export also requires `reports.export` and uses the same snapshot.

Aftersales can record a warranty expiry with an evidence reference and propose outreach for policy, ownership, or warranty milestones. Queueing a message requires `service.write`. The worker checks contact preferences, current ownership, and the requester’s access before using the configured messaging adapter.

The operations screen flags failed jobs, provider events waiting 15 minutes, sales snapshots older than five minutes, and at least five slot or stock conflicts during a UTC hour. Use `GET /api/v1/operations/jobs` with `operations.read` to read these branch alerts. Audit history shows redacted changes and omits customer contact details and supporting evidence text.

## Restore and reconcile

Restore the backup into an isolated MongoDB database with API writes and workers stopped. Use read credentials against that copy to generate its reconciliation summary.

```sh
cd backend
uv run python -m app.reconcile --database fieldwork_restore --organization horizon-motors
```

The command exits nonzero for integrity failures. Compare its counts and receipt totals to the accepted pre-restore summary. Review every mismatch and reapply approved erasure decisions before enabling writes. Use the rollout exercise to measure actual recovery point and recovery time against the proposed 15-minute and four-hour targets.

## Production acceptance still required

Configure and verify the real identity provider, storage and scanner, vendor event mappings, and messaging credentials. Confirm operational policies for pricing, deposit, refunds, stock reconciliation, privacy, and retention. Before live use, complete staging reconciliation, role and accessibility review, pilot advisor walkthroughs, load checks, and an isolated backup restore and rollback exercise. Real vendor and infrastructure verification requires dealership access and approval.

## Architecture

The CRM uses MVC boundaries on FastAPI and React. The backend application factory and frontend entry point assemble the application.

| Responsibility | Backend | Frontend |
| --- | --- | --- |
| Controller | FastAPI routes handle HTTP, dependency injection, and response headers in [controllers](backend/app/controllers). | Session and workspace controllers coordinate routing, queries, and actions in [controllers](frontend/src/controllers). |
| Model | [Models](backend/app/models) define contracts. [Services](backend/app/services) own business rules, scoped queries, and transactions. | [Models](frontend/src/models) provide the scoped API client and form data helpers. TanStack Query stores server state for the current workspace. |
| View | [Views](backend/app/views) shape API records and render the quotation document. | [Views](frontend/src/views) render workspace screens and reusable forms with data and callbacks. |

Sales, appointments, quotes, payments, bookings, aftersales, customer activities, ownership transfers, and reporting follow these boundaries. Other backend features remain in their existing feature modules. When extending those modules, keep HTTP details in controllers and have API and worker entry points call the same service. Pass required dependencies into the service, and use the existing scope, authorization, and transaction helpers.

## Verify

```sh
cd backend
MONGO_TEST_URI='mongodb://127.0.0.1:27017/?directConnection=true' uv run python -m pytest
```

The integration suite creates and drops a unique temporary database. Point `MONGO_TEST_URI` at a disposable replica set. The test suite never reads the application database connection from `.env` for tests.

```sh
cd frontend
npm run build
```
