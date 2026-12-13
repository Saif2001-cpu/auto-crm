from ..commands import (
    check_revision,
    event,
    now,
    render_record,
    revise,
    touch_customer,
    transaction,
)
from ..errors import ApplicationError
from ..policy import visible_query
from ..workspace import current_actor, new_record, scoped


async def home_customer(db, customer_id, session=None):
    customer = await db.customers.find_one(await visible_query(db.customers, session, id=customer_id), session=session)
    if not customer:
        raise ApplicationError(404, "Customer unavailable.")
    return customer


async def list_customer_activity(db, customer_id):
    await home_customer(db, customer_id)
    cursor = db.activities.find(scoped(customer_id=customer_id, kind={"$in": ["Customer note", "Customer follow-up"]}))
    return [render_record(row) async for row in cursor.sort([("created_at", -1), ("id", -1)]).limit(100)]


async def record_customer_activity(db, customer_id, data):
    if data.due_at and data.due_at <= now():
        raise ApplicationError(422, "Choose a future follow-up time.")

    async def record(session):
        customer = await home_customer(db, customer_id, session)
        await touch_customer(db, customer, session)
        document = new_record(
            **data.model_dump(exclude_none=True), customer_id=customer_id, actor=current_actor.get(), revision=1,
        )
        if data.due_at:
            document["status"] = "Open"
        await db.activities.insert_one(document, session=session)
        await event(db, "customer.activity_recorded", document["id"], current_actor.get(), session, kind=data.kind)
        return render_record(document)

    return await transaction(db, record)


async def complete_customer_follow_up(db, customer_id, activity_id, data, tag):
    async def complete(session):
        customer = await home_customer(db, customer_id, session)
        item = await db.activities.find_one(
            scoped(customer_id=customer_id, id=activity_id, kind="Customer follow-up"), session=session,
        )
        if not item:
            raise ApplicationError(404, "Customer follow-up unavailable.")
        check_revision(item, tag)
        if item["status"] != "Open":
            raise ApplicationError(409, "This follow-up is already completed.")
        await touch_customer(db, customer, session)
        result = await revise(db.activities, item, {
            "status": "Completed", "completed_at": now(), "completed_by": current_actor.get(), "resolution": data.resolution,
        }, session)
        await event(db, "customer.follow_up_completed", activity_id, current_actor.get(), session)
        return render_record(result)

    return await transaction(db, complete)
