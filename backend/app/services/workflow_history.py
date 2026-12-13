from ..commands import now, render_record
from ..workspace import current_actor, new_record, scoped


async def record_state(db, family, record_id, customer_id, status, session, *, evidence=None, occurred_at=None, source=None):
    await db.workflow_history.insert_one(new_record(
        family=family, record_id=record_id, customer_id=customer_id, status=status, actor=current_actor.get(),
        source=source or ("Provider" if occurred_at else "Manual"), occurred_at=occurred_at or now(),
        evidence_reference=evidence,
    ), session=session)


async def state_history(db, family, record_id, limit=100):
    cursor = db.workflow_history.find(scoped(family=family, record_id=record_id))
    return [render_record(row) async for row in cursor.sort([("occurred_at", -1), ("id", -1)]).limit(limit)]
