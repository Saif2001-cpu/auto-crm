"""Inspect a restored CRM database before enabling writes."""

import argparse
import asyncio
import json

from bson import Decimal128
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

from .settings import database_settings


async def count_matches(collection, pipeline):
    cursor = await collection.aggregate([*pipeline, {"$count": "count"}], maxTimeMS=60000, allowDiskUse=True)
    rows = await cursor.to_list(1)
    return rows[0]["count"] if rows else 0


def join(scope, collection, local_field, other_field, match=None):
    return {"$lookup": {
        "from": collection, "localField": local_field, "foreignField": other_field,
        "let": {"branch": "$branch_id"},
        "pipeline": [{"$match": {**scope, "$expr": {"$eq": ["$branch_id", "$$branch"]}, **(match or {})}},
                     {"$limit": 2}],
        "as": "linked",
    }}


async def reconciliation(db, organization):
    scope = {"organization_id": organization}
    scoped = {"$match": scope}
    active = {"$match": {**scope, "status": "Active"}}
    result = {"counts": {}, "anomalies": {}}
    for name in ("customers", "enquiries", "stock", "quotes", "bookings", "allocations", "receipts", "deliveries"):
        result["counts"][name] = await db[name].count_documents(scope, maxTimeMS=60000)

    checks = {
        "multiple_active_allocations_per_unit": (db.allocations, [
            active, {"$group": {"_id": "$unit_id", "count": {"$sum": 1}}}, {"$match": {"count": {"$gt": 1}}},
        ]),
        "active_allocations_without_matching_stock": (db.allocations, [
            active, join(scope, "stock", "unit_id", "id", {"status": "Allocated"}),
            {"$match": {"$or": [{"linked": []}, {"$expr": {"$ne": ["$booking_id", {"$first": "$linked.booking_id"}]}}]}},
        ]),
        "active_allocations_without_open_booking": (db.allocations, [
            active, join(scope, "bookings", "booking_id", "id",
                         {"status": {"$in": ["Confirmed", "Partially delivered", "Cancellation requested"]}}),
            {"$match": {"linked": []}},
        ]),
        "allocated_stock_without_matching_allocation": (db.stock, [
            {"$match": {**scope, "status": "Allocated"}},
            join(scope, "allocations", "id", "unit_id", {"status": "Active"}),
            {"$match": {"$or": [{"linked": []}, {"$expr": {"$ne": ["$booking_id", {"$first": "$linked.booking_id"}]}}]}},
        ]),
        "duplicate_receipt_references": (db.receipts, [
            scoped, {"$group": {"_id": {"branch": "$branch_id", "source": "$source", "reference": "$reference"},
                                "count": {"$sum": 1}}}, {"$match": {"count": {"$gt": 1}}},
        ]),
        "receipts_without_deal": (db.receipts, [
            scoped, join(scope, "deals", "deal_id", "id"), {"$match": {"linked": []}},
        ]),
        "bookings_with_missing_or_mismatched_quote": (db.bookings, [
            scoped, join(scope, "quotes", "quote_id", "id"),
            {"$match": {"$or": [{"linked": []},
                {"$expr": {"$ne": ["$deal_id", {"$first": "$linked.deal_id"}]}},
                {"$expr": {"$ne": ["$total", {"$first": "$linked.total"}]}},
            ]}},
        ]),
    }
    for name, (collection, pipeline) in checks.items():
        result["anomalies"][name] = await count_matches(collection, pipeline)
    cursor = await db.receipts.aggregate([
        scoped, {"$group": {"_id": {"currency": "$currency", "status": "$status"},
                            "amount": {"$sum": "$amount"}}}, {"$sort": {"_id.currency": 1, "_id.status": 1}},
    ], maxTimeMS=60000)
    result["receipt_totals"] = [
        {**row["_id"], "amount": str(row["amount"].to_decimal() if isinstance(row["amount"], Decimal128) else row["amount"])}
        async for row in cursor
    ]
    return result


async def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="Name of the isolated database to inspect")
    parser.add_argument("--organization", required=True)
    args = parser.parse_args()
    uri, name = database_settings(database=args.database)
    try:
        async with AsyncMongoClient(uri, tz_aware=True, serverSelectionTimeoutMS=10000) as client:
            result = await reconciliation(client[name], args.organization)
    except PyMongoError as error:
        raise SystemExit(f"Reconciliation could not finish ({type(error).__name__}).") from None
    print(json.dumps(result, indent=2))
    if not any(result["counts"].values()):
        raise SystemExit("No records found for the requested organization. Check the database and organization.")
    if any(result["anomalies"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(run())
