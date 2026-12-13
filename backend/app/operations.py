import json
import logging
from datetime import date, datetime, time, timedelta
from time import perf_counter

from fastapi import APIRouter, HTTPException, Request
from pymongo.errors import PyMongoError

from .commands import now, render_record
from .services.operational_alerts import alerts, count_conflict
from .workspace import SCOPE, ZONE, Text, scoped

router = APIRouter(prefix="/api/v1")
logger = logging.getLogger("uvicorn.error")


async def log_api_request(request: Request, call_next):
    if not request.url.path.startswith("/api/v1/"):
        return await call_next(request)
    started = perf_counter()
    response = None
    try:
        response = await call_next(request)
        return response
    finally:
        route = request.scope.get("route")
        conflict = getattr(request.state, "conflict_code", None)
        if conflict:
            grant = getattr(request.state, "grant", SCOPE)
            branch = {field: grant[field] for field in SCOPE}
            try:
                await count_conflict(request.app.state.db, branch, conflict)
            except PyMongoError:
                logger.warning("Operational conflict counter unavailable")
        logger.info(json.dumps({
            "event": "api.request",
            "conflict_code": conflict,
            "route": getattr(route, "path", "unmatched"),
            "method": request.method,
            "status": response.status_code if response is not None else 500,
            "duration_ms": round((perf_counter() - started) * 1000, 2),
            "request_id": response.headers.get("X-Request-ID") if response is not None else None,
        }))


@router.get("/audit/events")
async def audit_events(request: Request, start: date | None = None, end: date | None = None,
                       after: Text | None = None, event: Text | None = None):
    if (start and end and start > end) or end == date.max:
        raise HTTPException(422, "Choose a valid audit date range.")
    created = {}
    if start:
        created["$gte"] = datetime.combine(start, time.min, ZONE)
    if end:
        created["$lt"] = datetime.combine(end + timedelta(days=1), time.min, ZONE)
    fields = {key: value for key, value in {"created_at": created, "event": event}.items() if value}
    if after:
        fields["id"] = {"$gt": after}
    cursor = request.app.state.db.audit_events.find(scoped(**fields), {
        "id": 1, "event": 1, "record_id": 1, "actor": 1, "request_id": 1, "created_at": 1, "change_summary": 1,
    }).sort("id", 1).limit(100)
    return [render_record(row) async for row in cursor]


@router.get("/operations/jobs")
async def operations(request: Request):
    db = request.app.state.db
    stamp = now()
    states = ("Queued", "Running", "Failed", "Rejected", "Revoked")
    job_counts = {state: await db.jobs.count_documents(scoped(status=state)) for state in states}
    late = await db.jobs.count_documents(scoped(
        status="Queued", available_at={"$lt": stamp - timedelta(minutes=15)},
    ))
    pending = {"Queued", "Running"}
    cursor = await db.jobs.aggregate([
        {"$match": scoped(kind="Provider event", status={"$in": sorted(pending)})},
        {"$group": {"_id": "$source", "pending": {"$sum": 1}, "oldest": {"$min": "$created_at"}}},
        {"$sort": {"_id": 1}},
    ], maxTimeMS=5000)
    provider_queue = [{"source": row["_id"], "pending": row["pending"],
                       "oldest_pending_seconds": max(0, int((stamp - row["oldest"]).total_seconds()))}
                      async for row in cursor]
    latest_report = await db.report_snapshots.find_one(scoped(kind={"$in": [None, "Sales report"]}), {"created_at": 1}, sort=[("created_at", -1)])
    report_at = latest_report["created_at"] if latest_report else None
    return {"alerts": await alerts(db, scoped(), job_counts, provider_queue, report_at, stamp),
            "job_counts": job_counts, "eligible_jobs_delayed_over_15_minutes": late,
            "provider_queue": provider_queue, "last_report_snapshot_at": report_at,
            "computed_at": stamp}
