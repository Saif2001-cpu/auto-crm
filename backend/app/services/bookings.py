from decimal import Decimal

from bson import Decimal128

from ..branch_rules import branch_rules
from ..commands import (
    check_revision,
    event,
    load,
    now,
    once,
    render_record,
    revise,
    touch_customer,
    transaction,
)
from ..errors import ApplicationError
from ..models.commercial import (
    BOOKING_OPEN,
    CURRENCY,
    AllocationInput,
    BookingInput,
    Reason,
)
from ..policy import booking_fields, visible_query
from ..stock_validation import verify_stock
from ..views.commercial import quote_view
from ..worklist_search import searchable
from ..workspace import Text, current_actor, new_record, scoped
from .payments import ledger_balance


def fleet_model_values(quote):
    """Allocate the accepted total to variant lines to the cent, preserving the order total."""
    vehicle_lines = quote["vehicle_lines"]
    price_weight = [int(line["unit_price"].to_decimal() * 100) * line["quantity"] for line in vehicle_lines]
    total = int(quote["total"].to_decimal() * 100)
    whole = sum(price_weight)
    result = []
    remaining = total
    for index, line in enumerate(vehicle_lines):
        cents = remaining if index == len(vehicle_lines) - 1 else total * price_weight[index] // whole
        remaining -= cents
        result.append({"model": line["model"], "quantity": line["quantity"], "total_cents": cents})
    return result


async def booking_allocations(db, booking, session=None):
    cursor = db.allocations.find(scoped(booking_id=booking["id"], status={"$in": ["Active", "Delivered"]}), session=session)
    return [allocation async for allocation in cursor]


async def reserve_unit(db, unit_id, booking, session):
    stock = await load(db.stock, unit_id, session)
    expired_hold = stock["status"] == "Held" and stock.get("hold_until") and stock["hold_until"] <= now()
    rules, _ = await branch_rules(db, session)
    source_stamp = stock.get("provider_updated_at") or stock.get("synced_at")
    provider_fresh = (
        stock.get("inventory_source") != "Dealer-management provider" or
        (source_stamp and (now() - source_stamp).total_seconds() <= rules.stock_max_age_seconds)
    )
    if ((stock["status"] != "Available" and not expired_hold) or stock["purpose"] != "Sellable" or not provider_fresh):
        raise ApplicationError(409, {"message": "Choose an available sellable unit with current stock evidence.",
                                  "code": "stock_conflict",
                                  "field_errors": {"unit_id": "Choose an available matching unit.",
                                                   "unit_ids": "Choose available matching units."}})
    allocation_values = {}
    if booking.get("fleet"):
        line = next((item for item in booking["order_lines"] if item["model"] == stock["model"]), None)
        if not line:
            raise ApplicationError(409, "This variant does not appear in the accepted fleet quote.")
        allocations = await booking_allocations(db, booking, session)
        ordinal = sum(item["model"] == stock["model"] for item in allocations)
        if ordinal >= line["quantity"]:
            raise ApplicationError(409, "The accepted quantity for this variant has already been allocated.")
        cents, extra = divmod(line["total_cents"], line["quantity"])
        unit_value = Decimal(cents + (1 if ordinal < extra else 0)) / 100
        allocation_values = {"model": stock["model"], "value": Decimal128(unit_value), "ordinal": ordinal}
    elif stock["model"] != booking["model"]:
        raise ApplicationError(409, {"message": "Choose a compatible variant or leave allocation pending.", "code": "stock_conflict",
                                  "field_errors": {"unit_id": "Choose an available matching unit.",
                                                   "unit_ids": "Choose available matching units."}})
    verification = await verify_stock(stock)
    allocation = new_record(booking_id=booking["id"], unit_id=unit_id, status="Active", **allocation_values, **verification)
    await revise(db.stock, stock, {"status": "Allocated", "booking_id": booking["id"], "hold_until": None}, session)
    await db.allocations.insert_one(allocation, session=session)
    await event(db, "stock.allocated", unit_id, current_actor.get(), session, booking_id=booking["id"],
                changes={"to_status": "Allocated"})
    return {"unit_id": unit_id, "allocation_id": allocation["id"]}


async def confirm_booking(db, data: BookingInput, key: str, tag: str):

    async def confirm(session):
        quote = await load(db.quotes, data.quote_id, session)
        check_revision(quote, tag)
        previous = await db.bookings.find_one(scoped(quote_id=quote["id"]), session=session)
        if previous:
            raise ApplicationError(409, "This quote revision already has a booking.")
        if quote_view(quote)["status"] != "Accepted":
            raise ApplicationError(409, "Confirm customer acceptance on a valid issued quote revision first.")
        deal = await load(db.deals, quote["deal_id"], session)
        customer = await load(db.customers, deal["customer_id"], session)
        await touch_customer(db, customer, session)
        if deal.get("booking_id"):
            raise ApplicationError(409, "This deal already has a confirmed booking.")
        deposit = await ledger_balance(db, deal["id"], session)
        waiver = await db.deposit_waivers.find_one(scoped(deal_id=deal["id"]), session=session)
        rules, policy_revision = await branch_rules(db, session)
        minimum_due = min(rules.minimum_deposit, quote["total"].to_decimal())
        if not rules.deposit_waiver_allowed:
            waiver = None
        if deposit < minimum_due and not waiver:
            raise ApplicationError(409, {"message": "A verified deposit or approved waiver is required.", "code": "deposit_required"})
        if data.requested_delivery and data.requested_delivery < now().astimezone(rules.zone).date():
            raise ApplicationError(422, "Requested delivery must be today or later.")
        booking = new_record(
            **data.model_dump(mode="json", exclude={"unit_id", "unit_ids", "finance_required"}),
            customer_id=customer["id"], deal_id=deal["id"], model=quote["model"], quote_number=quote["number"],
            total=quote["total"], currency=quote["currency"], status="Confirmed", confirmed_at=now(), revision=1,
            finance_required=data.finance_required or data.payment_mode == "Financing",
            minimum_deposit=Decimal128(minimum_due), branch_policy_revision=policy_revision, verified_deposit_at_confirmation=Decimal128(deposit),
            waiver_id=waiver["id"] if waiver else None,
        )
        if quote.get("fleet"):
            booking.update(fleet=True, order_lines=fleet_model_values(quote), quantity=quote["quantity"])
            for unit_id in data.unit_ids or ([data.unit_id] if data.unit_id else []):
                await reserve_unit(db, unit_id, booking, session)
            for allocation in await booking_allocations(db, booking, session):
                if allocation.get("source_valid_until") and allocation["source_valid_until"] <= now():
                    raise ApplicationError(409, "A stock verification expired while reserving the fleet. Retry confirmation.")
        else:
            if len(data.unit_ids) > 1:
                raise ApplicationError(422, "Retail bookings accept one stock unit.")
            unit_id = data.unit_id or next(iter(data.unit_ids), None)
            if unit_id:
                booking.update(await reserve_unit(db, unit_id, booking, session))
        booking = searchable("bookings", booking)
        await db.bookings.insert_one(booking, session=session)
        await revise(db.deals, deal, {"booking_id": booking["id"]}, session)
        await event(db, "booking.confirmed", booking["id"], current_actor.get(), session, quote_id=quote["id"])
        return booking

    return booking_fields(render_record(await once(db, "booking", key, data, confirm)))


async def bookings(db, after: Text | None = None):
    filters = {"id": {"$gt": after}} if after else {}
    cursor = db.bookings.find(await visible_query(db.bookings, **filters)).sort("id", 1).limit(100)
    return [booking_fields(render_record(row)) async for row in cursor]


async def booking_detail(db, booking_id: str):
    booking = await load(db.bookings, booking_id)
    balance = await ledger_balance(db, booking["deal_id"])
    refund = await db.refunds.find_one(scoped(booking_id=booking_id))
    return booking_fields({
        **render_record(booking), "verified_balance": format(balance, ".2f"),
        "remaining_balance": format(max(booking["total"].to_decimal() - balance, 0), ".2f"),
        "refund": render_record(refund) if refund else None,
    })


async def list_booking_allocations(db, booking_id: str):
    booking = await load(db.bookings, booking_id)
    rows = await booking_allocations(db, booking)
    results = []
    for row in rows:
        stock = await load(db.stock, row["unit_id"])
        results.append({
            "id": row["id"], "unit_id": stock["id"], "stock_number": stock["stock_number"],
            "model": stock["model"], "status": row["status"], "delivery_id": row.get("delivery_id"),
        })
    return results


async def allocate(db, booking_id: str, data: AllocationInput, tag: str):

    async def assign(session):
        booking = await load(db.bookings, booking_id, session)
        check_revision(booking, tag)
        if booking["status"] not in BOOKING_OPEN or (not booking.get("fleet") and booking.get("allocation_id")):
            raise ApplicationError(409, "This booking cannot receive another allocation.")
        changes = await reserve_unit(db, data.unit_id, booking, session)
        updated = await revise(db.bookings, booking, {} if booking.get("fleet") else changes, session)
        return {"id": booking["id"], **changes, "revision": updated["revision"]}

    return await transaction(db, assign)


async def request_cancellation(db, booking_id: str, data: Reason, tag: str):

    async def submit(session):
        booking = await load(db.bookings, booking_id, session)
        check_revision(booking, tag)
        if booking["status"] != "Confirmed":
            raise ApplicationError(409, "Only a confirmed booking can be cancelled.")
        record = await revise(db.bookings, booking, {"status": "Cancellation requested",
            "cancellation_reason": data.reason, "cancellation_requested_at": now(),
            "cancellation_requested_by": current_actor.get()}, session)
        await event(db, "booking.cancellation_requested", booking_id, current_actor.get(), session)
        return booking_fields(render_record(record))

    return await transaction(db, submit)


async def approve_cancellation(db, booking_id: str, data: Reason, tag: str, key: str):

    async def cancel(session):
        booking = await load(db.bookings, booking_id, session)
        check_revision(booking, tag)
        if booking["status"] != "Cancellation requested":
            raise ApplicationError(409, "A cancellation request is required before approval.")
        deal = await load(db.deals, booking["deal_id"], session)
        for allocation in await booking_allocations(db, booking, session):
            unit = await load(db.stock, allocation["unit_id"], session)
            if allocation["status"] != "Active" or unit.get("booking_id") != booking_id:
                raise ApplicationError(409, "The allocation changed. Review the stock record.")
            await db.allocations.update_one(scoped(id=allocation["id"]), {"$set": {"status": "Released", "released_at": now()}}, session=session)
            await revise(db.stock, unit, {"status": "Available", "booking_id": None}, session)
            await event(db, "stock.released", unit["id"], current_actor.get(), session, booking_id=booking_id)
        amount = await ledger_balance(db, deal["id"], session)
        if amount > 0:
            await db.refunds.insert_one(new_record(
                booking_id=booking_id, deal_id=deal["id"], amount=Decimal128(amount), currency=CURRENCY,
                status="Pending", revision=1,
            ), session=session)
        # An open refund retains the deal lock until money is reconciled.
        await revise(db.deals, deal, {"booking_id": booking_id if amount > 0 else None}, session)
        record = await revise(db.bookings, booking, {
            "status": "Cancelled", "cancelled_at": now(), "cancellation_approval": data.reason,
        }, session)
        await event(db, "booking.cancelled", booking_id, current_actor.get(), session,
                    changes={"from_status": booking["status"], "to_status": "Cancelled"})
        return record

    return booking_fields(render_record(await once(db, f"cancel:{booking_id}", key, data, cancel)))
