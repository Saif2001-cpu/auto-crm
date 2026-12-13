from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from bson import Decimal128
from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo.errors import DuplicateKeyError

from .branch_rules import branch_rules
from .catalogue import branch_variants, require_variant
from .commands import (
    check_revision,
    event,
    load,
    now,
    render_record,
    revise,
    transaction,
)
from .worklist_search import searchable
from .workspace import Text, current_actor, current_scope, new_record, scoped

router = APIRouter(prefix="/api/v1")
StockTag = Annotated[str, Header(alias="If-Match", pattern=r'^"[1-9][0-9]*"$')]
Model = Text


class UnitInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stock_number: Text
    model: Model
    colour: Text
    arrival_date: date
    status: Literal["Available", "In transit", "Unavailable"] = "Available"
    purpose: Literal["Sellable", "Demonstrator"] = "Sellable"

    @field_validator("stock_number")
    @classmethod
    def canonical_identifier(cls, value):
        return value.upper()


@router.get("/catalogue")
async def catalogue(request: Request):
    db = request.app.state.db
    rules, _ = await branch_rules(db)
    local_date = now().astimezone(rules.zone).date().isoformat()
    cursor = await db.price_lists.aggregate([
        {"$match": scoped(effective_from={"$lte": local_date})},
        {"$sort": {"model": 1, "effective_from": -1}},
        {"$group": {"_id": "$model", "rate": {"$first": "$$ROOT"}}},
    ])
    rates = {row["_id"]: row["rate"] async for row in cursor}
    items = []
    for variant in await branch_variants(db):
        rate = rates.get(variant["id"])
        fields = dict(price_fields(variant, rate), currency="INR")
        items.append(variant | fields)
    return items


@router.get("/stock")
async def list_stock(request: Request, model: Model | None = None,
                     status: Literal["Available", "In transit", "Unavailable", "Allocated", "Delivered", "Held"] | None = None,
                     after: Text | None = None):
    await expire_holds(request.app.state.db, current_scope.get())
    filters = {key: value for key, value in {"model": model, "status": status}.items() if value}
    if after:
        filters["id"] = {"$gt": after}
    cursor = request.app.state.db.stock.find(scoped(**filters)).sort("id", 1).limit(100)
    return [render_record(row) async for row in cursor]


@router.get("/stock/{unit_id}")
async def get_unit(unit_id: str, request: Request, response: Response):
    unit = await load(request.app.state.db.stock, unit_id)
    response.headers["ETag"] = f'"{unit["revision"]}"'
    return render_record(unit)


@router.post("/stock", status_code=201)
async def add_unit(data: UnitInput, request: Request):
    variant = await require_variant(request.app.state.db, data.model)
    if data.colour not in variant["colours"]:
        raise HTTPException(422, "Choose a catalogue colour for this variant.")
    record = new_record(**data.model_dump(mode="json"), revision=1, location=current_scope.get()["branch_id"],
                        inventory_source="Manual inventory", synced_at=now())
    try:
        record = searchable("stock", record)
        await request.app.state.db.stock.insert_one(record)
    except DuplicateKeyError as exc:
        raise HTTPException(409, "That VIN or stock identifier is already registered.") from exc
    return render_record(record)


class StockUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["Available", "In transit", "Unavailable"]
    reference: Text


class HoldInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    minutes: Annotated[int, Field(ge=5, le=120)]
    reference: Text


class DispatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    destination: Text
    reference: Text


class TransferEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference: Text


@router.patch("/stock/{unit_id}")
async def update_stock(unit_id: str, data: StockUpdate, request: Request, tag: StockTag):
    db = request.app.state.db

    async def update(session):
        unit = await load(db.stock, unit_id, session)
        check_revision(unit, tag)
        if unit["status"] not in {"Available", "In transit", "Unavailable"} or unit.get("transfer_id"):
            raise HTTPException(409, "Finish the hold, allocation or transfer before updating availability.")
        result = await revise(db.stock, unit, {
            "status": data.status, "status_evidence": data.reference, "synced_at": now(),
        }, session)
        await event(db, "stock.updated", unit_id, current_actor.get(), session, status=data.status)
        return render_record(result)

    return await transaction(db, update)


@router.post("/stock/{unit_id}/hold")
async def place_hold(unit_id: str, data: HoldInput, request: Request, tag: StockTag):
    db = request.app.state.db

    async def hold(session):
        unit = await load(db.stock, unit_id, session)
        check_revision(unit, tag)
        if unit["status"] != "Available" or unit["purpose"] != "Sellable":
            raise HTTPException(409, "Only an available sellable unit can be held.")
        expiry = now() + timedelta(minutes=data.minutes)
        result = await revise(db.stock, unit, {"status": "Held", "hold_until": expiry,
            "hold_reference": data.reference}, session)
        await event(db, "stock.held", unit_id, current_actor.get(), session)
        return render_record(result)

    return await transaction(db, hold)


async def expire_holds(db, scope):
    stamp = now()
    cursor = db.stock.find({**scope, "status": "Held", "hold_until": {"$lte": stamp}}).limit(100)
    async for unit in cursor:
        async def release(session):
            result = await db.stock.update_one(
                {**scope, "id": unit["id"], "revision": unit["revision"], "status": "Held"},
                {"$set": {"status": "Available", "hold_until": None, "updated_at": stamp},
                 "$inc": {"revision": 1}}, session=session,
            )
            if result.modified_count:
                await event(db, "stock.hold_expired", unit["id"], "system", session)

        await transaction(db, release)


@router.get("/stock-transfers")
async def list_transfers(request: Request):
    branch = current_scope.get()["branch_id"]
    cursor = request.app.state.db.stock_transfers.find({
        "organization_id": current_scope.get()["organization_id"],
        "$or": [{"branch_id": branch}, {"destination": branch}],
    }).sort("created_at", -1).limit(100)
    return [render_record(row) async for row in cursor]


@router.post("/stock/{unit_id}/transfers", status_code=201)
async def dispatch(unit_id: str, data: DispatchInput, request: Request, tag: StockTag):
    db = request.app.state.db

    async def start(session):
        unit = await load(db.stock, unit_id, session)
        check_revision(unit, tag)
        branch = current_scope.get()["branch_id"]
        if data.destination == branch:
            raise HTTPException(422, "Choose a different destination branch.")
        if unit["status"] != "Available":
            raise HTTPException(409, "Only available units can enter a transfer.")
        destination = await db.memberships.find_one({
            "organization_id": current_scope.get()["organization_id"], "branch_id": data.destination, "active": True,
        }, session=session)
        if not destination:
            raise HTTPException(404, "Destination branch unavailable.")
        transfer = new_record(unit_id=unit_id, stock_number=unit["stock_number"], source_branch=branch,
            destination=data.destination, reference=data.reference, status="Requested", revision=1)
        await db.stock_transfers.insert_one(transfer, session=session)
        await revise(db.stock, unit, {"status": "In transit", "transfer_id": transfer["id"]}, session)
        await event(db, "stock.transfer_requested", unit_id, current_actor.get(), session)
        return render_record(transfer)

    return await transaction(db, start)


@router.post("/stock-transfers/{transfer_id}/{action}")
async def receive(transfer_id: str, action: Literal["acknowledge", "receive"], data: TransferEvidence,
                  request: Request, tag: StockTag):
    db = request.app.state.db
    scope = current_scope.get()

    async def progress(session):
        lookup = {"organization_id": scope["organization_id"], "destination": scope["branch_id"], "id": transfer_id}
        transfer = await db.stock_transfers.find_one(lookup, session=session)
        if not transfer:
            raise HTTPException(404, "Transfer unavailable.")
        check_revision(transfer, tag)
        expected, next_status = ("Requested", "Acknowledged") if action == "acknowledge" else ("Acknowledged", "Received")
        if transfer["status"] != expected:
            raise HTTPException(409, "Complete the pending transfer step first.")
        if action == "receive":
            moved = await db.stock.update_one(
                {"organization_id": scope["organization_id"], "branch_id": transfer["source_branch"],
                 "id": transfer["unit_id"], "transfer_id": transfer_id, "status": "In transit"},
                {"$set": {"branch_id": scope["branch_id"], "location": scope["branch_id"], "transfer_id": None,
                          "status": "Available", "synced_at": now()}, "$inc": {"revision": 1}}, session=session,
            )
            if not moved.modified_count:
                raise HTTPException(409, "The source unit is unavailable.")
        result = await db.stock_transfers.find_one_and_update(
            lookup, {"$set": {"status": next_status, f"{action}_evidence": data.reference, f"{action}_at": now()},
                     "$inc": {"revision": 1}}, session=session, return_document=True,
        )
        await event(db, "stock.transfer_" + next_status.lower(), transfer_id, current_actor.get(), session)
        return render_record(result)

    return await transaction(db, progress)


class PriceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Model
    effective_from: date
    price: Annotated[Decimal, Field(gt=0, max_digits=13, decimal_places=2, allow_inf_nan=False)]
    reference: Text


def price_fields(variant, rate):
    if rate:
        return {"price": format(rate["price"].to_decimal(), ".2f"),
                "price_revision": rate["id"], "effective_from": rate["effective_from"]}
    if not variant["revision"]:
        return {"price": variant["price"], "price_revision": "pilot-2026", "effective_from": "2026-01-01"}
    return {"price": None, "price_revision": None, "effective_from": None}


async def priced_variant(db, model, local_day, session=None):
    variant = await require_variant(db, model, session)
    rate = await db.price_lists.find_one(
        scoped(model=model, effective_from={"$lte": local_day.isoformat()}),
        sort=[("effective_from", -1), ("created_at", -1)], session=session,
    )
    pricing = price_fields(variant, rate)
    if pricing["price"] is None:
        raise HTTPException(409, "Publish an effective price for this variant before quoting.")
    spec = {key: variant[key] for key in ("brand", "model", "variant", "model_year", "powertrain", "transmission", "colours")}
    return spec | {"price": pricing["price"]}, pricing["price_revision"], pricing["effective_from"]



@router.post("/catalogue/prices", status_code=201)
async def publish_price(data: PriceInput, request: Request):
    db = request.app.state.db

    async def publish(session):
        await require_variant(db, data.model, session)
        record = new_record(model=data.model, effective_from=data.effective_from.isoformat(),
                            price=Decimal128(data.price), currency="INR", reference=data.reference)
        await db.price_lists.insert_one(record, session=session)
        await event(db, "catalogue.price_published", record["id"], current_actor.get(), session, changes={"effective_from": data.effective_from.isoformat(), "fields": ["price"]})
        return render_record(record)

    try:
        return await transaction(db, publish)
    except DuplicateKeyError as exc:
        raise HTTPException(409, "A price revision already exists for that variant and effective date.") from exc
