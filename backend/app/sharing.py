from fastapi import APIRouter, HTTPException, Request
from pymongo.errors import DuplicateKeyError

from .branch_rules import verify_advisors
from .commands import check_revision, event, load, render_record, revise, transaction
from .controllers.dependencies import Tag
from .models.commercial import Input
from .worklist_search import searchable
from .workspace import Advisor, Note, Text, current_actor, new_record, scoped

router = APIRouter(prefix="/api/v1")


class ShareInput(Input):
    destination: Text
    destination_advisor: Advisor | None = None
    reason: Note


@router.get("/customers/{customer_id}/shares")
async def customer_shares(customer_id: str, request: Request):
    db = request.app.state.db
    customer = await load(db.customers, customer_id)
    if customer["branch_id"] != scoped()["branch_id"]:
        raise HTTPException(404, "Customer unavailable.")
    cursor = db.customer_shares.find(scoped(customer_id=customer_id)).sort("created_at", -1).limit(100)
    return [render_record(record) async for record in cursor]


@router.post("/customers/{customer_id}/shares", status_code=201)
async def share_customer(customer_id: str, data: ShareInput, request: Request):
    db = request.app.state.db
    scope = scoped()
    if data.destination == scope["branch_id"]:
        raise HTTPException(422, "Choose a different branch in this organization.")

    async def share(session):
        customer = await load(db.customers, customer_id, session)
        if customer["branch_id"] != scope["branch_id"]:
            raise HTTPException(404, "Customer unavailable.")
        criteria = {"organization_id": scope["organization_id"], "branch_id": data.destination, "active": True}
        if data.destination_advisor:
            await verify_advisors(db, [data.destination_advisor], session, branch=data.destination)
            criteria["advisor"] = data.destination_advisor
        if not await db.memberships.find_one(criteria, session=session):
            raise HTTPException(404, "Destination membership unavailable.")
        record = new_record(
            **data.model_dump(), customer_id=customer_id, approved_by=current_actor.get(), status="Active", revision=1,
        )
        await db.customer_shares.insert_one(record, session=session)
        await event(db, "customer.shared", customer_id, current_actor.get(), session, destination=data.destination)
        return render_record(record)

    try:
        return await transaction(db, share)
    except DuplicateKeyError as exc:
        raise HTTPException(409, "An active share already exists for that branch and advisor.") from exc


@router.post("/customers/{customer_id}/shares/{share_id}/revoke")
async def revoke_share(customer_id: str, share_id: str, request: Request, tag: Tag):
    db = request.app.state.db

    async def revoke(session):
        record = await load(db.customer_shares, share_id, session)
        if record["customer_id"] != customer_id:
            raise HTTPException(404, "Share unavailable.")
        check_revision(record, tag)
        if record["status"] != "Active":
            raise HTTPException(409, "This share has already been revoked.")
        updated = await revise(db.customer_shares, record, {"status": "Revoked"}, session)
        await event(db, "customer.share_revoked", customer_id, current_actor.get(), session,
                    destination=record["destination"])
        return render_record(updated)

    return await transaction(db, revoke)


@router.post("/enquiries/{enquiry_id}/handoff", status_code=201)
async def handoff_enquiry(enquiry_id: str, data: ShareInput, request: Request, tag: Tag):
    db = request.app.state.db
    origin = scoped()
    if not data.destination_advisor:
        raise HTTPException(422, "Name the advisor taking ownership at the destination.")
    if data.destination == origin["branch_id"]:
        raise HTTPException(422, "Choose a different branch in this organization.")

    async def handoff(session):
        enquiry = await load(db.enquiries, enquiry_id, session)
        check_revision(enquiry, tag)
        if enquiry["status"] not in {"New", "Contacted", "Qualified"} or not enquiry.get("customer_id"):
            raise HTTPException(409, "Handoff requires an open enquiry linked to a customer.")
        await verify_advisors(db, [data.destination_advisor], session, branch=data.destination)
        if not await db.memberships.find_one({
            "organization_id": origin["organization_id"], "branch_id": data.destination, "active": True,
            "advisor": data.destination_advisor, "permissions": "sales.write",
        }, session=session):
            raise HTTPException(404, "Destination advisor unavailable.")
        customer = await load(db.customers, enquiry["customer_id"], session)
        if customer["branch_id"] != origin["branch_id"]:
            raise HTTPException(409, "The customer’s home branch must authorize the handoff.")
        share_filter = scoped(customer_id=customer["id"], destination=data.destination,
                              destination_advisor=data.destination_advisor, status="Active")
        if not await db.customer_shares.find_one(share_filter, session=session):
            await db.customer_shares.insert_one(new_record(
                customer_id=customer["id"], destination=data.destination, destination_advisor=data.destination_advisor,
                reason=data.reason, approved_by=current_actor.get(), status="Active", revision=1,
            ), session=session)
        destination = new_record(
            name=enquiry["name"], phone=enquiry.get("phone"), email=enquiry.get("email"), model=enquiry["model"],
            status="New", source=enquiry["source"], owner=data.destination_advisor, customer_id=customer["id"],
            note="", revision=1, handoff_source_id=enquiry_id, originating_branch=origin["branch_id"],
        ) | {"branch_id": data.destination}
        destination = searchable("enquiries", destination)
        await db.enquiries.insert_one(destination, session=session)
        await revise(db.enquiries, enquiry, {
            "status": "Transferred", "handoff_destination_id": destination["id"], "handoff_reason": data.reason,
        }, session)
        await event(db, "enquiry.handed_off", enquiry_id, current_actor.get(), session,
                    destination=data.destination, destination_enquiry_id=destination["id"])
        return render_record(destination)

    return await transaction(db, handoff)
