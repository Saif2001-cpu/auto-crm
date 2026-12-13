import hashlib
from datetime import timedelta
from urllib.parse import urlsplit

import httpx

from .commands import now
from .settings import setting
from .workspace import new_record, scoped


async def queue_drive_reminder(db, drive, session):
    due = drive["start"] - timedelta(hours=24)
    job_id = hashlib.sha256((drive["id"] + drive["start"].isoformat()).encode()).hexdigest()
    job = new_record(
        kind="Drive reminder", actor="system", issuer=None, revision=1, status="Queued",
        attempts=0, available_at=max(due, now()), drive_id=drive["id"], appointment_start=drive["start"],
    ) | {"id": job_id}
    await db.jobs.update_one(scoped(id=job_id), {"$setOnInsert": job}, upsert=True, session=session)
    await db.jobs.update_one(scoped(id=job_id, status="Skipped"), {
        "$set": {"status": "Queued", "available_at": job["available_at"], "attempts": 0}, "$inc": {"revision": 1},
    }, session=session)


async def send_message(endpoint, token, payload, key):
    async with httpx.AsyncClient(timeout=10) as client:
        result = await client.post(endpoint, json=payload, headers={
            "Authorization": "Bearer " + token, "Idempotency-Key": key,
        })
        result.raise_for_status()


async def deliver_drive_reminder(db, job):
    endpoint = setting("MESSAGING_ENDPOINT")
    token = setting("MESSAGING_TOKEN")
    if not endpoint or not token:
        return {"status": "Skipped", "message": "Messaging adapter is unavailable."}
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        return {"status": "Failed", "message": "Use an approved HTTPS messaging endpoint."}
    drive = await db.drives.find_one(scoped(id=job["drive_id"], status="Scheduled", start=job["appointment_start"]))
    if not drive or drive["start"] <= now():
        return {"status": "Skipped", "message": "The scheduled appointment changed."}
    enquiry = await db.enquiries.find_one(scoped(id=drive["enquiry_id"]))
    if not enquiry or enquiry["status"] in {"Lost", "Transferred"} or not enquiry.get("customer_id"):
        return {"status": "Skipped", "message": "No active linked enquiry."}
    customer = await db.customers.find_one(scoped(id=enquiry["customer_id"], privacy_status={"$nin": ["Archived", "Erased"]}))
    if not customer:
        return {"status": "Skipped", "message": "No in-branch contact permission."}
    for channel, field in (("Email", "email"), ("Messaging", "phone")):
        if not customer.get(field):
            continue
        permission = await db.consents.find_one(scoped(
            customer_id=customer["id"], purpose="Test-drive reminder", channel=channel,
        ), sort=[("created_at", -1), ("id", -1)])
        if not permission or permission["decision"] != "Granted":
            continue
        if not await db.drives.find_one(scoped(id=drive["id"], status="Scheduled", start=job["appointment_start"]), {"_id": 1}):
            return {"status": "Skipped", "message": "The scheduled appointment changed."}
        try:
            await send_message(endpoint, token, {
                "recipient": customer[field], "channel": channel, "template": "test-drive-reminder",
                "start": drive["start"].isoformat(), "timezone": drive.get("timezone", "Asia/Kolkata"),
                "location": drive.get("location", "Showroom"),
            }, job["id"])
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code < 500 and exc.response.status_code != 429:
                return {"status": "Failed", "message": "The messaging adapter rejected the reminder."}
            raise
        return {"status": "Completed", "sent_at": now()}
    return {"status": "Skipped", "message": "No current permission for a reminder channel."}
