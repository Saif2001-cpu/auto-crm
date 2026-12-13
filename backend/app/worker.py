import asyncio
from datetime import timedelta
from uuid import uuid4

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

from .commands import now
from .errors import ApplicationError
from .integrations import apply_event
from .jobs import MAX_TRIES, export_csv, importing, job_membership
from .policy import membership
from .privacy import purge_evidence
from .reminders import deliver_drive_reminder
from .schema_setup import require_database_schema
from .services.retention_messages import deliver_message
from .settings import database_settings, deployment_mode
from .workspace import SCOPE, current_actor, current_scope


async def process_next(db):
    lease = str(uuid4())
    stamp = now()
    job = await db.jobs.find_one_and_update({
        "attempts": {"$lt": MAX_TRIES},
        "$or": [{"status": "Queued", "available_at": {"$lte": stamp}},
                {"status": "Running", "lease_until": {"$lte": stamp}}],
    }, {"$set": {"status": "Running", "lease_id": lease, "lease_until": stamp + timedelta(minutes=2)},
        "$inc": {"attempts": 1, "revision": 1}}, sort=[("available_at", 1)], return_document=True)
    if not job:
        expired = {"status": "Running", "attempts": {"$gte": MAX_TRIES}, "lease_until": {"$lte": stamp}}
        await db.jobs.update_many({**expired, "kind": "Provider event", "source": "lead"},
                                  {"$set": {"status": "Failed"}, "$inc": {"revision": 1}, "$unset": {"payload": ""}})
        await db.jobs.update_many(expired, {"$set": {"status": "Failed"}, "$inc": {"revision": 1}})
        return False
    scope = current_scope.set({key: job[key] for key in SCOPE})
    actor = current_actor.set(job["actor"])
    result = {}
    actor_grant = None
    try:
        grant = await job_membership(db, job) if job.get("issuer") else None
        actor_grant = membership.set(grant)
        if job.get("issuer") and not grant:
            result["status"] = "Revoked"
        elif job["kind"] == "Evidence purge":
            result = await purge_evidence(db, job)
        elif job["kind"] == "Drive reminder":
            result = await deliver_drive_reminder(db, job)
        elif job["kind"] == "Retention message":
            result = await deliver_message(db, job)
        elif job["kind"] == "Provider event":
            result = await apply_event(db, job) or {}
            result["status"] = "Completed"
        elif job["kind"] == "Enquiry import":
            result["status"] = await importing(db, job, lease)
        elif job["kind"] == "Export":
            result = {"status": "Completed", "snapshot": await export_csv(db, job),
                      "expires_at": now() + timedelta(hours=24)}
    except (ApplicationError, HTTPException) as exc:
        if exc.status_code >= 500:
            result = {"status": "Failed" if job["attempts"] >= MAX_TRIES else "Queued",
                      "available_at": now() + timedelta(seconds=2 ** job["attempts"])}
        else:
            result = {"status": "Rejected", "message": str(exc.detail)}
    except ValueError as exc:
        result = {"status": "Failed", "message": str(exc)}
    except (PyMongoError, httpx.HTTPError, BotoCoreError, ClientError):
        result = {"status": "Failed" if job["attempts"] >= MAX_TRIES else "Queued",
                  "available_at": now() + timedelta(seconds=2 ** job["attempts"])}
    finally:
        if actor_grant is not None:
            membership.reset(actor_grant)
        current_actor.reset(actor)
        current_scope.reset(scope)
    if result and result["status"] != "Lease lost":
        cleared = {"lease_id": "", "lease_until": ""}
        if job["kind"] == "Enquiry import" and result["status"] in {"Completed", "Revoked", "Rejected", "Failed"}:
            cleared["inputs"] = ""
        if job["kind"] == "Provider event" and job.get("source") == "lead" and result["status"] != "Queued":
            cleared["payload"] = ""
        await db.jobs.update_one({"_id": job["_id"], "lease_id": lease}, {
            "$set": result, "$unset": cleared, "$inc": {"revision": 1},
        })
    return True


async def run():
    uri, database_name = database_settings()
    async with AsyncMongoClient(uri, tz_aware=True, serverSelectionTimeoutMS=10000) as client:
        db = client[database_name] if database_name else client.get_default_database(default="fieldwork_auto")
        if deployment_mode() == "production":
            await require_database_schema(db)
        while True:
            try:
                did_work = await process_next(db)
            except PyMongoError:
                did_work = False
            if not did_work:
                await asyncio.sleep(2)


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
