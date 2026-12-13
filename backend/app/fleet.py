from typing import Annotated

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, model_validator
from pymongo.errors import DuplicateKeyError

from .catalogue import require_variant
from .commands import check_revision, event, load, render_record, revise, transaction
from .controllers.dependencies import Tag
from .inventory import Model
from .models.commercial import Input
from .policy import visible_query
from .workspace import Text, current_actor, new_record, scoped

router = APIRouter(prefix="/api/v1")


class Account(Input):
    name: Text
    company_reference: Text
    primary_contact_id: Text


class ContactLink(Input):
    customer_id: Text
    role: Text


class FleetLine(Input):
    model: Model
    quantity: Annotated[int, Field(ge=1, le=1000)]


class FleetDemand(Input):
    lines: Annotated[list[FleetLine], Field(min_length=1, max_length=20)]

    @model_validator(mode="after")
    def distinct_models(self):
        if len({line.model for line in self.lines}) != len(self.lines):
            raise ValueError("Use one quantity line per variant")
        return self


@router.get("/fleet-accounts")
async def fleet_accounts(request: Request):
    cursor = request.app.state.db.fleet_accounts.find(await visible_query(request.app.state.db.fleet_accounts)).sort("name", 1).limit(100)
    return [render_record(row) async for row in cursor]


@router.post("/fleet-accounts", status_code=201)
async def create_account(data: Account, request: Request):
    db = request.app.state.db

    async def create(session):
        await load(db.customers, data.primary_contact_id, session)
        reference = data.company_reference.casefold()
        if await db.fleet_accounts.find_one(scoped(reference_key=reference), session=session):
            raise HTTPException(409, "This company reference already belongs to an account.")
        account = new_record(**data.model_dump(), reference_key=reference, revision=1)
        entry = new_record(account_id=account["id"], customer_id=data.primary_contact_id, role="Primary")
        await db.fleet_accounts.insert_one(account, session=session)
        await db.fleet_contacts.insert_one(entry, session=session)
        await event(db, "fleet.account_created", account["id"], current_actor.get(), session)
        record = render_record(account)
        del record["reference_key"]
        return record

    try:
        return await transaction(db, create)
    except DuplicateKeyError as exc:
        raise HTTPException(409, "This company reference already belongs to an account.") from exc


@router.get("/fleet-accounts/{account_id}/contacts")
async def contacts(account_id: str, request: Request):
    db = request.app.state.db
    await load(db.fleet_accounts, account_id)
    cursor = db.fleet_contacts.find(await visible_query(db.fleet_contacts, account_id=account_id)).limit(100)
    result = []
    async for link in cursor:
        customer = await load(db.customers, link["customer_id"])
        result.append({**render_record(link), "name": customer["name"]})
    return result


@router.post("/fleet-accounts/{account_id}/contacts", status_code=201)
async def add_contact(account_id: str, data: ContactLink, request: Request, tag: Tag):
    db = request.app.state.db

    async def add(session):
        account = await load(db.fleet_accounts, account_id, session)
        check_revision(account, tag)
        await load(db.customers, data.customer_id, session)
        if await db.fleet_contacts.find_one(scoped(account_id=account_id, customer_id=data.customer_id), session=session):
            raise HTTPException(409, "This person is already a contact for the account.")
        contact = new_record(**data.model_dump(), account_id=account_id)
        await db.fleet_contacts.insert_one(contact, session=session)
        await revise(db.fleet_accounts, account, {}, session)
        return render_record(contact)

    return await transaction(db, add)


@router.put("/deals/{deal_id}/fleet-demand")
async def record_demand(deal_id: str, data: FleetDemand, request: Request, tag: Tag):
    db = request.app.state.db

    async def save(session):
        deal = await load(db.deals, deal_id, session)
        check_revision(deal, tag)
        if not deal.get("fleet_account_id") or deal.get("booking_id"):
            raise HTTPException(409, "Update quantities on an unbooked fleet deal.")
        for line in data.lines:
            await require_variant(db, line.model, session, active=True)
        values = [line.model_dump() | {"allocated_quantity": 0, "delivered_quantity": 0} for line in data.lines]
        updated = await revise(db.deals, deal, {"fleet_demand": values}, session)
        return render_record(updated)

    return await transaction(db, save)
