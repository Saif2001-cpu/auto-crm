from datetime import datetime, time, timedelta

from ..branch_rules import branch_rules
from ..commands import now
from ..errors import ApplicationError
from ..policy import advisor_scope, has_permission, visible_query
from ..workspace import current_actor, new_record
from .payments import ledger_totals, settlement_amounts


async def reconciliation_report(db, start=None, end=None):
    if not has_permission("payments.read"):
        raise ApplicationError(403, "Financial reporting requires payment read access.")
    rules, _ = await branch_rules(db)
    today = now().astimezone(rules.zone).date()
    end = end or today
    start = start or end.replace(day=1)
    if start > end or end > today or (end - start).days > 366:
        raise ApplicationError(422, "Choose a reporting period of up to one year through today.")
    bounds = {"$gte": datetime.combine(start, time.min, rules.zone),
              "$lt": datetime.combine(end + timedelta(days=1), time.min, rules.zone)}
    criteria = await visible_query(db.receipts, created_at=bounds)
    totals = await ledger_totals(db, criteria)
    receipts, reversals, refunds = settlement_amounts(totals)
    missing = await db.receipts.count_documents(await visible_query(
        db.receipts, created_at={"$not": {"$type": "date"}}, status={"$in": ["Verified", "Reversed", "Refunded"]},
    ))
    report = {
        "start": start.isoformat(), "end": end.isoformat(), "timezone": rules.timezone, "currency": "INR",
        "computed_at": now(), "basis": "Ledger entry date",
        "entries_without_date": missing, "net_verified": format(receipts - reversals - refunds, ".2f"),
        "lines": [{"status": key, "amount": format(amount, ".2f"), "count": count}
                  for key, (amount, count) in sorted(totals.items())],
    }
    snapshot = new_record(
        kind="Finance reconciliation", actor=current_actor.get(), advisor_scope=advisor_scope(), report=report,
        expires_at=now() + timedelta(hours=2),
    )
    await db.report_snapshots.insert_one(snapshot)
    return {**report, "snapshot_id": snapshot["id"]}
