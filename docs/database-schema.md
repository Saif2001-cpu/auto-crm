# Automotive CRM MongoDB schema

[Entity-relationship diagrams](database-erd.md) · [Requirements document](Automotive-CRM-Requirements.docx)

This is the application schema implemented by the current backend. Development startup applies indexes automatically. Production uses an explicit schema setup command before starting the API and worker. Pydantic validates API requests, and backend commands enforce relationships and workflow rules. [Schema setup and indexes](../backend/app/schema_setup.py)

## Storage conventions

| Item | Storage |
| --- | --- |
| Database | Explicit application configuration, otherwise the database in the MongoDB URI, otherwise `fieldwork_auto`. |
| Document identity | MongoDB creates `_id`. Most collections also have an application `id`, usually a UUID string. The standard application key is `(organization_id, branch_id, id)`. Some system collections use deterministic IDs or different compound keys. |
| Workspace scope | `organization_id` and `branch_id` are strings. Workspace identifiers live on scoped records and in memberships. Memberships and context determine which scope a request can use. Approved customer shares and cross-branch stock moves use explicit exceptions to normal branch-based lookups. |
| Common metadata | `new_record()` supplies scope, `id`, `schema_version: 1`, and `created_at`. Revision-controlled documents start at `revision: 1` and may have `updated_at`. Existing documents may lack fields introduced after their creation. |
| Dates and money | Instants are BSON datetimes written in UTC. Business dates are typically ISO `YYYY-MM-DD` strings. Financial amounts are BSON `Decimal128` and are generally serialized to decimal strings in the API. Branch-rule amounts are decimal strings inside `settings`. Fleet allocations preserve each order line's exact total in integer cents. Pilot commercial records use `INR`. |
| File contents | `evidence` stores file metadata and an object key. File bytes are stored in private S3-compatible storage with server-side KMS encryption. |
| References | Fields ending in `_id` usually contain logical IDs. Application commands validate references. Status, lifecycle, and privacy determine whether an optional field is present, null, or removed. |

Type shorthand below uses `str` for strings, `int` for integer values, `bool` for booleans, `ts` for BSON UTC datetimes, `date` for date strings, `money` for Decimal128, and `obj` for embedded BSON documents. A question mark marks a conditional field. Common identity and timestamp fields are omitted from most rows.

## Indexed worklists

Six collections carry two derived fields used by the paginated worklist API.

| Field | BSON type | Lifecycle |
| --- | --- | --- |
| `search_keys` | `str[]` | Bounded normalized terms derived from the source fields below. The API keeps these terms internal. |
| `search_version` | `int` | Current format is `1`. The scoped maintenance command backfills documents with a missing version. Writes maintain terms for new records and for changes that affect search. |

| Collection | Source fields used for search, in addition to `id` |
| --- | --- |
| `enquiries` | `name`, `phone`, `email`, `model` |
| `customers` | `name`, `phone`, `email` |
| `drives` | `customer`, `model`, `advisor`, `demonstrator` |
| `stock` | `stock_number`, `model`, `colour` |
| `deals` | `model`, `owner` |
| `bookings` | `buyer_name`, `model` |

New records use case-folded prefix lookup. The legacy fallback supports records awaiting backfill. Privacy erasure removes derived terms from affected records. Worklist requests use a scope-bound continuation over the timestamp and logical ID. The browser sends search terms in a separate request header to keep those terms out of request URLs. `drives` uses `start`. All other worklists use `created_at`. Assigned-record worklists use scoped lookups for customers, bookings, and drives, and direct owner filtering for enquiries and deals. [Worklist query](../backend/app/worklists.py) · [Search keys](../backend/app/worklist_search.py) · [Backfill](../backend/app/backfill_worklists.py)

## Customers, enquiries, and appointments

[Sales](../backend/app/services/sales.py) · [Engagement](../backend/app/engagement.py) · [Appointments](../backend/app/services/appointments.py) · [Fleet](../backend/app/fleet.py) · [Sharing](../backend/app/sharing.py)

| Collection | Main fields and references | Lifecycle and rules |
| --- | --- | --- |
| `customers` | `name: str`, `phone?: str`, `email?: str`, normalized `phone_key?: str` and `email_key?: str`, `preferred_language?: str`, `privacy_status?: str`, `activity_revision?: int`, `consent_revision?: int` | A contact key can match more than one customer. Archived or erased customers are excluded from ordinary access and matching. |
| `enquiries` | `name`, `phone?`, `email?`, `model`, `source`, `owner?`, `status`, `note` as strings. References `customer_id?`, `fleet_account_id?`, `deal_id?`, `ownership_id?`, `handoff_source_id?`, `handoff_destination_id?`. Optional `source_reference`, `source_payload`, `originating_branch`, `handoff_reason`, `conversion_payload`, `conversion_result: obj`, `company`, `preferred_language`, `purchase_timeframe`, `powertrain`, `budget_min: money`, `budget_max: money`, `finance_interest: bool`, `trade_in_interest: bool`, `first_contact_at: ts`, `last_contact_at: ts`, `next_contact_at: ts`, `next_action: str`, `revision: int` | `New`, `Contacted`, `Qualified`, `Lost`, `Converted`, `Transferred`. A null owner indicates the team queue. A missing owner can indicate a legacy enquiry. The source hash supports intake replay, and the conversion payload and result support conversion replay. |
| `activities` | `kind`, `actor`, `note?`, `enquiry_id?`, `customer_id?`. Assignments include `from_owner?` and `owner?`. Contact attempts may include `channel`, `next_action`, and `next_contact_at: ts`. Customer notes and follow-ups include `revision`. Follow-ups carry `due_at: ts`, `status`, and optional `resolution`, `completed_at: ts`, and `completed_by`. | Customer-level entries are scoped to the home branch. Follow-ups move from Open to Completed. |
| `consents` | `customer_id`, `channel`, `purpose`, `decision`, `source`, `actor` as strings | Records `Granted` or `Withdrawn`. Messaging checks the latest decision for the intended channel and purpose. |
| `customer_shares` | `customer_id`, `destination` branch, `destination_advisor?`, `reason`, `approved_by`, `status`, `revision: int` | One active share for a source customer, destination branch, and destination advisor combination. Revoked shares remain as history. |
| `fleet_accounts` | `name`, `company_reference`, `reference_key`, `primary_contact_id?`, `revision: int` | The normalized company reference is unique in the branch. The primary contact reference may be removed during erasure. |
| `fleet_contacts` | `account_id`, `customer_id`, `role` as strings | Joins customers and fleet accounts. A customer appears once per account. |
| `drives` | `enquiry_id`, `deal_id?`, `customer`, `model`, `advisor`, `demonstrator`, `location`, `timezone`, `status`, `start: ts`, `end: ts`, `fleet: bool`, `attendee_count: int`, `additional_advisors: str[]`, `demonstrator_ids: str[]`, `resource_keys: str[]`, `revision: int`. Optional safety, cancellation, outcome, and follow-up fields. | `Scheduled`, `Checked in`, `Completed`, `No-show`, `Cancelled`. Active appointments reserve namespaced advisor and demonstrator keys at the appointment start. One fleet appointment can reserve several resources. |
| `drive_events` | `drive_id`, `enquiry_id`, `status`, outcome feedback, objections and next action, or rescheduling `reason`, `actor`, `before: obj`, and `after: obj` | Records outcome and rescheduling history. |

## Deals, quotes, payments, and inventory

[Quotes](../backend/app/services/quotes.py) · [Payments](../backend/app/services/payments.py) · [Bookings](../backend/app/services/bookings.py) · [Inventory](../backend/app/inventory.py) · [Stock verification](../backend/app/stock_validation.py)

| Collection | Main fields and references | Lifecycle and rules |
| --- | --- | --- |
| `deals` | `enquiry_id`, `customer_id`, `model`, `owner`, `status`, `customer_type`, `fleet_account_id?`, `fleet_demand?: obj[]`, `quote_number?: int`, `latest_quote_id?`, `booking_id?`, `revision: int` | One deal per enquiry. `booking_id` acts as the current commercial lock and can remain set while a refund is open. |
| `quotes` | `deal_id`, `customer_id`, `model`, `number: int`, `revision: int`, `previous_quote_id?`, `status`, `currency`, `quantity: int`, `valid_until: date`, `quote_timezone`, `prior_offer?: obj`, `charge_policy?: obj`, `price_revision`, `specification: obj`, `lines: obj[]`, `vehicle_lines: obj[]`, `fleet: bool`, `total: money`, `discount: money`, `branch_policy_revision: int`, `prepared_by` plus action-specific evidence, actor, timestamps and policy revisions. Superseded revisions may store `superseded_by`. | The quote number versions the offer within a deal. The document revision protects edits. Stored states include `Draft`, `Pending approval`, `Approved`, `Rejected`, `Issued`, `Accepted`, and `Superseded`. The API can derive `Expired` from the validity date. |
| `bookings` | `quote_id`, `deal_id`, `customer_id`, `buyer_name`, `model`, `quote_number: int`, `total: money`, `currency`, `status`, `confirmed_at: ts`, `payment_mode`, `requested_delivery?: date`, `finance_required: bool`, `trade_in_required: bool`, `minimum_deposit: money`, `verified_deposit_at_confirmation: money`, `waiver_id?`, `branch_policy_revision: int`, `revision: int`. Optional retail pointers `unit_id`, `allocation_id`, `delivery_id`, fleet fields `fleet`, `order_lines`, `quantity`, `delivered_quantity`, and cancellation or readiness fields, including `funding_approval?: obj`. | One booking per quote revision. States include `Confirmed`, `Cancellation requested`, `Cancelled`, `Partially delivered`, and `Delivered`. |
| `receipts` | `deal_id`, `reference`, `source`, `status`, `amount: money`, `currency`, optional `booking_id`, `refund_id`, `original_receipt_id`, `expectation_id`, `source_kind`, `verified_by`, `recorded_by`, and `reason` | The ledger is deal-based. `Expected` and `Pending verification` are informational. `Verified` adds to the balance, while `Reversed` and `Refunded` subtract. Each source-reference pair is unique within a branch. |
| `deposit_waivers` | `deal_id`, `reason`, `policy`, `branch_policy_revision: int`, `approved_by` | One waiver per deal. The branch's policy controls whether confirmation can use it. |
| `refunds` | `booking_id`, `deal_id`, `amount: money`, `currency`, `status`, `reference?`, `reason?`, `revision: int` | One refund case per booking. Starts `Pending`, followed by `Failed` or `Verified`. Verification posts a refund receipt. |
| `stock` | `stock_number`, `model`, `colour`, `arrival_date: date`, `purpose`, `status`, `location`, `inventory_source`, `synced_at: ts`, `revision: int`. Optional hold, `booking_id`, `transfer_id`, `status_evidence`, `provider_updated_at: ts`, `source_version`. | A stock number is unique across an organization. Purpose is `Sellable` or `Demonstrator`. States include `Available`, `In transit`, `Unavailable`, `Held`, `Allocated`, and `Delivered`. |
| `allocations` | `booking_id`, `unit_id`, `status`, optional fleet `model`, `value: money`, `ordinal: int`, optional `delivery_id`, `released_at: ts` and provider verification fields `source_version`, `source_verified_at: ts`, `source_valid_until: ts` | States include `Active`, `Released`, `Delivered`, and `Reversed`. The same unit can have historical allocations, with at most one active allocation across the organization. |
| `stock_transfers` | `unit_id`, `stock_number`, `source_branch`, `destination`, `reference`, `status`, `revision: int` and optional acknowledgment and receiving evidence and timestamps | `Requested`, `Acknowledged`, `Received`. The transfer remains scoped to its source. Receiving changes the stock unit's branch. |
| `catalogue_variants` | `id` (stable variant identifier), `brand`, `model`, `variant`, `model_year: int`, `powertrain`, `transmission`, `colours: str[]`, `active: bool`, `revision: int` | The branch catalogue governs new enquiry and fleet demand selections. Discontinue a variant using `active=false`. Existing quotes retain their specification snapshot. |
| `price_lists` | `model` (variant identifier), `effective_from: date`, `price: money`, `currency`, `reference` | One price per branch, variant, and effective date. Quotes use the applicable branch price. Development demo variants provide their sample price until a revision applies. |

### Embedded commercial documents

| Parent and field | BSON shape |
| --- | --- |
| `deals.fleet_demand[]` | `model: str`, `quantity: int`, `allocated_quantity: int`, `delivered_quantity: int`. The authoritative per-unit fulfilment records are allocations and deliveries. |
| `quotes.lines[]` | `description: str`, `amount: money` for the signed line total, `estimated: bool`, `quantity: int`. |
| `quotes.vehicle_lines[]` | `model: str`, `quantity: int`, `price_revision: str`, `specification: obj`, `unit_price: money`. |
| `quotes.specification` and line `specification` | Pricing snapshot containing brand, model, variant, powertrain, transmission, price as a decimal string, and available colours. |
| `bookings.order_lines[]` | Fleet variant `model: str`, requested `quantity: int`, and allocated order value `total_cents: int`. |
| `bookings.checks` and `bookings.unit_checks` | Retail checks keyed by gate. Fleet checks keyed by unit ID and then gate. Gates include `inspection`, `registration`, and `insurance`. The check contains `status`, `reference`, optional `reason`, `recorded_by`, `recorded_at: ts`, and `branch_policy_revision: int`. |

## Fulfilment, aftersales, and privacy

[Fulfilment](../backend/app/fulfillment.py) · [Aftersales](../backend/app/services/aftersales.py) · [Evidence](../backend/app/evidence.py) · [Privacy](../backend/app/privacy.py)

| Collection | Main fields and references | Lifecycle and rules |
| --- | --- | --- |
| `finance_cases` | `booking_id`, `customer_id`, `lender`, `coordinator`, `application_reference`, `consent_reference` (current finance-sharing consent ID), `requested_amount: money`, `status`, optional `evidence_reference`, `conditions`, `approval_expiry: date`, `provider_updated_at: ts`, and `revision: int` | One case per booking. States include `Requested`, `Documents pending`, `Submitted`, `Approved`, `Declined`, `Withdrawn`, and `Disbursed`. |
| `insurance_cases` | `booking_id`, `customer_id`, `provider`, `quote_reference`, `evidence_reference`, `status`, `expires_on?: date`, `revision: int` | One per booking. `Quoted`, `Accepted`, `Issued`. |
| `trade_ins` | `booking_id`, `number: int`, `vehicle`, `owner_name`, `odometer_km: int`, `condition`, `inspection_on: date`, `credit: money`, `status`, `evidence?: obj`, `revision: int` | Numbered appraisals. A new appraisal can supersede an earlier revision. The delivery ledger uses credit once the title has transferred. |
| `deliveries` | `booking_id`, `allocation_id`, `unit_id`, `customer_id`, `quote_id`, `ownership_id`, `task_id`, `actual_at: ts`, `odometer_km: int`, `recipient`, `acknowledgment_reference`, `stock_number`, `model`, `currency`, `total: money` | One handover for an allocation. A fleet delivery carries its unit's portion of the accepted order value. |
| `delivery_reversals` | `delivery_id`, `booking_id`, `reason` | One reversal per delivery. The source delivery remains available for reconciliation. |
| `ownerships` | `delivery_id?`, `customer_id`, `unit_id`, `stock_number`, `model`, `started_at: ts`, `ended_at?: ts`, `status`, `revision`. A transfer records `previous_ownership_id`, `transfer_reference?`, `transfer_reason?`, and `transferred_by`. Optional service counts, last service time, evidence and odometer, next service date, schedule source, retention count, `warranty_expires_on?: date`, and `warranty_reference?`. | Each delivery opens an ownership period. Transfers close the current period and open another for the same unit without copying service or insurance evidence. An active dealership delivery can be reversed. |
| `service_requests` | `ownership_id`, `customer_id`, `model`, `stock_number`, `preferred_at: ts`, `concern`, `state_at: ts`, `status`, `revision: int`, and optional `source_reference`, `odometer_km: int`, `next_due: date`, `schedule_reference`, `provider_updated_at: ts` | States include `Requested`, `Confirmed`, `Attended`, `Completed`, `Cancelled`, and `No-show`. |
| `tasks` | `subject`, `owner`, `status`, optional `drive_id`, `enquiry_id`, `next_action`, or `ownership_id`, `customer_id`, `delivery_id`, `kind`, `due_on: date`, `feedback`, `category`, `resolution`, `follow_up_due: date`, `revision: int` | Shared collection for appointment follow-up and post-delivery satisfaction tasks. |
| `workflow_history` | `family`, `record_id`, `customer_id`, `status`, `actor`, `source`, `occurred_at: ts`, `evidence_reference?` | Append-only finance and workshop statuses, with provider timestamps when supplied. Erasure removes evidence references. |
| `retention` | `ownership_id`, `customer_id`, `enquiry_id`, `kind`, `milestone: date`, `milestone_source?`, `channel`, `purpose`, `consent_id?`, `status`, `sent_at?: ts`, `sent_consent_id?` | Aftersales renewals or upgrades with explicit, consent-checked outreach. Kept separately from privacy and file-retention records. |
| `evidence` | `booking_id`, `category`, `filename?`, `mime`, `size: int`, `sha256?`, `object_key?`, `scanned_at: ts`, `uploaded_by`, plus optional `privacy_status`, `privacy_updated_at: ts`, `on_hold: bool`, `recover_until: ts`, `forced_purge: bool`, `purge_job_id`, and `purged_at: ts` | Categories are `Finance`, `Delivery`, and `Commercial`. Missing privacy status is treated as active. Archiving blocks downloads. Purging removes private object versions and clears sensitive file metadata. |
| `evidence_tickets` | `evidence_id`, `token_id`, `actor`, `expires_at: ts` | Single-use download token hash with 90-second validity. Scope and access are checked when redeemed. |
| `privacy_cases` | `customer_id`, `status`, `reason?`, `requested_by`, `on_hold: bool`, `revision: int`, optional `archived_by`, `recover_until: ts`, `branch_policy_revision: int`, `last_action_*`, `erased_at: ts`, and `purge_serial: int` | `Requested`, `Archived`, `Restored`, `Erased`. At most one open case per organization and customer. Erasure removes identifying fields while retaining business-event references. |

## Identity, configuration, jobs, and audit

[Access](../backend/app/access.py) · [Branch policy](../backend/app/branch_rules.py) · [Commands](../backend/app/commands.py) · [Jobs](../backend/app/jobs.py) · [Worker](../backend/app/worker.py)

| Collection | Main fields and references | Purpose |
| --- | --- | --- |
| `schema_migrations` | `_id: str`, `applied_at: ts` | Database-wide schema marker written after index setup. Production processes require the current marker. |
| `memberships` | `issuer`, `subject`, `organization_id`, `branch_id`, `permissions: str[]`, `active: bool`, `record_scope`, `advisor?`, `updated_at: ts` | An OIDC identity's grants in one branch. Scope is `Branch` or `Assigned`. |
| `organization_guards` | `issuer`, `organization_id`, `revision: int` | Serializes membership updates and protects the last active organization administrator. |
| `login_attempts` | `token` state hash, `verifier`, `nonce`, `expires_at: ts` | One-time OAuth login state. Intended validity is five minutes. |
| `web_sessions` | `token` session hash, `subject`, `csrf`, `expires_at: ts` | Intended validity is eight hours. Workspace access is resolved through memberships for the configured issuer on requests. |
| `branch_rules` | `id: "active"`, `settings: obj`, `revision: int` | Branch-specific settings. Built-in defaults apply when a branch has no override. |
| `intake_counters` | `id: "rotation"`, `position: int` | Branch advisor rotation counter. |
| `contact_guards` | `id` derived from the contact key, `version: int` | Serializes contact creation and matching within a branch. |
| `conversion_requests` | `id` from the conversion idempotency key, `payload` fingerprint, `result: obj` with enquiry, customer, and deal IDs | Preserves safe conversion replay. |
| `commands` | `id` built from operation and idempotency key, `fingerprint`, `actor`, `result?: obj`, `erased?: bool` | Preserves results for repeatable business commands. Privacy erasure can clear the result while retaining a replay marker. |
| `jobs` | `kind`, `actor`, `issuer?`, `advisor_scope?`, `status`, `revision: int`, optional `attempts: int`, `available_at: ts`, `lease_id`, `lease_until: ts`, `expires_at: ts`, and kind-specific payload | Shared collection for import, export, signed provider events, drive reminders, retention messages and evidence purge. Workers claim jobs with leases. |
| `job_rows` | `job_id`, `row: int`, `status`, `enquiry_id?`, `message?` | Result of an individual import row. |
| `report_snapshots` | `kind?`, `actor`, `advisor_scope?`, `report: obj`, `expires_at: ts` | Preserves the report measures and source identifiers used for drill-down and export. Current snapshot validity is two hours. New summary and drill-down responses recheck the report owner, branch, and record scope. |
| `operations_counters` | `code`, `hour: ts`, `count: int`, `expires_at: ts` with organization and branch scope. | UTC hour buckets for slot and stock conflict alerts. Counters expire after two days. |
| `audit_events` | `event`, `actor`, `record_id?`, `request_id?`, `change_summary?: obj`, event-specific metadata | Append-only audit history with redacted changes. Direct denied-access events also carry `category` and `method`. |
| `outbox` | `event`, `record_id?`, `payload?: obj`, `status`, event-specific fields | Side-effect event record written with business changes. Conversion events can carry identifiers directly instead of an embedded payload. |

Login, session, membership, organization-guard and schema migration documents use the identity keys listed in the table. The intake counter is created by an upsert with its branch key and position.

### Branch settings and job variants

| Document | Embedded or variant fields |
| --- | --- |
| `branch_rules.settings` | `timezone`, `weekdays: int[]`, `opens_at`, `closes_at`, `intake_assignment`, `advisors: str[]`, `rotation_advisors: str[]`, `drive_locations: str[]`, `late_drive_cancellation_minutes: int`, `first_contact_minutes: int`, `satisfaction_business_days: int`, `advisor_discount_limit` and `minimum_deposit` as decimal strings, `reviewer_discount_limit?: decimal string`, `registration_rate_percent?: decimal string`, `tax_rate_percent?: decimal string`, `quote_charge_reference?: str`, `separate_quote_approver: bool`, `max_quote_valid_days: int`, `deposit_waiver_allowed: bool`, `waivable_delivery_checks: str[]`, `allowed_funding_arrangements: str[]`, `stock_max_age_seconds: int`, `archive_recovery_days: int`. |
| `jobs` enquiry import | `valid_count`, `errors[]`, and staged `inputs[]` containing CSV row numbers and parsed input, including optional original intake time. Terminal jobs can remove staged inputs. |
| `jobs` export | `export_kind`, optional `report_snapshot_id`, and temporary CSV `snapshot`. Completed downloads expire after 24 hours. |
| `jobs` provider event | `source`, `source_id`, `occurred_at: ts`, `payload?: obj`, `fingerprint`. Lead jobs can store `enquiry_id` and clear contact payloads at a terminal state. |
| `jobs` drive reminder | `drive_id`, `appointment_start: ts`, optional `sent_at: ts`. |
| `jobs` retention message | `retention_id`. One job per proposal. The worker loads the channel and current consent when sending. |
| `jobs` evidence purge | `evidence_id`. A purge-in-progress may also be linked from the evidence document. |

The active branch roster contains up to 100 advisor names, unique regardless of case. Rotation uses an ordered subset of active advisor names. New owner assignments and test-drive scheduling validate names against the relevant branch roster. Historical records retain their recorded advisor names. Appointment times use the branch time zone and opening hours. New appointments use one of up to 30 configured test-drive locations. Existing rules documents without an explicit roster use the legacy development names until an administrator saves the branch rules.

When a branch configures quote charges, the quote snapshots the approved reference, vehicle subtotal, and rates in `charge_policy`. Its stored line amounts freeze the result. `prior_offer` stores the preceding quote’s number, total, and discount for review. Existing records can omit either object.

Historical enquiry imports and signed lead events can store `received_at: ts` alongside `created_at`, which records when the CRM created the document. CSV records with an original received time also store `historical_import: bool`. Intake and response SLA reports use `received_at` when present.

A booking may embed a verified `funding_approval` with kind, amount, finance case ID, validity date, evidence reference, approver, and policy revision. Readiness evaluates it separately from verified receipt entries and excludes it after expiry or a lender state change.

## Indexes and constraints

Unless noted, compound keys in this table start with `organization_id`, then `branch_id`. Every collection has MongoDB's `_id` index. `operations_counters` has a scoped unique `code, hour` index and TTL on `expires_at`. `workflow_history` indexes scoped `family, record_id, occurred_at DESC, id DESC`. Schema setup also creates the standard unique scoped `id` index for the collections using that identity envelope. [Index definitions](../backend/app/schema_setup.py)

| Collection | Additional keys and conditions |
| --- | --- |
| Worklist collections | Scope plus timestamp descending and `id` descending, scope plus multikey `search_keys`, and scope plus `search_version`. Worklists with status filters also index scope, `status`, timestamp descending, and `id` descending. Enquiries and deals also index scope, `owner`, timestamp descending, and `id` descending. |
| `enquiries` | Unique `source, source_reference` for string references only. History lookup `customer_id, created_at DESC, id DESC`. Scope plus `received_at` supports historical intake reporting. |
| `customers` | Nonunique `phone_key` and `email_key` lookup indexes. |
| `deals`, `quotes`, `bookings` | Unique `enquiry_id`, `deal_id, number`, and `quote_id` respectively. |
| `receipts`, `deposit_waivers`, `refunds` | Unique `source, reference`, `deal_id`, and `booking_id` respectively. |
| `finance_cases`, `insurance_cases`, `trade_ins` | Unique `booking_id`, `booking_id`, and `booking_id, number` respectively. |
| `stock`, `allocations` | Unique `(organization_id, stock_number)`. Unique `(organization_id, unit_id)` for allocations where status is `Active`. Both exclude branch from the uniqueness key. |
| `stock` demonstrators | Scope plus `model, purpose, status, stock_number` for selecting an available demonstrator by variant. |
| `drives` | Unique `advisor, start` and `demonstrator, start` for `Scheduled` or `Checked in`. Unique multikey `resource_keys, start` for those states when `resource_keys` exists. Schema setup backfills legacy resource keys. |
| `deliveries`, `delivery_reversals` | Unique `allocation_id` and `delivery_id` respectively. |
| `ownerships` | Unique scoped `delivery_id` for string values and unique `(organization_id, unit_id)` for `Active` ownership. Schema setup adds revisions to older rows and replaces the legacy non-partial delivery index after establishing the replacement. |
| `activities` | Scope plus `customer_id, created_at DESC, id DESC` for customer activity. |
| `fleet_accounts`, `fleet_contacts`, `price_lists`, `retention` | Unique `reference_key`, `account_id, customer_id`, `model, effective_from`, and `ownership_id, kind, milestone` respectively. |
| `customer_shares` | Unique `customer_id, destination, destination_advisor` for `Active` shares. |
| `privacy_cases` | Unique `(organization_id, customer_id)` for `Requested` or `Archived`. Branch is excluded from this key. |
| `memberships`, `organization_guards` | Unique `(issuer, subject, organization_id, branch_id)` and `(issuer, organization_id)` respectively. |
| `login_attempts`, `web_sessions`, `evidence_tickets` | Global unique token hashes in their respective collections, using `token` or `token_id`. TTL on `expires_at`. |
| `jobs`, `job_rows`, `report_snapshots` | Jobs use unique scoped `source, source_id` for provider events, an unscoped `status, available_at, lease_until` lease index, and scoped `status, available_at` for operations. Report snapshots index scope plus `created_at DESC` for freshness checks. Import rows have unique scoped `job_id, row`. Jobs and report snapshots use TTL on `expires_at`. |

TTL is cleanup by MongoDB. API paths that redeem sessions, download tickets, or export snapshots also check expiry before use. Cross-document operations such as booking plus allocation and handover plus ownership rely on transactions and scoped revision checks.
