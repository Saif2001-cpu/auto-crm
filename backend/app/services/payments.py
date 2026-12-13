from decimal import Decimal

from bson import Decimal128
from pymongo.read_concern import ReadConcern

from ..branch_rules import branch_rules
from ..commands import (
    event,
    load,
    once,
    render_record,
    revise,
    touch_customer,
)
from ..errors import ApplicationError
from ..models.commercial import (
    BOOKING_OPEN,
    CURRENCY,
    Deposit,
    PaymentExpectation,
    Reason,
    ReceiptInput,
    RefundInput,
    Waiver,
)
from ..workspace import current_actor, new_record, scoped


async def ledger_totals(db, filters, session=None):
    cursor = await db.receipts.aggregate([
        {"$match": {**filters, "status": {"$in": ["Verified", "Reversed", "Refunded"]}}},
        {"$group": {"_id": "$status", "amount": {"$sum": "$amount"}, "count": {"$sum": 1}}},
    ], session=session)
    return {row["_id"]: (row["amount"].to_decimal(), row["count"]) async for row in cursor}


def settlement_amounts(totals):
    return tuple(totals.get(status, (Decimal(0), 0))[0] for status in ("Verified", "Reversed", "Refunded"))


async def ledger_balance(db, deal_id, session=None):
    settled, reversed_total, refunded = settlement_amounts(await ledger_totals(db, scoped(deal_id=deal_id), session))
    return settled - reversed_total - refunded


async def list_receipts(db, deal_id: str):
    async def snapshot(session):
        deal = await load(db.deals, deal_id, session)
        filters = scoped(deal_id=deal_id)
        receipts = db.receipts.find(filters, session=session).sort([("created_at", -1), ("id", -1)]).limit(100)
        rules, _ = await branch_rules(db, session)
        settled, reversed_total, refunded = settlement_amounts(await ledger_totals(db, filters, session))
        balance = settled - reversed_total - refunded
        booking = await db.bookings.find_one(scoped(id=deal.get("booking_id")), session=session)
        offer = await db.quotes.find_one(scoped(id=deal.get("latest_quote_id")), session=session) if not booking else None
        contract = booking or offer
        due = contract["total"].to_decimal() if contract else None
        approved_credit = Decimal(0)
        if booking:
            trade = await db.trade_ins.find_one(scoped(booking_id=booking["id"]), sort=[("number", -1)], session=session)
            if trade and trade["status"] == "Title transferred":
                approved_credit = trade["credit"].to_decimal()
        return {
            "verified_balance": format(balance, ".2f"),
            "verified_receipts": format(settled, ".2f"), "reversals": format(reversed_total, ".2f"),
            "refunds": format(refunded, ".2f"), "approved_credit": format(approved_credit, ".2f"),
            "total_due": format(due, ".2f") if due is not None else None,
            "remaining_balance": format(max(due - balance - approved_credit, 0), ".2f") if due is not None else None,
            "minimum_deposit": format((booking or {}).get("minimum_deposit", Decimal128(rules.minimum_deposit)).to_decimal(), ".2f"),
            "entries": [render_record(row) async for row in receipts],
        }

    async with db.client.start_session() as session:
        return await session.with_transaction(snapshot, read_concern=ReadConcern("snapshot"))


async def payment_expectation(db, data: PaymentExpectation, key: str):

    async def record(session):
        deal = await load(db.deals, data.deal_id, session)
        if await db.receipts.find_one(scoped(source="Payment expectation", reference=data.reference), session=session):
            raise ApplicationError(409, "That expectation reference is already recorded.")
        expected = new_record(
            deal_id=deal["id"], reference=data.reference, amount=Decimal128(data.amount), currency=CURRENCY,
            source="Payment expectation", status=data.status, recorded_by=current_actor.get(),
        )
        await db.receipts.insert_one(expected, session=session)
        await event(db, "receipt.expectation_recorded", expected["id"], current_actor.get(), session,
                    deal_id=deal["id"])
        return expected

    return render_record(await once(db, "receipt", key, data, record))


async def write_receipt(db, data, key, booking_id=None):
    async def record(session):
        deal = await load(db.deals, data.deal_id, session)
        customer = await load(db.customers, deal["customer_id"], session)
        await touch_customer(db, customer, session)
        existing = await db.receipts.find_one(scoped(source=data.source, reference=data.reference), session=session)
        if existing:
            if existing["deal_id"] != data.deal_id or existing["amount"].to_decimal() != data.amount or existing["status"] != "Verified":
                raise ApplicationError(409, "That receipt reference has already been used.")
            return existing
        active_booking = deal.get("booking_id")
        if booking_id and booking_id != active_booking:
            raise ApplicationError(409, "The booking is no longer active for this deal.")
        if active_booking:
            booking = await load(db.bookings, active_booking, session)
            if booking["status"] not in BOOKING_OPEN | {"Cancellation requested"}:
                raise ApplicationError(409, "This booking can no longer receive a payment.")
        expectation_id = getattr(data, "expectation_id", None)
        if expectation_id:
            expected = await load(db.receipts, expectation_id, session)
            if expected["deal_id"] != deal["id"] or expected["status"] not in {"Expected", "Pending verification"}:
                raise ApplicationError(422, "The payment expectation does not belong to this deal.")
            if expected["amount"].to_decimal() != data.amount:
                raise ApplicationError(422, "The verified amount differs from the payment expectation.")
            if await db.receipts.find_one(scoped(expectation_id=expectation_id), session=session):
                raise ApplicationError(409, "This payment expectation already has verified evidence.")
        receipt = new_record(
            reference=data.reference, amount=Decimal128(data.amount), currency=CURRENCY, source=data.source,
            source_kind="Provider evidence" if data.source == "Provider settlement" else "Manual pilot evidence", verified_by=current_actor.get(), status="Verified", deal_id=deal["id"],
        )
        if expectation_id:
            receipt["expectation_id"] = expectation_id
        await db.receipts.insert_one(receipt, session=session)
        await revise(db.deals, deal, {}, session)
        await event(db, "receipt.verified", receipt["id"], current_actor.get(), session, deal_id=deal["id"], status="Verified")
        return receipt

    return render_record(await once(db, f"receipt:{booking_id or 'deposit'}", key, data, record))


async def save_deposit(db, data: ReceiptInput, key: str):
    return await write_receipt(db, data, key)


async def booking_receipt(db, booking_id: str, data: Deposit, key: str):
    booking = await load(db.bookings, booking_id)
    return await write_receipt(db, ReceiptInput(**data.model_dump(), deal_id=booking["deal_id"]), key, booking_id)


async def approve_waiver(db, data: Waiver, key: str):

    async def approve(session):
        rules, policy_revision = await branch_rules(db, session)
        if not rules.deposit_waiver_allowed:
            raise ApplicationError(409, "The current branch policy does not allow a deposit waiver.")
        deal = await load(db.deals, data.deal_id, session)
        existing = await db.deposit_waivers.find_one(scoped(deal_id=deal["id"]), session=session)
        if existing:
            if existing["reason"] != data.reason:
                raise ApplicationError(409, "A different deposit waiver is already recorded.")
            return existing
        waiver = new_record(deal_id=deal["id"], reason=data.reason, policy="branch-deposit", branch_policy_revision=policy_revision, approved_by=current_actor.get())
        await db.deposit_waivers.insert_one(waiver, session=session)
        await revise(db.deals, deal, {}, session)
        await event(db, "deposit.waived", waiver["id"], current_actor.get(), session, deal_id=deal["id"])
        return waiver

    return render_record(await once(db, "deposit-waiver", key, data, approve))


async def process_refund(db, booking_id: str, data: RefundInput, key: str):

    async def apply(session):
        booking = await load(db.bookings, booking_id, session)
        deal = await load(db.deals, booking["deal_id"], session)
        refund = await db.refunds.find_one(scoped(booking_id=booking_id), session=session)
        if not refund:
            raise ApplicationError(404, "Refund request unavailable.")
        if refund["status"] == "Verified":
            raise ApplicationError(409, "The refund has already been verified.")
        if data.status == "Verified":
            balance = await ledger_balance(db, deal["id"], session)
            if balance != refund["amount"].to_decimal():
                raise ApplicationError(409, "The ledger changed. Reconcile the refund amount before recording it.")
            await db.receipts.insert_one(new_record(
                deal_id=deal["id"], booking_id=booking_id, refund_id=refund["id"], currency=CURRENCY,
                reference=data.reference, amount=refund["amount"], status="Refunded",
                source="Manual refund", verified_by=current_actor.get(),
            ), session=session)
            await revise(db.deals, deal, {"booking_id": None}, session)
        updated = await revise(db.refunds, refund, {
            "status": data.status, "reference": data.reference, "reason": data.reason,
        }, session)
        await event(db, f"refund.{data.status.lower()}", refund["id"], current_actor.get(), session, booking_id=booking_id)
        return updated

    return render_record(await once(db, f"refund:{booking_id}", key, data, apply))


async def reverse_receipt(db, receipt_id: str, data: Reason, key: str):

    async def reverse(session):
        original = await load(db.receipts, receipt_id, session)
        if original["status"] != "Verified":
            raise ApplicationError(409, "Only a verified receipt can be reversed.")
        deal = await load(db.deals, original["deal_id"], session)
        if deal.get("booking_id"):
            booking = await load(db.bookings, deal["booking_id"], session)
            if booking["status"] in {"Cancelled", "Delivered"}:
                raise ApplicationError(409, "Reconcile the related refund or delivery before reversing this receipt.")
        if await db.receipts.find_one(scoped(original_receipt_id=receipt_id), session=session):
            raise ApplicationError(409, "This receipt has already been reversed.")
        reversal = new_record(
            deal_id=deal["id"], reference=receipt_id, original_receipt_id=receipt_id, amount=original["amount"],
            status="Reversed", currency=CURRENCY, source="Manual reversal", reason=data.reason, verified_by=current_actor.get(),
        )
        await db.receipts.insert_one(reversal, session=session)
        await revise(db.deals, deal, {}, session)
        await event(db, "receipt.reversed", reversal["id"], current_actor.get(), session, receipt_id=receipt_id, status="Reversed")
        return reversal

    return render_record(await once(db, f"reverse-receipt:{receipt_id}", key, data, reverse))
