from typing import Literal

from fastapi import HTTPException

from ..commands import (
    check_revision,
    event,
    load,
    now,
    once,
    render_record,
    revise,
    today,
    touch_customer,
    transaction,
)
from ..models.aftersales import (
    RetentionInput,
    Satisfaction,
    ServiceRequest,
    ServiceUpdate,
)
from ..policy import visible_query
from ..settings import deployment_mode
from ..worklist_search import searchable
from ..workspace import Text, current_actor, new_record, scoped
from .workflow_history import record_state, state_history


async def ownerships(db, customer_id: Text | None = None):
    filters = {"customer_id": customer_id} if customer_id else {}
    cursor = db.ownerships.find(await visible_query(db.ownerships, **filters)).sort("started_at", -1).limit(100)
    return [render_record(row) async for row in cursor]


async def tasks(db, status: Literal['Open', 'Completed', 'Escalated', 'Cancelled'] | None = None):
    filters = {"status": status} if status else {}
    cursor = db.tasks.find(await visible_query(db.tasks, **filters)).sort([("created_at", -1), ("id", -1)]).limit(100)
    return [render_record(row) async for row in cursor]


async def satisfy(db, task_id: str, data: Satisfaction, tag: str):

    async def save(session):
        task = await load(db.tasks, task_id, session)
        check_revision(task, tag)
        if task.get("kind") != "Satisfaction" or task["status"] not in {"Open", "Escalated"}:
            raise HTTPException(409, "Select an open satisfaction task.")
        if data.follow_up_due and data.follow_up_due < today():
            raise HTTPException(422, "Choose a follow-up date on or after today.")
        pending = data.category != "Satisfied" and not data.resolution
        owner = {"General concern": "Service advisor", "Quality concern": "Service manager",
                 "Safety concern": "Service manager"}.get(data.category, task["owner"])
        updated = await revise(db.tasks, task, {
            **data.model_dump(mode="json"), "status": "Escalated" if pending else "Completed", "owner": owner,
        }, session)
        await event(db, "satisfaction.recorded", task_id, current_actor.get(), session, status=updated["status"])
        return render_record(updated)

    return await transaction(db, save)


async def service_requests(db):
    cursor = db.service_requests.find(await visible_query(db.service_requests)).sort("created_at", -1).limit(100)
    return [render_record(row) async for row in cursor]


async def request_service(db, data: ServiceRequest):
    if data.preferred_at <= now():
        raise HTTPException(422, "Choose a future service appointment preference.")

    async def create(session):
        owned = await load(db.ownerships, data.ownership_id, session)
        if owned["status"] != "Active":
            raise HTTPException(409, "Only current ownership can be used to request service.")
        customer = await load(db.customers, owned["customer_id"], session)
        await touch_customer(db, customer, session)
        record = new_record(
            **data.model_dump(), customer_id=owned["customer_id"], model=owned["model"],
            stock_number=owned["stock_number"], status="Requested", state_at=now(), revision=1,
        )
        await db.service_requests.insert_one(record, session=session)
        await record_state(db, "Service", record["id"], owned["customer_id"], "Requested", session)
        # Conflicts with an ownership reversal in progress.
        await db.ownerships.update_one(scoped(id=owned["id"]), {"$inc": {"service_request_count": 1}}, session=session)
        await event(db, "service.requested", record["id"], current_actor.get(), session, ownership_id=owned["id"])
        return render_record(record)

    return await transaction(db, create)


async def update_service(db, service_id: str, data: ServiceUpdate, tag: str):
    if data.status == "Confirmed" and deployment_mode() == "production":
        raise HTTPException(409, "Wait for the connected workshop to confirm capacity.")
    return await change_service(db, service_id, data, tag=tag)


async def change_service(db, service_id, data, tag=None, source_time=None):
    allowed = {"Requested": {"Confirmed", "Cancelled"},
               "Confirmed": {"Attended", "No-show", "Cancelled"}, "Attended": {"Completed"}}

    async def update(session):
        record = await load(db.service_requests, service_id, session)
        if tag:
            check_revision(record, tag)
        if source_time and record.get("provider_updated_at") and record["provider_updated_at"] >= source_time:
            return render_record(record)
        if data.status not in allowed.get(record["status"], set()):
            raise HTTPException(409, "This service appointment cannot move to that status.")
        owned = await load(db.ownerships, record["ownership_id"], session)
        if owned["status"] != "Active":
            raise HTTPException(409, "Vehicle ownership changed. Review the associated service request.")
        values = data.model_dump(mode="json", exclude_none=True)
        if source_time:
            values["provider_updated_at"] = source_time
        updated = await revise(db.service_requests, record, {**values, "state_at": source_time or now()}, session)
        await record_state(db, "Service", service_id, owned["customer_id"], data.status, session,
                           evidence=data.source_reference, occurred_at=source_time)
        if data.status == "Completed":
            changes = {"last_service_at": source_time or now(), "last_service_source": data.source_reference}
            if data.next_due:
                changes.update(next_service_on=data.next_due.isoformat(), schedule_source=data.schedule_reference)
            if data.odometer_km is not None:
                changes["last_service_odometer_km"] = data.odometer_km
            await db.ownerships.update_one(scoped(id=owned["id"]), {"$set": changes}, session=session)
        await event(db, f"service.{data.status.lower()}", service_id, current_actor.get(), session, ownership_id=owned["id"])
        return render_record(updated)

    return await transaction(db, update)


async def service_history(db, service_id):
    await load(db.service_requests, service_id)
    return await state_history(db, "Service", service_id)


async def plan_retention(db, owned_id: str, data: RetentionInput, key: str):

    async def propose(session):
        owned = await load(db.ownerships, owned_id, session)
        if owned["status"] != "Active":
            raise HTTPException(409, "Use the current ownership to create a follow-up.")
        customer = await load(db.customers, owned["customer_id"], session)
        purpose = "Renewal" if data.kind == "Insurance renewal" else "Promotion"
        permission = await db.consents.find_one(scoped(
            customer_id=customer["id"], channel=data.channel, purpose=purpose,
        ), sort=[("created_at", -1), ("id", -1)], session=session)
        if not permission or permission["decision"] != "Granted":
            raise HTTPException(409, "Record current permission for this purpose and channel first.")
        if data.kind == "Insurance renewal":
            if "delivery_id" not in owned:
                raise HTTPException(409, "Record a policy for the current owner before proposing a renewal.")
            delivery = await load(db.deliveries, owned["delivery_id"], session)
            case = await db.insurance_cases.find_one(scoped(booking_id=delivery["booking_id"], status="Issued"), session=session)
            if not case:
                raise HTTPException(409, "Record the issued policy and expiry first.")
            milestone = case["expires_on"]
        elif data.milestone_source == "Warranty":
            milestone = owned.get("warranty_expires_on")
            if not milestone:
                raise HTTPException(409, "Record the authorized warranty expiry before proposing an upgrade.")
        else:
            milestone = owned["started_at"].date().isoformat()
        existing = await db.retention.find_one(scoped(
            ownership_id=owned_id, kind=data.kind, milestone=milestone,
        ), session=session)
        if existing:
            return existing

        enquiry = new_record(
            name=customer["name"], phone=customer.get("phone"), email=customer.get("email"),
            customer_id=customer["id"], ownership_id=owned_id, model=owned["model"],
            source="Referral", status="New", owner=None, note=data.reason, revision=1,
        )
        task = new_record(
            ownership_id=owned_id, customer_id=customer["id"], enquiry_id=enquiry["id"],
            kind=data.kind, milestone=milestone, milestone_source="Policy expiry" if data.kind == "Insurance renewal" else data.milestone_source,
            channel=data.channel, purpose=purpose,
            consent_id=permission["id"], status="Proposed",
        )
        enquiry = searchable("enquiries", enquiry)
        await db.enquiries.insert_one(enquiry, session=session)
        await db.retention.insert_one(task, session=session)
        await db.customers.update_one(scoped(id=customer["id"]), {"$inc": {"consent_revision": 1}}, session=session)
        await db.ownerships.update_one(scoped(id=owned_id), {"$inc": {"retention_count": 1}}, session=session)
        await event(db, "retention.proposed", task["id"], current_actor.get(), session, ownership_id=owned_id)
        return task

    return render_record(await once(db, f"retention:{owned_id}", key, data, propose))
