# Automotive CRM database ERD

[Collection schema and indexes](database-schema.md) · [Requirements document](Automotive-CRM-Requirements.docx)

These diagrams describe the MongoDB model implemented in the backend. Each box names a collection. `PK` denotes the application's scoped identifier or a composite identity. MongoDB assigns a separate `_id`. `FK` denotes a reference resolved by the backend. Solid connectors show required workflow links, while dotted connectors show optional, legacy, or conditional links. An entity may appear in more than one view.

The worklist search fields shown on selected collections are derived from fields on the same document. Their lookup indexes are in the [schema](database-schema.md#indexes-and-constraints).

## Customers, enquiries, and test drives

```mermaid
erDiagram
    direction LR
    customers |o..o{ enquiries : "links contact"
    customers ||--o{ customerShares : "permits sharing"
    customers ||--o{ consents : "records consent"
    customers ||--o{ fleetContacts : "serves as contact"
    fleetAccounts ||--o{ fleetContacts : "assigns contacts"
    customers |o..o{ fleetAccounts : "names primary contact"
    fleetAccounts |o..o{ enquiries : "groups enquiries"
    enquiries |o..o{ activities : "logs enquiry activity"
    customers |o..o{ activities : "logs customer activity"
    enquiries ||--o{ drives : "schedules drives"
    drives ||--o{ driveEvents : "records changes"
    enquiries ||--o| deals : "converts to deal"
    customers ||--o{ deals : "holds deals"
    fleetAccounts |o..o{ deals : "groups fleet deals"
    deals |o..o{ drives : "references converted deal"
    enquiries |o..o| enquiries : "hands off to"

    customers {
        string[] search_keys
        int search_version
        string id PK
        string name
        string phone_key
        string email_key
        string privacy_status
    }
    enquiries {
        string[] search_keys
        int search_version
        string id PK
        string customer_id FK
        string fleet_account_id FK
        string handoff_source_id FK
        string owner
        string status
        datetime received_at
        boolean historical_import
    }
    fleetAccounts["fleet_accounts"] {
        string id PK
        string primary_contact_id FK
        string company_reference
    }
    fleetContacts["fleet_contacts"] {
        string id PK
        string account_id FK
        string customer_id FK
        string role
    }
    customerShares["customer_shares"] {
        string id PK
        string customer_id FK
        string destination
        string destination_advisor
        string status
    }
    activities {
        string id PK
        string enquiry_id FK
        string customer_id FK
        string kind
        datetime due_at
        int revision
    }
    consents {
        string id PK
        string customer_id FK
        string purpose
        string channel
        string decision
    }
    drives {
        string[] search_keys
        int search_version
        string id PK
        string enquiry_id FK
        string deal_id FK
        datetime start
        string[] resource_keys
        string status
    }
    driveEvents["drive_events"] {
        string id PK
        string drive_id FK
        string enquiry_id FK
        string status
    }
    deals {
        string[] search_keys
        int search_version
        string id PK
        string enquiry_id FK
        string customer_id FK
        string fleet_account_id FK
        object[] fleet_demand
    }
```

`customer_id` can be absent on legacy enquiries. The enquiry-to-deal link is unique in a branch. A handoff keeps the original enquiry and creates a destination enquiry. Appointment resources are embedded keys. Static demo IDs and stock-backed demonstrator numbers both appear in the drive model.

## Quotes, payments, and stock

```mermaid
erDiagram
    direction LR
    deals ||--o{ quotes : "versions offer"
    quotes ||--o| bookings : "freezes accepted terms"
    deals ||--o{ bookings : "tracks booking history"
    deals ||--o{ receipts : "holds ledger"
    deals ||--o| depositWaivers : "permits waiver"
    depositWaivers |o..o{ bookings : "satisfies deposit"
    bookings ||--o| refunds : "requests refund"
    refunds |o..o{ receipts : "posts refund"
    bookings |o..o{ receipts : "references booking"
    receipts |o..o{ receipts : "verifies or reverses"
    bookings ||--o{ allocations : "reserves units"
    stock ||--o{ allocations : "tracks allocations"
    stock ||--o{ stockTransfers : "moves between branches"
    catalogueVariants |o..o{ stock : "identifies variant"
    catalogueVariants |o..o{ priceLists : "has price revisions"
    priceLists }o..o{ quotes : "provides price versions"

    deals {
        string id PK
        string latest_quote_id FK
        string booking_id FK
    }
    quotes {
        string id PK
        string deal_id FK
        int number
        string status
        object[] lines
        object[] vehicle_lines
        decimal128 total
        object charge_policy
        object prior_offer
    }
    bookings {
        string[] search_keys
        int search_version
        string id PK
        string quote_id FK
        string deal_id FK
        string customer_id FK
        string status
        object[] order_lines
        decimal128 total
        object funding_approval
    }
    receipts {
        string id PK
        string deal_id FK
        string booking_id FK
        string refund_id FK
        string original_receipt_id FK
        string expectation_id FK
        decimal128 amount
        string status
    }
    depositWaivers["deposit_waivers"] {
        string id PK
        string deal_id FK
        int branch_policy_revision
    }
    refunds {
        string id PK
        string booking_id FK
        string deal_id FK
        decimal128 amount
        string status
    }
    allocations {
        string id PK
        string booking_id FK
        string unit_id FK
        string source_version
        string status
    }
    stock {
        string[] search_keys
        int search_version
        string id PK
        string stock_number
        string model
        string status
    }
    stockTransfers["stock_transfers"] {
        string id PK
        string unit_id FK
        string source_branch
        string destination
        string status
    }
    catalogueVariants["catalogue_variants"] {
        string id PK
        string brand
        string model
        string variant
        int model_year
        string powertrain
        string transmission
        string_array colours
        boolean active
        int revision
    }
    priceLists["price_lists"] {
        string id PK
        string model
        string effective_from
        decimal128 price
    }
```

The diagram shows historical bookings and allocations. The deal holds a current booking pointer, and each stock unit has at most one active allocation. For managed variants, quote prices are embedded snapshots with source revision IDs. Development demo variants can supply specification and pricing from built-in samples.

## Fulfilment, aftersales, and privacy

```mermaid
erDiagram
    direction LR
    customers ||--o{ bookings : "holds bookings"
    bookings ||--o| financeCases : "tracks finance"
    financeCases |o..o{ workflowHistory : "records lender statuses"
    serviceRequests |o..o{ workflowHistory : "records workshop statuses"
    bookings ||--o| insuranceCases : "tracks insurance"
    bookings ||--o{ tradeIns : "versions appraisal"
    bookings ||--o{ deliveries : "records handovers"
    allocations ||--o| deliveries : "fulfils allocation"
    deliveries ||--o| deliveryReversals : "records reversal"
    deliveries |o..|| ownerships : "creates initial ownership"
    customers ||--o{ ownerships : "owns vehicles"
    ownerships |o..o| ownerships : "precedes transfer"
    ownerships ||--o{ serviceRequests : "requests service"
    ownerships ||--o{ retention : "starts follow-up"
    consents ||--o{ retention : "authorizes channel"
    drives |o..o{ tasks : "queues drive follow-up"
    deliveries |o..o| tasks : "queues satisfaction task"
    bookings ||--o{ evidence : "holds evidence"
    evidence ||--o{ evidenceTickets : "issues download tickets"
    customers ||--o{ privacyCases : "tracks privacy requests"

    customers
    drives
    consents
    bookings {
        string id PK
        string customer_id FK
        object checks
        object unit_checks
    }
    allocations {
        string id PK
        string unit_id FK
        string status
    }
    financeCases["finance_cases"] {
        string id PK
        string booking_id FK
        string status
    }
    insuranceCases["insurance_cases"] {
        string id PK
        string booking_id FK
        string status
    }
    tradeIns["trade_ins"] {
        string id PK
        string booking_id FK
        int number
        string status
    }
    deliveries {
        string id PK
        string booking_id FK
        string allocation_id FK
        string unit_id FK
        datetime actual_at
    }
    deliveryReversals["delivery_reversals"] {
        string id PK
        string delivery_id FK
        string booking_id FK
    }
    ownerships {
        string id PK
        string delivery_id FK
        string customer_id FK
        string unit_id FK
        string previous_ownership_id FK
        datetime started_at
        datetime ended_at
        string status
        int revision
    }
    workflowHistory["workflow_history"] {
        string id PK
        string family
        string record_id FK
        string customer_id FK
        datetime occurred_at
        string status
        string source
    }
    serviceRequests["service_requests"] {
        string id PK
        string ownership_id FK
        datetime preferred_at
        string status
    }
    retention {
        string id PK
        string ownership_id FK
        string consent_id FK
        string enquiry_id FK
        string kind
    }
    tasks {
        string id PK
        string drive_id FK
        string delivery_id FK
        string ownership_id FK
        string status
    }
    evidence {
        string id PK
        string booking_id FK
        string object_key
        string privacy_status
    }
    evidenceTickets["evidence_tickets"] {
        string id PK
        string evidence_id FK
        string token_id UK
        datetime expires_at
    }
    privacyCases["privacy_cases"] {
        string id PK
        string customer_id FK
        string status
        bool on_hold
        datetime recover_until
    }
```

Test-drive and post-delivery tasks share one collection. Each delivery creates an ownership record and a satisfaction task in a transaction. A reversal preserves the source delivery, ends its ownership and creates a replacement allocation. Ticket documents point to evidence metadata, while the file bytes live in private object storage.

## Identity, jobs, and audit

```mermaid
erDiagram
    direction LR
    webSessions }o..o{ memberships : "resolves subject grants"
    organizationGuards ||..o{ memberships : "serializes changes"
    jobs ||--o{ jobRows : "records import results"
    reportSnapshots |o..o{ jobs : "supplies report export"
    drives |o..o{ jobs : "schedules reminders"
    evidence |o..o{ jobs : "schedules purge"
    enquiries ||--o{ conversionRequests : "replays conversion"

    drives
    evidence
    enquiries
    memberships {
        string issuer PK
        string subject PK
        string organization_id PK
        string branch_id PK
        string[] permissions
    }
    webSessions["web_sessions"] {
        string token UK
        string subject
        datetime expires_at
    }
    loginAttempts["login_attempts"] {
        string token UK
        string nonce
        datetime expires_at
    }
    organizationGuards["organization_guards"] {
        string issuer PK
        string organization_id PK
        int revision
    }
    schemaMigrations["schema_migrations"] {
        string _id PK
        datetime applied_at
    }
    branchRules["branch_rules"] {
        string id PK
        int revision
        object settings "Includes advisor roster, appointment locations, late cancellations, and quote charges"
    }
    intakeCounters["intake_counters"] {
        string id PK
        int position
    }
    contactGuards["contact_guards"] {
        string id PK
        int version
    }
    reportSnapshots["report_snapshots"] {
        string id PK
        object report
        datetime expires_at
    }
    jobs {
        string id PK
        string kind
        string status
        datetime lease_until
    }
    jobRows["job_rows"] {
        string id PK
        string job_id FK
        int row
        string status
    }
    conversionRequests["conversion_requests"] {
        string id PK
        string payload
        object result
    }
    commands {
        string id PK
        string fingerprint
        object result
        bool erased
    }
    operationsCounters["operations_counters"] {
        string code PK
        datetime hour PK
        int count
        datetime expires_at
    }
    auditEvents["audit_events"] {
        string id PK
        string event
        string record_id
        string request_id
        object change_summary
    }
    outbox {
        string id PK
        string event
        string record_id
        object payload
    }
```

The conversion link uses `conversion_requests.result.enquiry_id`. Generic commands, audit events, and outbox records refer to several record types through embedded results or event identifiers. Authentication grants resolve the session's subject through the configured OIDC issuer. Organization and branch scope lives on records and memberships.
