from urllib.parse import urlsplit

import httpx

from ..commands import (
    check_revision,
    event,
    load,
    now,
    render_record,
    revise,
    touch_customer,
    transaction,
)
from ..errors import ApplicationError
from ..policy import visible_query
from ..reminders import send_message
from ..settings import setting
from ..workspace import current_actor, new_record, scoped

CHANNEL_FIELDS = {"Email": "email", "Messaging": "phone", "Phone": "phone"}


async def warranty_milestone(db, ownership_id, data, tag):
    async def save(session):
        owned = await load(db.ownerships, ownership_id, session)
        check_revision(owned, tag)
        if owned["status"] != "Active" or data.expires_on.isoformat() < owned["started_at"].date().isoformat():
            raise ApplicationError(422, "Choose current ownership and a warranty expiry after the start of ownership.")
        updated = await revise(db.ownerships, owned, {
            "warranty_expires_on": data.expires_on.isoformat(), "warranty_reference": data.evidence_reference,
        }, session)
        await event(db, "ownership.warranty_recorded", ownership_id, current_actor.get(), session)
        return render_record(updated)
    return await transaction(db, save)


async def list_retention(db):
    cursor = db.retention.find(await visible_query(db.retention)).sort([("created_at", -1), ("id", -1)]).limit(100)
    records = [render_record(record) async for record in cursor]
    ids = ["retention-message:" + record["id"] for record in records]
    statuses = {job["id"]: job["status"] async for job in db.jobs.find(
        scoped(id={"$in": ids}, kind="Retention message"), {"id": 1, "status": 1},
    )}
    return [{**record, "delivery_status": statuses.get("retention-message:" + record["id"])} for record in records]


async def current_permission(db, candidate, session=None):
    return await db.consents.find_one(scoped(
        customer_id=candidate["customer_id"], channel=candidate["channel"], purpose=candidate["purpose"],
    ), sort=[("created_at", -1), ("id", -1)], session=session)


async def queue_message(db, retention_id, identity):
    async def enqueue(session):
        candidate = await load(db.retention, retention_id, session)
        if candidate["status"] not in {"Proposed", "Queued", "Send failed"}:
            raise ApplicationError(409, "Only a live retention proposal can be sent.")
        customer = await load(db.customers, candidate["customer_id"], session)
        await touch_customer(db, customer, session)
        permission = await current_permission(db, candidate, session)
        if not permission or permission["decision"] != "Granted":
            raise ApplicationError(409, "Record current permission for this contact channel first.")
        if not customer.get(CHANNEL_FIELDS[candidate["channel"]]):
            raise ApplicationError(422, "The customer has no contact for this channel.")
        address = scoped(id="retention-message:" + retention_id)
        job = await db.jobs.find_one(address, session=session)
        if job and job["status"] in {"Queued", "Running", "Completed"}:
            return {"id": job["id"], "status": job["status"]}
        payload = new_record(
            kind="Retention message", **identity, status="Queued", retention_id=retention_id,
            attempts=0, available_at=now(), revision=1,
        ) | address
        if job:
            await db.jobs.update_one(address, {"$set": payload}, session=session)
        else:
            await db.jobs.insert_one(payload, session=session)
        await db.retention.update_one(scoped(id=retention_id), {"$set": {"status": "Queued"}}, session=session)
        await event(db, "retention.message_queued", retention_id, current_actor.get(), session)
        return {"id": payload["id"], "status": "Queued"}
    return await transaction(db, enqueue)


async def deliver_message(db, job):
    candidate = await db.retention.find_one(await visible_query(db.retention, id=job["retention_id"], status="Queued"))
    if not candidate:
        return {"status": "Skipped"}
    ownership = await db.ownerships.find_one(scoped(id=candidate["ownership_id"], status="Active"))
    customer = await db.customers.find_one(await visible_query(db.customers, id=candidate["customer_id"]))
    permission = await current_permission(db, candidate)
    recipient = customer.get(CHANNEL_FIELDS[candidate["channel"]]) if customer else None
    if not ownership or not recipient or not permission or permission["decision"] != "Granted":
        await db.retention.update_one(scoped(id=candidate["id"], status="Queued"), {"$set": {"status": "Permission withdrawn"}})
        return {"status": "Skipped"}
    endpoint, token = setting("MESSAGING_ENDPOINT"), setting("MESSAGING_TOKEN")
    url = urlsplit(endpoint or "")
    if not token or url.scheme != "https" or not url.netloc or url.username or url.password:
        raise ApplicationError(503, "The messaging adapter is unavailable.")
    try:
        await send_message(endpoint, token, {
            "recipient": recipient, "channel": candidate["channel"],
            "template": "insurance-renewal" if candidate["purpose"] == "Renewal" else "vehicle-upgrade",
            "milestone": candidate["milestone"],
        }, job["id"])
    except httpx.HTTPStatusError as error:
        if error.response.status_code < 500 and error.response.status_code != 429:
            await db.retention.update_one(scoped(id=candidate["id"], status="Queued"), {"$set": {"status": "Send failed"}})
            return {"status": "Rejected"}
        raise
    async def mark_sent(session):
        result = await db.retention.update_one(scoped(id=candidate["id"], status="Queued"),
            {"$set": {"status": "Sent", "sent_at": now(), "sent_consent_id": permission["id"]}}, session=session)
        if result.modified_count:
            await event(db, "retention.message_sent", candidate["id"], current_actor.get(), session, status="Sent")

    await transaction(db, mark_sent)
    return {"status": "Completed"}
