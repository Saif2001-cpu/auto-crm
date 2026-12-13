from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request

from .branch_rules import verify_advisors
from .commands import (
    check_revision,
    event,
    load,
    now,
    render_record,
    revise,
    touch_customer,
    transaction,
)
from .controllers.dependencies import Tag
from .models.commercial import Input
from .policy import verify_assignment, visible_query
from .workspace import Advisor, Note, Text, current_actor, new_record, scoped

router = APIRouter(prefix="/api/v1")


class Assignment(Input):
    owner: Advisor | None
    reason: Note


class ContactAttempt(Input):
    channel: Literal["Phone", "Email", "Showroom", "Messaging"]
    note: Note
    next_action: Note | None = None
    next_contact_at: datetime | None = None


class Consent(Input):
    channel: Literal["Phone", "Email", "Messaging"]
    purpose: Literal["Sales", "Test-drive reminder", "Finance sharing", "Service", "Promotion", "Renewal"]
    decision: Literal["Granted", "Withdrawn"]
    source: Note


@router.post("/enquiries/{enquiry_id}/assign")
async def assign_enquiry(enquiry_id: str, data: Assignment, request: Request, tag: Tag):
    db = request.app.state.db
    verify_assignment(data.owner)

    async def assign(session):
        if data.owner:
            await verify_advisors(db, [data.owner], session)
        enquiry = await load(db.enquiries, enquiry_id, session)
        check_revision(enquiry, tag)
        if enquiry["status"] in {"Lost", "Converted", "Transferred"}:
            raise HTTPException(409, "Assign an open enquiry.")
        result = await revise(db.enquiries, enquiry, {"owner": data.owner}, session)
        await db.activities.insert_one(new_record(
            enquiry_id=enquiry_id, kind="Assignment", from_owner=enquiry.get("owner"),
            owner=data.owner, note=data.reason, actor=current_actor.get(),
        ), session=session)
        await event(db, "enquiry.assigned", enquiry_id, current_actor.get(), session)
        return render_record(result)

    return await transaction(db, assign)


@router.post("/enquiries/{enquiry_id}/activities", status_code=201)
async def record_contact(enquiry_id: str, data: ContactAttempt, request: Request, tag: Tag):
    db = request.app.state.db
    if data.next_contact_at and (not data.next_contact_at.tzinfo or data.next_contact_at <= now()):
        raise HTTPException(422, "Provide a future next-contact time with a timezone.")

    async def log(session):
        enquiry = await load(db.enquiries, enquiry_id, session)
        check_revision(enquiry, tag)
        if enquiry.get("customer_id"):
            customer = await load(db.customers, enquiry["customer_id"], session)
            await touch_customer(db, customer, session)
        attempted = now()
        entry = new_record(
            **data.model_dump(), enquiry_id=enquiry_id, customer_id=enquiry.get("customer_id"),
            kind="Contact attempt", actor=current_actor.get(),
        )
        await db.activities.insert_one(entry, session=session)
        await revise(db.enquiries, enquiry, {
            "first_contact_at": enquiry.get("first_contact_at", attempted),
            "last_contact_at": attempted, "next_contact_at": data.next_contact_at, "next_action": data.next_action,
            "status": "Contacted" if enquiry["status"] == "New" else enquiry["status"],
        }, session)
        return render_record(entry)

    return await transaction(db, log)


@router.get("/enquiries/{enquiry_id}/activities")
async def list_activities(enquiry_id: str, request: Request):
    db = request.app.state.db
    await load(db.enquiries, enquiry_id)
    cursor = db.activities.find(await visible_query(db.activities, enquiry_id=enquiry_id)).sort("created_at", -1).limit(100)
    return [render_record(row) async for row in cursor]


@router.post("/customers/{customer_id}/consents", status_code=201)
async def record_consent(customer_id: str, data: Consent, request: Request):
    db = request.app.state.db

    async def record(session):
        customer = await load(db.customers, customer_id, session)
        if customer["branch_id"] != scoped()["branch_id"]:
            raise HTTPException(403, "Record consent at the customer’s home branch.")
        decision = new_record(**data.model_dump(), customer_id=customer_id, actor=current_actor.get())
        await db.consents.insert_one(decision, session=session)
        await db.customers.update_one(scoped(id=customer_id), {"$inc": {"consent_revision": 1}}, session=session)
        if data.decision == "Withdrawn":
            await db.retention.update_many(scoped(
                customer_id=customer_id, purpose=data.purpose, channel=data.channel, status={"$in": ["Proposed", "Queued", "Send failed"]},
            ), {"$set": {"status": "Permission withdrawn", "updated_at": now()}}, session=session)
        await event(db, "consent.recorded", decision["id"], current_actor.get(), session,
                    customer_id=customer_id, purpose=data.purpose, decision=data.decision)
        return render_record(decision)

    return await transaction(db, record)


@router.get("/customers/{customer_id}/consents")
async def consents(customer_id: str, request: Request):
    db = request.app.state.db
    await load(db.customers, customer_id)
    cursor = db.consents.find(await visible_query(db.consents, customer_id=customer_id)).sort([("created_at", -1), ("id", -1)]).limit(100)
    return [render_record(row) async for row in cursor]


@router.get("/queue/enquiries")
async def enquiry_queue(request: Request, after: Text | None = None):
    db = request.app.state.db
    filters = {"owner": {"$type": "null"}, "status": {"$in": ["New", "Contacted", "Qualified"]}}
    if after:
        filters["id"] = {"$gt": after}
    cursor = db.enquiries.find(scoped(**filters), {
        "_id": 0, "id": 1, "model": 1, "source": 1, "status": 1, "created_at": 1, "revision": 1,
    }).sort("id", 1).limit(100)
    return [row async for row in cursor]


class Claim(Input):
    owner: Advisor


@router.post("/enquiries/{enquiry_id}/claim")
async def claim_enquiry(enquiry_id: str, data: Claim, request: Request, tag: Tag):
    db = request.app.state.db
    verify_assignment(data.owner)

    async def claim(session):
        await verify_advisors(db, [data.owner], session)
        record = await db.enquiries.find_one(scoped(id=enquiry_id, owner={"$type": "null"},
            status={"$in": ["New", "Contacted", "Qualified"]}), session=session)
        if not record:
            raise HTTPException(409, "This enquiry has already left the team queue.")
        check_revision(record, tag)
        result = await db.enquiries.find_one_and_update(
            scoped(id=enquiry_id, owner={"$type": "null"}, revision=record["revision"]),
            {"$set": {"owner": data.owner, "updated_at": now()}, "$inc": {"revision": 1}},
            return_document=True, session=session,
        )
        if not result:
            raise HTTPException(409, "This enquiry has already left the team queue.")
        await event(db, "enquiry.claimed", enquiry_id, current_actor.get(), session)
        return {"id": result["id"], "owner": result["owner"], "revision": result["revision"]}

    return await transaction(db, claim)
