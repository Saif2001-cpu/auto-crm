import hashlib
from datetime import UTC, date, datetime
from decimal import Decimal

from bson import BSON
from bson.codec_options import CodecOptions
from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from .policy import shared_customer, visible_query
from .workspace import ZONE, current_actor, new_record, public, request_id, scoped


def today():
    return datetime.now(ZONE).date()


def now():
    return datetime.now(UTC)


def check_revision(record, tag):
    if tag != f'"{record["revision"]}"':
        raise HTTPException(412, "This record changed. Reload and review the current version.")


async def load(collection, record_id, session=None):
    record = await collection.find_one(await visible_query(collection, session, id=record_id), session=session)
    if not record and collection.name == "customers":
        record = await shared_customer(collection.database, record_id, session)
    if not record:
        raise HTTPException(404, "Record unavailable.")
    return record


async def touch_customer(db, customer, session):
    result = await db.customers.update_one({
        "organization_id": customer["organization_id"], "branch_id": customer["branch_id"],
        "id": customer["id"], "privacy_status": {"$nin": ["Archived", "Erased"]},
    }, {"$inc": {"activity_revision": 1}}, session=session)
    if not result.matched_count:
        raise HTTPException(409, "The customer is archived or unavailable.")


async def revise(collection, record, changes, session):
    updated = await collection.find_one_and_update(
        await visible_query(collection, session, id=record["id"], revision=record["revision"]),
        {"$set": {**changes, "updated_at": now()}, "$inc": {"revision": 1}},
        return_document=ReturnDocument.AFTER, session=session,
    )
    if not updated:
        raise HTTPException(412, "This record changed. Reload and review the current version.")
    return updated


async def transaction(db, command):
    async with db.client.start_session() as session:
        return await session.with_transaction(command)


async def once(db, operation, key, data, command):
    digest = hashlib.sha256(data.model_dump_json().encode()).hexdigest()
    request_id = f"{operation}:{key}"

    replay_collections = {
        "booking": db.bookings, "cancel": db.bookings, "receipt": db.receipts,
        "reverse-receipt": db.receipts, "refund": db.refunds,
        "delivery": db.deliveries, "deposit-waiver": db.deposit_waivers,
        "retention": db.retention,
        "ownership-transfer": db.ownerships,
    }
    async def run(session):
        previous = await db.commands.find_one(scoped(id=request_id), session=session)
        if previous:
            if previous["fingerprint"] != digest:
                raise HTTPException(409, "This idempotency key already belongs to a different request.")
            if previous.get("actor", "local-development") != current_actor.get():
                raise HTTPException(409, "This idempotency key has already been used.")
            if previous.get("erased"):
                raise HTTPException(410, "The request result was erased under the retention policy.")
            record = previous["result"]
            collection = replay_collections.get(operation.split(":", 1)[0])
            if collection is not None:
                await load(collection, record["id"], session)
            return record
        result = await command(session)
        # Return the same timestamp precision as the durable replay payload.
        result = BSON.encode(result).decode(CodecOptions(tz_aware=True, tzinfo=UTC))
        await db.commands.insert_one(
            new_record(fingerprint=digest, result=result, actor=current_actor.get()) | {"id": request_id},
            session=session,
        )
        return result

    try:
        return await transaction(db, run)
    except DuplicateKeyError:
        try:
            return await transaction(db, run)
        except DuplicateKeyError as exc:
            raise HTTPException(409, "A matching reference or reservation already exists. Reload and review it.") from exc


async def event(db, name, record_id, actor, session, *, changes=None, **metadata):
    summary = {key: metadata[key] for key in ("status", "decision", "active", "quote_number", "policy_revision")
               if key in metadata}
    if changes:
        summary.update(changes)
    details = {"event": name, "record_id": record_id, "actor": actor, "request_id": request_id.get(), **metadata}
    await db.audit_events.insert_one(new_record(**details, change_summary=summary), session=session)
    await db.outbox.insert_one(new_record(event=name, record_id=record_id, payload=details, status="Pending"), session=session)


def render_record(record):
    def encode(value):
        if hasattr(value, "to_decimal"):
            return format(value.to_decimal(), ".2f")
        if isinstance(value, Decimal):
            return format(value, ".2f")
        if isinstance(value, dict):
            return {key: encode(item) for key, item in value.items()}
        if isinstance(value, list):
            return [encode(item) for item in value]
        if isinstance(value, date) and not isinstance(value, datetime):
            return value.isoformat()
        return value

    return encode(public(record))
