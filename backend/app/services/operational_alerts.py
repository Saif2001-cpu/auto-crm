import logging
from datetime import timedelta

from ..commands import now

logger = logging.getLogger(__name__)
CONFLICTS = {"slot_conflict", "stock_conflict"}


async def count_conflict(db, scope, code):
    stamp = now()
    hour = stamp.replace(minute=0, second=0, microsecond=0)
    await db.operations_counters.update_one(
        {**scope, "code": code, "hour": hour},
        {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": hour + timedelta(days=2)}},
        upsert=True,
    )


async def alerts(db, scope, jobs, lag, report_at, stamp):
    result = []
    if jobs["Failed"]:
        result.append({"code": "failed_jobs", "severity": "Attention", "count": jobs["Failed"],
                       "message": "Worker jobs have exhausted their retry allowance."})
    for provider in lag:
        if provider["oldest_pending_seconds"] >= 900:
            result.append({"code": "integration_lag:" + provider["source"], "severity": "Attention",
                           "count": provider["pending"], "message": "Provider events have been pending for at least 15 minutes."})
    if report_at and stamp - report_at >= timedelta(minutes=5):
        result.append({"code": "report_age", "severity": "Info", "count": 1,
                       "message": "The last generated sales snapshot is older than five minutes."})
    hour = stamp.replace(minute=0, second=0, microsecond=0)
    async for record in db.operations_counters.find({**scope, "hour": hour, "count": {"$gte": 5}}).sort("code", 1):
        result.append({"code": record["code"], "severity": "Attention", "count": record["count"],
                       "message": "At least five conflicts of this kind occurred in the current hour."})
    return result
