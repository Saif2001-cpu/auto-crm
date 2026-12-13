import base64
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from .branch_rules import branch_rules
from .commands import render_record
from .policy import advisor_scope, booking_fields
from .views.appointments import drive_view
from .views.sales import customer_view, enquiry_view
from .worklist_search import FIELDS, search_term
from .workspace import current_actor, scoped

router = APIRouter(prefix="/api/v1/worklists")
Resource = Literal["enquiries", "customers", "test-drives", "stock", "deals", "bookings"]
WORKLIST_PERMISSIONS = {resource: "stock.read" if resource == "stock" else "sales.read"
                        for resource in ("enquiries", "customers", "test-drives", "stock", "deals", "bookings")}


@dataclass(frozen=True)
class Worklist:
    collection: str
    timestamp: str
    statuses: frozenset[str]


WORKLISTS = {
    "enquiries": Worklist("enquiries", "created_at", frozenset({
        "New", "Contacted", "Qualified", "Lost", "Converted", "Transferred",
    })),
    "customers": Worklist("customers", "created_at", frozenset()),
    "test-drives": Worklist("drives", "start", frozenset({
        "Scheduled", "Checked in", "Completed", "Cancelled", "No-show",
    })),
    "stock": Worklist("stock", "created_at", frozenset({
        "Available", "In transit", "Unavailable", "Held", "Allocated", "Delivered",
    })),
    "deals": Worklist("deals", "created_at", frozenset({"Open"})),
    "bookings": Worklist("bookings", "created_at", frozenset({
        "Confirmed", "Cancellation requested", "Cancelled", "Partially delivered", "Delivered",
    })),
}


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None = None
    status: Annotated[str, StringConstraints(min_length=1, max_length=40)] | None = None
    model: Annotated[str, StringConstraints(min_length=1, max_length=120)] | None = None
    purpose: Literal["Sellable", "Demonstrator"] | None = None
    limit: Annotated[int, Field(ge=1, le=100)] = 25
    cursor: Annotated[str, StringConstraints(min_length=1, max_length=1024, pattern=r"^[A-Za-z0-9_-]+$")] | None = None


def context_key(resource, filters):
    identity = scoped(resource=resource, actor=current_actor.get(), advisor=advisor_scope(),
                      **filters.model_dump(exclude={"cursor", "limit"}))
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def next_cursor(row, timestamp, context):
    payload = json.dumps([context, row[timestamp].isoformat(), row["id"]], separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def cursor_filter(cursor, timestamp, context):
    try:
        encoded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(encoded))
        if not isinstance(payload, list) or len(payload) != 3 or payload[0] != context:
            raise ValueError
        stamp, record_id = datetime.fromisoformat(payload[1]), payload[2]
        if not stamp.tzinfo or not isinstance(record_id, str) or not 0 < len(record_id) <= 120:
            raise ValueError
    except (ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(422, "That page cursor does not match this worklist. Return to the first page.") from exc
    return {"$or": [{timestamp: {"$lt": stamp}}, {timestamp: stamp, "id": {"$lt": record_id}}]}


def advisor_visibility(name, advisor):
    """Join only the candidate rows being paged, without materializing whole owner lists."""
    if not advisor or name not in {"customers", "drives", "bookings"}:
        return []
    source, local_field, foreign_field = {
        "customers": ("enquiries", "id", "customer_id"),
        "drives": ("enquiries", "enquiry_id", "id"),
        "bookings": ("deals", "deal_id", "id"),
    }[name]
    linked = {"_worklist_access.0": {"$exists": True}}
    condition = {"$or": [linked, {"advisor": advisor}, {"additional_advisors": advisor}]} if name == "drives" else linked
    return [
        {"$lookup": {
            "from": source, "localField": local_field, "foreignField": foreign_field,
            "pipeline": [{"$match": scoped(owner=advisor)}, {"$limit": 1}, {"$project": {"_id": 1}}],
            "as": "_worklist_access",
        }},
        {"$match": condition},
        {"$unset": "_worklist_access"},
    ]


@router.get("/{resource}")
async def list_worklist(
    resource: Resource, filters: Annotated[Filters, Query()], request: Request,
    search: Annotated[str | None, Header(alias="X-Fieldwork-Search", max_length=1200)] = None,
):
    if search:
        if filters.q is not None:
            raise HTTPException(422, "Supply one worklist search term.")
        try:
            filters = Filters.model_validate(filters.model_dump() | {"q": unquote(search, errors="strict")})
        except (UnicodeError, ValidationError) as exc:
            raise HTTPException(422, "The worklist search term is invalid.") from exc
    db = request.app.state.db
    definition = WORKLISTS[resource]
    name, timestamp = definition.collection, definition.timestamp
    if filters.status and filters.status not in definition.statuses:
        raise HTTPException(422, "This status is unavailable for the selected worklist.")
    if (filters.model and name == "customers") or (filters.purpose and name != "stock"):
        raise HTTPException(422, "This filter is unavailable for the selected worklist.")

    if name == "stock":
        from .inventory import expire_holds

        await expire_holds(db, scoped())
    criteria = scoped(**{key: value for key, value in {
        "status": filters.status, "model": filters.model, "purpose": filters.purpose,
    }.items() if value})
    if name == "customers":
        criteria["privacy_status"] = {"$nin": ["Archived", "Erased"]}
    advisor = advisor_scope()
    if advisor and name in {"enquiries", "deals"}:
        criteria["owner"] = advisor
    context = context_key(resource, filters)
    conditions = [criteria]
    if filters.q:
        prefix = "^" + re.escape(search_term(filters.q))
        # Older documents remain searchable until the scoped backfill completes.
        legacy_prefix = "^" + re.escape(filters.q)
        conditions.append({"$or": [
            {"search_keys": {"$regex": prefix}},
            {"search_version": None, "$or": [
                {key: {"$regex": legacy_prefix, "$options": "i"}} for key in ("id", *FIELDS[name])
            ]},
        ]})
    if filters.cursor:
        conditions.append(cursor_filter(filters.cursor, timestamp, context))

    pipeline = [
        {"$match": {"$and": conditions}},
        {"$sort": {timestamp: -1, "id": -1}},
        *advisor_visibility(name, advisor),
        {"$limit": filters.limit + 1},
    ]
    cursor = await db[name].aggregate(pipeline, maxTimeMS=5000)
    rows = await cursor.to_list(filters.limit + 1)
    batch = rows[:filters.limit]
    if name == "enquiries":
        rules, _ = await branch_rules(db)
        items = [enquiry_view(row, rules) for row in batch]
    else:
        views = {"customers": customer_view, "drives": drive_view,
                 "bookings": lambda row: booking_fields(render_record(row))}
        to_item = views.get(name, render_record)
        items = [to_item(row) for row in batch]
    return {"items": items, "next_cursor": next_cursor(batch[-1], timestamp, context) if len(rows) > filters.limit else None}
