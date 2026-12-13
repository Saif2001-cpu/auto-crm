from ..commands import (
    check_revision,
    event,
    load,
    now,
    once,
    render_record,
    revise,
    touch_customer,
)
from ..errors import ApplicationError
from ..workspace import current_actor, new_record, scoped
from .customer_activity import home_customer


async def transfer_ownership(db, ownership_id, data, tag, key):
    async def transfer(session):
        previous = await load(db.ownerships, ownership_id, session)
        check_revision(previous, tag)
        if previous["status"] != "Active":
            raise ApplicationError(409, "Choose the vehicle’s current ownership record.")
        if previous["customer_id"] == data.customer_id:
            raise ApplicationError(422, "Choose a different customer.")
        old_customer = await home_customer(db, previous["customer_id"], session)
        new_customer = await home_customer(db, data.customer_id, session)
        await touch_customer(db, old_customer, session)
        await touch_customer(db, new_customer, session)
        if await db.service_requests.find_one(
            scoped(ownership_id=ownership_id, status={"$in": ["Confirmed", "Attended"]}), {"_id": 1}, session=session,
        ):
            raise ApplicationError(409, "Resolve the confirmed workshop appointment before transferring ownership.")

        stamp = now()
        current = new_record(
            customer_id=data.customer_id, unit_id=previous["unit_id"], model=previous["model"],
            stock_number=previous["stock_number"], started_at=stamp, status="Active", revision=1,
            previous_ownership_id=ownership_id, transfer_reference=data.evidence_reference,
            transfer_reason=data.reason, transferred_by=current_actor.get(),
        )
        if stamp < previous["started_at"]:
            raise ApplicationError(409, "Transfer the vehicle after the recorded handover time.")
        await revise(db.ownerships, previous, {"status": "Transferred", "ended_at": stamp}, session)
        await db.ownerships.insert_one(current, session=session)
        await db.service_requests.update_many(
            scoped(ownership_id=ownership_id, status="Requested"),
            {"$set": {"status": "Cancelled", "state_at": stamp}, "$inc": {"revision": 1}}, session=session,
        )
        await db.retention.update_many(
            scoped(ownership_id=ownership_id, status={"$in": ["Proposed", "Queued", "Send failed"]}), {"$set": {"status": "Cancelled"}}, session=session,
        )
        await db.tasks.update_many(
            scoped(ownership_id=ownership_id, kind="Satisfaction", status={"$in": ["Open", "Escalated"]}),
            {"$set": {"status": "Cancelled"}, "$inc": {"revision": 1}}, session=session,
        )
        await event(db, "ownership.transferred", current["id"], current_actor.get(), session, previous_ownership_id=ownership_id)
        return current

    return render_record(await once(db, f"ownership-transfer:{ownership_id}", key, data, transfer))


async def get_ownership(db, ownership_id):
    return render_record(await load(db.ownerships, ownership_id))
