"""Initialize database indexes before starting production application replicas."""

import asyncio
from datetime import UTC, datetime

from pymongo import ASCENDING, AsyncMongoClient
from pymongo.errors import PyMongoError

from .models.appointments import ACTIVE
from .settings import database_settings
from .worklists import WORKLISTS

SCHEMA_VERSION = "enterprise-controls-v1"


async def initialize_database(db):
    collections = (
        db.enquiries, db.drives, db.customers, db.deals, db.contact_guards, db.conversion_requests,
        db.audit_events, db.outbox, db.tasks, db.drive_events, db.commands,
        db.stock, db.catalogue_variants, db.quotes, db.bookings, db.receipts, db.deposit_waivers, db.allocations, db.refunds,
        db.finance_cases, db.insurance_cases, db.trade_ins, db.deliveries, db.delivery_reversals,
        db.ownerships, db.service_requests, db.workflow_history, db.activities, db.consents, db.stock_transfers, db.jobs, db.job_rows, db.fleet_accounts, db.fleet_contacts, db.price_lists, db.retention, db.evidence, db.evidence_tickets, db.customer_shares, db.report_snapshots, db.branch_rules, db.privacy_cases, db.intake_counters,
    )
    for collection in collections:
        await collection.create_index(
            [("organization_id", ASCENDING), ("branch_id", ASCENDING), ("id", ASCENDING)],
            unique=True,
        )
    await db.enquiries.create_index(
        [("organization_id", 1), ("branch_id", 1), ("source", 1), ("source_reference", 1)],
        unique=True, partialFilterExpression={"source_reference": {"$type": "string"}},
    )
    await db.enquiries.create_index(
        [("organization_id", 1), ("branch_id", 1), ("customer_id", 1), ("created_at", -1), ("id", -1)],
    )
    await db.enquiries.create_index(
        [("organization_id", 1), ("branch_id", 1), ("received_at", 1)], name="historical_intake_date",
    )
    await db.deals.create_index(
        [("organization_id", 1), ("branch_id", 1), ("enquiry_id", 1)], unique=True,
    )
    for contact_key in ("phone_key", "email_key"):
        await db.customers.create_index([("organization_id", 1), ("branch_id", 1), (contact_key, 1)])
    await db.stock.create_index([("organization_id", 1), ("stock_number", 1)], unique=True)
    await db.workflow_history.create_index(
        [(field, 1) for field in ("organization_id", "branch_id", "family", "record_id")] + [("occurred_at", -1), ("id", -1)],
        name="workflow_record_history",
    )
    await db.stock.create_index(
        [(field, 1) for field in ("organization_id", "branch_id", "model", "purpose", "status", "stock_number")],
        name="available_model_demonstrators",
    )
    for collection, fields in (
        (db.quotes, ["deal_id", "number"]), (db.bookings, ["quote_id"]),
        (db.receipts, ["source", "reference"]), (db.deposit_waivers, ["deal_id"]),
        (db.refunds, ["booking_id"]), (db.finance_cases, ["booking_id"]), (db.insurance_cases, ["booking_id"]),
        (db.trade_ins, ["booking_id", "number"]), (db.deliveries, ["allocation_id"]),
        (db.delivery_reversals, ["delivery_id"]),
        (db.price_lists, ["model", "effective_from"]), (db.retention, ["ownership_id", "kind", "milestone"]), (db.fleet_accounts, ["reference_key"]), (db.fleet_contacts, ["account_id", "customer_id"]),
    ):
        await collection.create_index(
            [(key, 1) for key in ("organization_id", "branch_id", *fields)], unique=True,
        )
    await db.allocations.create_index(
        [("organization_id", 1), ("unit_id", 1)], unique=True,
        partialFilterExpression={"status": "Active"},
    )
    await db.ownerships.create_index(
        [("organization_id", 1), ("unit_id", 1)], unique=True,
        partialFilterExpression={"status": "Active"}, name="one_active_ownership_per_unit",
    )
    await db.ownerships.create_index(
        [("organization_id", 1), ("branch_id", 1), ("delivery_id", 1)], unique=True,
        partialFilterExpression={"delivery_id": {"$type": "string"}}, name="one_ownership_per_delivery",
    )
    legacy_ownership_index = "organization_id_1_branch_id_1_delivery_id_1"
    if legacy_ownership_index in await db.ownerships.index_information():
        await db.ownerships.drop_index(legacy_ownership_index)
    await db.ownerships.update_many({"revision": {"$exists": False}}, {"$set": {"revision": 1}})
    await db.activities.create_index(
        [("organization_id", 1), ("branch_id", 1), ("customer_id", 1), ("created_at", -1), ("id", -1)],
        name="customer_activity_history",
    )
    for resource in ("advisor", "demonstrator"):
        await db.drives.create_index(
            [(key, ASCENDING) for key in ("organization_id", "branch_id", resource, "start")],
            unique=True,
            name=f"active_{resource}_slot",
            partialFilterExpression={"status": {"$in": ACTIVE}},
        )
    await db.drives.update_many(
        {"resource_keys": {"$exists": False}, "advisor": {"$type": "string"},
         "demonstrator": {"$type": "string"}},
        [{"$set": {"resource_keys": [
            {"$concat": ["advisor:", "$advisor"]}, {"$concat": ["demonstrator:", "$demonstrator"]},
        ]}}],
    )
    await db.drives.create_index(
        [(key, 1) for key in ("organization_id", "branch_id", "resource_keys", "start")],
        unique=True, name="active_appointment_resources",
        partialFilterExpression={"status": {"$in": ACTIVE}, "resource_keys": {"$exists": True}},
    )
    for name in ("login_attempts", "web_sessions"):
        await db[name].create_index("token", unique=True)
        await db[name].create_index("expires_at", expireAfterSeconds=0)
    await db.memberships.create_index(
        [(field, 1) for field in ("issuer", "subject", "organization_id", "branch_id")], unique=True,
    )
    await db.job_rows.create_index(
        [(field, 1) for field in ("organization_id", "branch_id", "job_id", "row")], unique=True,
    )
    await db.customer_shares.create_index(
        [(key, 1) for key in ("organization_id", "branch_id", "customer_id", "destination", "destination_advisor")],
        unique=True, partialFilterExpression={"status": "Active"},
    )
    await db.jobs.create_index("expires_at", expireAfterSeconds=0)
    await db.operations_counters.create_index(
        [("organization_id", 1), ("branch_id", 1), ("code", 1), ("hour", 1)], unique=True,
    )
    await db.operations_counters.create_index("expires_at", expireAfterSeconds=0)
    await db.report_snapshots.create_index("expires_at", expireAfterSeconds=0)
    await db.jobs.create_index([("status", 1), ("available_at", 1), ("lease_until", 1)])
    await db.jobs.create_index(
        [("organization_id", 1), ("branch_id", 1), ("status", 1), ("available_at", 1)],
        name="branch_jobs_status",
    )
    await db.report_snapshots.create_index(
        [("organization_id", 1), ("branch_id", 1), ("created_at", -1)], name="branch_latest_report",
    )
    await db.jobs.create_index(
        [(key, 1) for key in ("organization_id", "branch_id", "source", "source_id")],
        unique=True, partialFilterExpression={"kind": "Provider event"},
    )
    await db.privacy_cases.create_index(
        [(field, 1) for field in ("organization_id", "customer_id")], unique=True,
        partialFilterExpression={"status": {"$in": ["Requested", "Archived"]}},
    )
    await db.evidence_tickets.create_index("token_id", unique=True)
    await db.evidence_tickets.create_index("expires_at", expireAfterSeconds=0)
    ordered = [("organization_id", 1), ("branch_id", 1)]
    for listing in WORKLISTS.values():
        collection = db[listing.collection]
        tail = [(listing.timestamp, -1), ("id", -1)]
        await collection.create_index(ordered + tail, name="worklist_recent")
        await collection.create_index(ordered + [("search_keys", 1)], name="worklist_search")
        await collection.create_index(ordered + [("search_version", 1)], name="worklist_search_version")
        if listing.statuses:
            await collection.create_index(ordered + [("status", 1)] + tail, name="worklist_status")
        if listing.collection in {"enquiries", "deals"}:
            await collection.create_index(ordered + [("owner", 1)] + tail, name="worklist_owner")
    await db.organization_guards.create_index([("issuer", 1), ("organization_id", 1)], unique=True)
    await db.schema_migrations.update_one(
        {"_id": SCHEMA_VERSION}, {"$setOnInsert": {"applied_at": datetime.now(UTC)}}, upsert=True,
    )


async def require_database_schema(db):
    marker = await db.schema_migrations.find_one({"_id": SCHEMA_VERSION}, {"_id": 1})
    if not marker:
        raise RuntimeError("Apply the database schema before startup with python -m app.schema_setup.")


async def run():
    uri, name = database_settings()
    try:
        async with AsyncMongoClient(uri, tz_aware=True, serverSelectionTimeoutMS=10000) as client:
            topology = await client.admin.command("hello")
            if not (topology.get("setName") or topology.get("msg") == "isdbgrid"):
                raise SystemExit("Database schema setup requires a replica set or cluster.")
            db = client[name] if name else client.get_default_database(default="fieldwork_auto")
            await initialize_database(db)
    except PyMongoError as error:
        raise SystemExit(f"Database schema setup failed ({type(error).__name__}). Review connectivity and index privileges.") from None
    print(f"Applied database schema {SCHEMA_VERSION}.")


if __name__ == "__main__":
    asyncio.run(run())
