from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo.errors import DuplicateKeyError

from .commands import check_revision, event, render_record, revise, transaction
from .settings import deployment_mode
from .workspace import Text, current_actor, new_record, scoped

router = APIRouter(prefix="/api/v1/catalogue")
RevisionTag = Annotated[str, Header(alias="If-Match", pattern=r'^"[1-9][0-9]*"$')]

PILOT_VARIANTS = {
    "Vela VX AT": {"brand": "Horizon", "model": "Vela", "variant": "VX AT", "powertrain": "Petrol",
                   "transmission": "Automatic", "price": "1400000.00", "colours": ["Graphite", "Pearl White", "Blue"]},
    "Terra EV Long Range": {"brand": "Horizon", "model": "Terra", "variant": "EV Long Range",
                           "powertrain": "Electric", "transmission": "Automatic", "price": "1650000.00",
                           "colours": ["Silver", "Pearl White", "Blue"]},
}


class Variant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    brand: Text
    model: Text
    variant: Text
    model_year: Annotated[int, Field(ge=1900, le=2200)]
    powertrain: Text
    transmission: Text
    colours: Annotated[list[Text], Field(min_length=1, max_length=50)]
    active: bool = True

    @field_validator("colours")
    @classmethod
    def distinct_colours(cls, values):
        if len(values) != len({value.casefold() for value in values}):
            raise ValueError("List each colour once.")
        return values


class NewVariant(Variant):
    id: Text


def demo_variants():
    if deployment_mode() == "production":
        return {}
    return {name: {"id": name, **spec, "model_year": 2026, "active": True, "revision": 0}
            for name, spec in PILOT_VARIANTS.items()}


async def branch_variants(db):
    variants = demo_variants()
    async for variant in db.catalogue_variants.find(scoped()).sort("id", 1):
        variants[variant["id"]] = render_record(variant)
    return list(variants.values())


async def find_variant(db, name, session=None):
    return await db.catalogue_variants.find_one(scoped(id=name), session=session) or demo_variants().get(name)


async def require_variant(db, name, session=None, *, active=False):
    variant = await find_variant(db, name, session)
    if not variant or (active and not variant["active"]):
        raise HTTPException(422, "Choose a vehicle variant available in this branch catalogue.")
    return variant


@router.post("/variants", status_code=201)
async def add_variant(data: NewVariant, request: Request):
    db = request.app.state.db

    async def create(session):
        record = new_record(**data.model_dump(exclude={"id"}), revision=1) | {"id": data.id}
        await db.catalogue_variants.insert_one(record, session=session)
        await event(db, "catalogue.variant_created", record["id"], current_actor.get(), session)
        return render_record(record)

    try:
        return await transaction(db, create)
    except DuplicateKeyError as exc:
        raise HTTPException(409, "That variant identifier is already in this branch catalogue.") from exc


@router.put("/variants")
async def edit_variant(data: NewVariant, request: Request, tag: RevisionTag):
    db = request.app.state.db

    async def update(session):
        record = await db.catalogue_variants.find_one(scoped(id=data.id), session=session)
        if not record:
            raise HTTPException(404, "Catalogue variant unavailable.")
        check_revision(record, tag)
        updated = await revise(db.catalogue_variants, record, data.model_dump(exclude={"id"}), session)
        await event(db, "catalogue.variant_updated", data.id, current_actor.get(), session)
        return render_record(updated)

    return await transaction(db, update)
