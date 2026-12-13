from datetime import datetime, time, timedelta

from ..branch_rules import branch_rules
from ..commands import now
from ..fulfillment import readiness
from ..models.appointments import ACTIVE
from ..models.commercial import BOOKING_OPEN
from ..policy import visible_query
from ..workspace import scoped

LIMIT = 5


async def workspace_actions(db):
    rules, _ = await branch_rules(db)
    local_day = now().astimezone(rules.zone).date()
    start = datetime.combine(local_day, time.min, rules.zone)
    end = datetime.combine(local_day + timedelta(days=1), time.min, rules.zone)
    drives = await db.drives.find(await visible_query(
        db.drives, status={"$in": ACTIVE}, start={"$gte": start, "$lt": end},
    ), {"_id": 0, "id": 1, "model": 1, "start": 1, "status": 1}).sort([("start", 1), ("id", 1)]).limit(LIMIT).to_list()

    criteria = await visible_query(db.bookings, status={"$in": sorted(BOOKING_OPEN)})
    pending = await db.bookings.aggregate([
        {"$match": {**criteria, "unit_id": None}},
        {"$sort": {"confirmed_at": 1, "id": 1}},
        {"$lookup": {
            "from": "allocations", "localField": "id", "foreignField": "booking_id",
            "pipeline": [
                {"$match": scoped(status={"$in": ["Active", "Delivered"]})},
                {"$group": {"_id": "$model", "quantity": {"$sum": 1}}},
            ],
            "as": "fulfilled",
        }},
        {"$match": {"$expr": {"$or": [
            {"$ne": [{"$ifNull": ["$fleet", False]}, True]},
            {"$anyElementTrue": [{"$map": {
                "input": {"$ifNull": ["$order_lines", []]}, "as": "line",
                "in": {"$lt": [
                    {"$sum": {"$map": {
                        "input": "$fulfilled", "as": "allocation",
                        "in": {"$cond": [{"$eq": ["$$allocation._id", "$$line.model"]}, "$$allocation.quantity", 0]},
                    }}}, "$$line.quantity",
                ]},
            }}]},
        ]}}},
        {"$limit": LIMIT},
        {"$project": {"_id": 0, "id": 1, "model": 1, "status": 1}},
    ], maxTimeMS=5000)
    to_allocate = await pending.to_list()

    bookings = db.bookings.find({**criteria, "$or": [{"unit_id": {"$type": "string"}}, {"fleet": True}]})
    handovers = []
    async for booking in bookings.sort([("confirmed_at", -1), ("id", 1)]).limit(LIMIT):
        unit_id = None
        if booking.get("fleet"):
            allocation = await db.allocations.find_one(
                scoped(booking_id=booking["id"], status="Active"), {"unit_id": 1}, sort=[("id", 1)],
            )
            if not allocation:
                continue
            unit_id = allocation["unit_id"]
        state = await readiness(db, booking, unit_id=unit_id)
        handovers.append({"id": booking["id"], "model": booking["model"],
                          "blockers": [gate["label"] for gate in state["gates"] if not gate["ready"]]})

    return {"today": local_day.isoformat(), "timezone": rules.timezone,
            "drives": drives, "to_allocate": to_allocate, "handovers": handovers}
