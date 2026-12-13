from datetime import UTC, date, datetime
from typing import Annotated, Literal

from bson import Decimal128
from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, field_validator, model_validator

from .branch_rules import branch_rules, business_due
from .commands import (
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
from .controllers.dependencies import Key, Tag
from .models.commercial import BOOKING_OPEN, Amount, Input, PositiveAmount, Reason
from .policy import booking_fields, has_permission
from .services.bookings import booking_allocations
from .services.funding import funding_credit
from .services.payments import ledger_balance
from .services.workflow_history import record_state, state_history
from .views.readiness import readiness_view
from .workspace import Note, Text, current_actor, new_record, scoped

router = APIRouter(prefix="/api/v1")

OPERATING_GATES = {
    "inspection": ("Pre-delivery inspection", "Stock coordinator"),
    "registration": ("Registration evidence", "Delivery coordinator"),
    "insurance": ("Insurance issuance", "Finance coordinator"),
}
FINANCE_TRANSITIONS = {
    "Requested": {"Documents pending", "Submitted", "Withdrawn"},
    "Documents pending": {"Submitted", "Withdrawn"},
    "Submitted": {"Documents pending", "Approved", "Declined", "Withdrawn"},
    "Approved": {"Disbursed", "Withdrawn"},
    "Declined": {"Requested"},
    "Withdrawn": {"Requested"},
    "Disbursed": set(),
}


class CheckInput(Input):
    status: Literal["Complete", "Waived"]
    reference: Text
    reason: Note | None = None

    @model_validator(mode="after")
    def waiver_reason(self):
        if self.status == "Waived" and not self.reason:
            raise ValueError("A waiver needs a reason")
        return self


class FinanceInput(Input):
    lender: Text
    application_reference: Text
    requested_amount: PositiveAmount
    consent_reference: Text
    coordinator: Text = "Finance coordinator"


class FinanceUpdate(Input):
    status: Literal["Requested", "Documents pending", "Submitted", "Approved", "Declined", "Withdrawn", "Disbursed"]
    evidence_reference: Text
    conditions: Note | None = None
    approval_expiry: date | None = None
    consent_reference: Text | None = None


class InsuranceInput(Input):
    provider: Text
    quote_reference: Text
    status: Literal["Quoted", "Accepted", "Issued"]
    evidence_reference: Text
    expires_on: date | None = None

    @model_validator(mode="after")
    def require_policy_expiry(self):
        if self.status == "Issued" and not self.expires_on:
            raise ValueError("An issued policy needs its expiry date")
        return self


class TradeInInput(Input):
    vehicle: Text
    owner_name: Text
    odometer_km: Annotated[int, Field(ge=0, le=2000000)]
    condition: Note
    inspection_on: date
    credit: Amount


class TradeDecision(Input):
    action: Literal["Approve", "Reject", "Accept", "Transfer title"]
    evidence_reference: Text


class DeliveryInput(Input):
    actual_at: datetime
    unit_id: Text | None = None
    odometer_km: Annotated[int, Field(ge=0, le=2000000)]
    recipient: Text
    acknowledgment_reference: Text

    @field_validator("actual_at")
    @classmethod
    def convert_time(cls, value):
        if not value.tzinfo:
            raise ValueError("Include the handover timezone")
        return value.astimezone(UTC)


async def current_allocation(db, booking, unit_id=None, session=None):
    if booking.get("fleet"):
        if not unit_id:
            return None
        return await db.allocations.find_one(
            scoped(booking_id=booking["id"], unit_id=unit_id, status="Active"), session=session,
        )
    if unit_id and unit_id != booking.get("unit_id"):
        raise HTTPException(404, "Unit unavailable for this booking.")
    if booking.get("allocation_id"):
        return await db.allocations.find_one(scoped(id=booking["allocation_id"]), session=session)
    return None


async def readiness(db, booking, session=None, unit_id=None):
    allocation = await current_allocation(db, booking, unit_id, session)
    stock = await db.stock.find_one(scoped(id=allocation["unit_id"]), session=session) if allocation else None
    finance = await db.finance_cases.find_one(scoped(booking_id=booking["id"]), session=session)
    trade = await db.trade_ins.find_one(scoped(booking_id=booking["id"]), sort=[("number", -1)], session=session)
    insurance = await db.insurance_cases.find_one(scoped(booking_id=booking["id"]), session=session)
    verified = await ledger_balance(db, booking["deal_id"], session)
    credit = trade["credit"].to_decimal() if trade and trade["status"] == "Title transferred" else 0
    rules, _ = await branch_rules(db, session)
    if insurance and insurance["status"] == "Issued" and insurance["expires_on"] >= now().astimezone(rules.zone).date().isoformat():
        insurance_check = {"status": "Complete", "reference": insurance.get("evidence_reference")}
    else:
        insurance_check = {}

    def gate(key, label, owner, passed, reference=None, status=None):
        return {"id": key, "label": label, "owner": owner, "ready": passed,
                "reference": reference, "status": status or ("Complete" if passed else "Pending")}

    commitment = funding_credit(booking, finance, rules)
    gates = [
        gate("booking", "Confirmed booking", "Sales advisor", booking["status"] in BOOKING_OPEN, booking["id"]),
        gate("allocation", "Allocated stock unit", "Stock coordinator", bool(
            stock and allocation and stock["status"] == "Allocated" and stock.get("booking_id") == booking["id"]
            and allocation["status"] == "Active" and allocation["unit_id"] == stock["id"]
        ), stock["stock_number"] if stock else None),
        gate("balance", "Settled delivery balance", "Cashier", verified + credit + commitment >= booking["total"].to_decimal(),
             booking["deal_id"]),
    ]
    if booking["finance_required"]:
        funded = bool(commitment or (finance and finance["status"] == "Disbursed"))
        gates.append(gate("finance", "Verified funding", "Finance coordinator", funded,
                          finance["id"] if finance else None,
                          booking["funding_approval"]["kind"] if commitment else finance["status"] if finance else "Pending"))
    if booking["trade_in_required"]:
        gates.append(gate("trade_in", "Approved trade-in and title transfer", "Finance coordinator",
                          bool(trade and trade["status"] == "Title transferred"), trade["id"] if trade else None,
                          trade["status"] if trade else "Pending"))
    for key, (label, owner) in OPERATING_GATES.items():
        all_checks = booking.get("unit_checks", {}).get(unit_id, {}) if booking.get("fleet") else booking.get("checks", {})
        check = all_checks.get(key, {})
        if key == "insurance" and insurance:
            check = insurance_check if check.get("status") != "Waived" else check
        status = check.get("status", "Pending")
        gates.append(gate(key, label, owner, status in {"Complete", "Waived"}, check.get("reference"), status))
    for entry in gates:
        route = {
            "allocation": {"type": "stock", "id": stock["id"]} if stock else None,
            "balance": {"type": "deal", "id": booking["deal_id"]},
            "finance": {"type": "dependencies", "id": booking["id"]},
            "trade_in": {"type": "dependencies", "id": booking["id"]},
        }.get(entry["id"], {
            "type": "check", "id": booking["id"], "gate": entry["id"], "unit_id": unit_id,
        } if entry["id"] in OPERATING_GATES and entry["reference"] else None)
        if route:
            entry["source"] = route
    return {
        "booking_id": booking["id"], "ready_to_record_handover": all(item["ready"] for item in gates),
        "gates": gates, "trade_in_credit": format(credit, ".2f"),
        "approved_funding": format(commitment, ".2f"),
        "remaining_balance": format(max(booking["total"].to_decimal() - verified - credit - commitment, 0), ".2f"),
        "handover_acknowledgment": "Recorded during handover",
    }


def confirm_mutable_booking(booking):
    if booking["status"] not in BOOKING_OPEN:
        raise HTTPException(409, "This action requires an active confirmed booking.")


@router.get("/bookings/{booking_id}/readiness")
async def get_readiness(booking_id: str, request: Request, unit_id: Text | None = None):
    db = request.app.state.db
    booking = await load(db.bookings, booking_id)
    return readiness_view(await readiness(db, booking, unit_id=unit_id))


@router.get("/bookings/{booking_id}/checks/{gate}")
async def get_check(booking_id: str, gate: Literal["inspection", "registration", "insurance"],
                    request: Request, unit_id: Text | None = None):
    db = request.app.state.db
    booking = await load(db.bookings, booking_id)
    if gate == "insurance" and not has_permission("finance.read"):
        raise HTTPException(404, "Readiness evidence unavailable.")
    if booking.get("fleet"):
        await current_allocation(db, booking, unit_id)
    checks = booking.get("unit_checks", {}).get(unit_id, {}) if booking.get("fleet") else booking.get("checks", {})
    record = checks.get(gate)
    if gate == "insurance" and (not record or record["status"] != "Waived"):
        policy = await db.insurance_cases.find_one(scoped(booking_id=booking_id, status="Issued"))
        if policy:
            return {"label": OPERATING_GATES[gate][0], "status": policy["status"],
                    "reference": policy["evidence_reference"], "recorded_at": policy["updated_at"] if "updated_at" in policy else policy["created_at"]}
    if not record:
        raise HTTPException(404, "Readiness evidence unavailable.")
    return {"label": OPERATING_GATES[gate][0], "status": record["status"], "reference": record["reference"],
            "recorded_at": record.get("recorded_at"), "reason": record.get("reason"), "recorded_by": record.get("recorded_by")}


@router.put("/bookings/{booking_id}/checks/{gate}")
async def save_check(booking_id: str, gate: Literal["inspection", "registration", "insurance"],
                     data: CheckInput, request: Request, tag: Tag, unit_id: Text | None = None):
    db = request.app.state.db

    async def save(session):
        booking = await load(db.bookings, booking_id, session)
        check_revision(booking, tag)
        confirm_mutable_booking(booking)
        rules, policy_revision = await branch_rules(db, session)
        if data.status == "Waived" and gate not in rules.waivable_delivery_checks:
            raise HTTPException(422, "The branch policy requires completed evidence for this check.")
        allocation = await current_allocation(db, booking, unit_id, session)
        if (gate == "inspection" or booking.get("fleet")) and not allocation:
            raise HTTPException(409, "Select an allocated vehicle before recording this evidence.")
        check = {**data.model_dump(), "recorded_by": current_actor.get(), "recorded_at": now(), "branch_policy_revision": policy_revision}
        if booking.get("fleet"):
            all_checks = booking.get("unit_checks", {})
            changes = {"unit_checks": {**all_checks, unit_id: {**all_checks.get(unit_id, {}), gate: check}}}
        else:
            changes = {"checks": {**booking.get("checks", {}), gate: check}}
        updated = await revise(db.bookings, booking, changes, session)
        await event(db, f"delivery.check.{gate}", booking_id, current_actor.get(), session, status=data.status)
        return booking_fields(render_record(updated))

    return await transaction(db, save)


@router.get("/bookings/{booking_id}/dependencies")
async def dependency_summary(booking_id: str, request: Request):
    db = request.app.state.db
    await load(db.bookings, booking_id)
    result = {}
    for field, collection in (("finance", db.finance_cases), ("insurance", db.insurance_cases), ("trade_in", db.trade_ins)):
        case = await collection.find_one(scoped(booking_id=booking_id), sort=[("created_at", -1)])
        result[field] = render_record(case) if case else None
    if result["finance"]:
        result["finance"]["history"] = await state_history(db, "Finance", result["finance"]["id"])
    return result


async def finance_consent(db, customer_id, consent_id, session):
    grant = await db.consents.find_one(scoped(id=consent_id, customer_id=customer_id, purpose="Finance sharing"), session=session)
    if grant:
        latest = await db.consents.find_one(
            scoped(customer_id=customer_id, purpose="Finance sharing", channel=grant["channel"]),
            sort=[("created_at", -1), ("id", -1)], session=session,
        )
        if latest and latest["id"] == grant["id"] and latest["decision"] == "Granted":
            return grant
    raise HTTPException(422, {"message": "Select a current finance-sharing consent for this buyer.",
                              "field_errors": {"consent_reference": "Record or renew finance-sharing consent first."}})


@router.get("/bookings/{booking_id}/finance-consents")
async def finance_consents(booking_id: str, request: Request):
    db = request.app.state.db
    booking = await load(db.bookings, booking_id)
    await load(db.customers, booking["customer_id"])
    cursor = await db.consents.aggregate([
        {"$match": scoped(customer_id=booking["customer_id"], purpose="Finance sharing")},
        {"$sort": {"created_at": -1, "id": -1}},
        {"$group": {"_id": "$channel", "choice": {"$first": "$$ROOT"}}},
        {"$match": {"choice.decision": "Granted"}},
        {"$project": {"_id": 0, "id": "$choice.id", "channel": "$choice.channel", "created_at": "$choice.created_at"}},
    ])
    return [record async for record in cursor]


@router.post("/bookings/{booking_id}/finance", status_code=201)
async def open_finance(booking_id: str, data: FinanceInput, request: Request, tag: Tag):
    db = request.app.state.db

    async def create(session):
        booking = await load(db.bookings, booking_id, session)
        check_revision(booking, tag)
        confirm_mutable_booking(booking)
        if await db.finance_cases.find_one(scoped(booking_id=booking_id), session=session):
            raise HTTPException(409, "A finance case already exists for this booking.")
        customer = await load(db.customers, booking["customer_id"], session)
        await touch_customer(db, customer, session)
        await finance_consent(db, customer["id"], data.consent_reference, session)
        finance = new_record(
            **data.model_dump(exclude={"requested_amount"}), requested_amount=Decimal128(data.requested_amount),
            booking_id=booking_id, customer_id=booking["customer_id"],
            status="Requested", revision=1,
        )
        await db.finance_cases.insert_one(finance, session=session)
        await record_state(db, "Finance", finance["id"], customer["id"], "Requested", session)
        await revise(db.bookings, booking, {"finance_required": True}, session)
        await event(db, "finance.requested", finance["id"], current_actor.get(), session, booking_id=booking_id)
        return render_record(finance)

    return await transaction(db, create)


@router.post("/finance/{case_id}/status")
async def update_finance(case_id: str, data: FinanceUpdate, request: Request, tag: Tag):
    return await change_finance(request.app.state.db, case_id, data, tag=tag)


async def change_finance(db, case_id, data, tag=None, source_time=None):
    async def update(session):
        finance = await load(db.finance_cases, case_id, session)
        if tag:
            check_revision(finance, tag)
        if source_time and finance.get("provider_updated_at") and finance["provider_updated_at"] >= source_time:
            return render_record(finance)
        booking = await load(db.bookings, finance["booking_id"], session)
        confirm_mutable_booking(booking)
        if data.status not in FINANCE_TRANSITIONS[finance["status"]]:
            raise HTTPException(409, "This lender status transition is unavailable.")
        if data.status == "Submitted":
            customer = await load(db.customers, finance["customer_id"], session)
            await touch_customer(db, customer, session)
            await finance_consent(db, finance["customer_id"], data.consent_reference or finance["consent_reference"], session)
        expires_on = data.approval_expiry or (date.fromisoformat(finance["approval_expiry"]) if finance.get("approval_expiry") else None)
        rules, _ = await branch_rules(db, session)
        if data.status in {"Approved", "Disbursed"} and expires_on and expires_on < now().astimezone(rules.zone).date():
            raise HTTPException(409, "The finance approval has expired.")
        values = data.model_dump(mode="json", exclude_none=True, exclude={"consent_reference"})
        if data.status == "Submitted" and data.consent_reference:
            values["consent_reference"] = data.consent_reference
        if source_time:
            values["provider_updated_at"] = source_time
        modified = await revise(db.finance_cases, finance, values, session)
        await record_state(db, "Finance", case_id, finance["customer_id"], data.status, session,
                           evidence=data.evidence_reference, occurred_at=source_time)
        finance_changes = {"funding_approval": None} if booking.get("funding_approval") and data.status != "Approved" else {}
        await revise(db.bookings, booking, finance_changes, session)
        await event(db, f"finance.{data.status.lower()}", case_id, current_actor.get(), session)
        return render_record(modified)

    return await transaction(db, update)


@router.put("/bookings/{booking_id}/insurance")
async def save_insurance(booking_id: str, data: InsuranceInput, request: Request, tag: Tag):
    db = request.app.state.db

    async def save(session):
        booking = await load(db.bookings, booking_id, session)
        check_revision(booking, tag)
        confirm_mutable_booking(booking)
        existing = await db.insurance_cases.find_one(scoped(booking_id=booking_id), session=session)
        changes = data.model_dump(mode="json")
        if existing:
            transitions = {"Quoted": {"Quoted", "Accepted"}, "Accepted": {"Accepted", "Issued"}, "Issued": {"Issued"}}
            if data.status not in transitions[existing["status"]]:
                raise HTTPException(409, "Record customer acceptance before policy issuance.")
            record = await revise(db.insurance_cases, existing, changes, session)
        else:
            if data.status != "Quoted":
                raise HTTPException(409, "Record the insurance quote first.")
            record = new_record(**changes, booking_id=booking_id, customer_id=booking["customer_id"], revision=1)
            await db.insurance_cases.insert_one(record, session=session)
        await revise(db.bookings, booking, {}, session)
        await event(db, f"insurance.{data.status.lower()}", record["id"], current_actor.get(), session, booking_id=booking_id)
        return render_record(record)

    return await transaction(db, save)


@router.post("/bookings/{booking_id}/trade-ins", status_code=201)
async def new_trade_in(booking_id: str, data: TradeInInput, request: Request, tag: Tag):
    db = request.app.state.db

    async def create(session):
        booking = await load(db.bookings, booking_id, session)
        check_revision(booking, tag)
        confirm_mutable_booking(booking)
        previous = await db.trade_ins.find_one(scoped(booking_id=booking_id), sort=[("number", -1)], session=session)
        if previous and previous["status"] == "Title transferred":
            raise HTTPException(409, "Reconcile the completed title transfer before changing its valuation.")
        record = new_record(
            **data.model_dump(mode="json", exclude={"credit"}), credit=Decimal128(data.credit),
            booking_id=booking_id, number=previous["number"] + 1 if previous else 1, revision=1, status="Pending",
        )
        if previous:
            await revise(db.trade_ins, previous, {"status": "Superseded"}, session)
        await db.trade_ins.insert_one(record, session=session)
        await revise(db.bookings, booking, {"trade_in_required": True}, session)
        return render_record(record)

    return await transaction(db, create)


@router.post("/trade-ins/{case_id}/decision")
async def decide_trade_in(case_id: str, data: TradeDecision, request: Request, tag: Tag):
    db = request.app.state.db
    transitions = {"Approve": ("Pending", "Approved"), "Reject": ("Pending", "Rejected"),
                   "Accept": ("Approved", "Accepted"), "Transfer title": ("Accepted", "Title transferred")}

    async def decide(session):
        case = await load(db.trade_ins, case_id, session)
        check_revision(case, tag)
        booking = await load(db.bookings, case["booking_id"], session)
        confirm_mutable_booking(booking)
        before, after = transitions[data.action]
        if case["status"] != before:
            raise HTTPException(409, "This appraisal cannot move to the requested state.")
        updated = await revise(db.trade_ins, case, {
            "status": after, "evidence": {**case.get("evidence", {}), data.action: data.evidence_reference},
        }, session)
        await revise(db.bookings, booking, {}, session)
        await event(db, "trade-in.decision", case_id, current_actor.get(), session, status=after)
        return render_record(updated)

    return await transaction(db, decide)


@router.post("/bookings/{booking_id}/deliveries", status_code=201)
async def record_delivery(booking_id: str, data: DeliveryInput, request: Request, key: Key, tag: Tag):
    db = request.app.state.db

    async def deliver(session):
        booking = await load(db.bookings, booking_id, session)
        check_revision(booking, tag)
        if data.actual_at > now() or data.actual_at < booking["confirmed_at"].replace(microsecond=0):
            raise HTTPException(422, "Handover must be at or after confirmation and no later than now.")
        result = await readiness(db, booking, session, unit_id=data.unit_id)
        if not result["ready_to_record_handover"]:
            raise HTTPException(409, {
                "code": "delivery_blocked", "message": "Complete the pending delivery gates.",
                "gates": [gate for gate in readiness_view(result)["gates"] if not gate["ready"]],
            })
        deal = await load(db.deals, booking["deal_id"], session)
        allocation = await current_allocation(db, booking, data.unit_id, session)
        unit = await load(db.stock, allocation["unit_id"], session)
        record = new_record(
            **data.model_dump(exclude={"unit_id"}), booking_id=booking_id, unit_id=unit["id"], stock_number=unit["stock_number"],
            allocation_id=allocation["id"], customer_id=booking["customer_id"], model=unit["model"],
            quote_id=booking["quote_id"], currency=booking["currency"], total=allocation.get("value", booking["total"]),
        )
        ownership = new_record(
            customer_id=booking["customer_id"], unit_id=unit["id"], stock_number=unit["stock_number"],
            model=unit["model"], delivery_id=record["id"], started_at=data.actual_at, status="Active", revision=1,
        )
        rules, _ = await branch_rules(db, session)
        task = new_record(
            ownership_id=ownership["id"], customer_id=booking["customer_id"], delivery_id=record["id"],
            subject="Post-delivery satisfaction call", owner="Service advisor", status="Open",
            due_on=business_due(data.actual_at, rules.satisfaction_business_days, rules).isoformat(), revision=1, kind="Satisfaction",
        )
        record.update(ownership_id=ownership["id"], task_id=task["id"])
        await db.deliveries.insert_one(record, session=session)
        await db.ownerships.insert_one(ownership, session=session)
        await db.tasks.insert_one(task, session=session)
        await db.allocations.update_one(scoped(id=allocation["id"]), {
            "$set": {"status": "Delivered", "delivery_id": record["id"]},
        }, session=session)
        await revise(db.stock, unit, {"status": "Delivered"}, session)
        if booking.get("fleet"):
            allocated = await booking_allocations(db, booking, session)
            delivered = sum(row["status"] == "Delivered" for row in allocated)
            new_status = "Delivered" if delivered == booking["quantity"] else "Partially delivered"
            changes = {"status": new_status, "delivered_quantity": delivered}
        else:
            changes = {"status": "Delivered", "delivery_id": record["id"]}
        await revise(db.bookings, booking, changes, session)
        # Receipt, reversal and refund writes also touch this deal before committing.
        await revise(db.deals, deal, {}, session)
        await event(db, "delivery.recorded", record["id"], current_actor.get(), session, booking_id=booking_id,
                    changes={"from_status": booking["status"], "to_status": new_status if booking.get("fleet") else "Delivered"})
        return record

    return render_record(await once(db, f"delivery:{booking_id}", key, data, deliver))


@router.post("/deliveries/{delivery_id}/reverse")
async def reverse_delivery(delivery_id: str, data: Reason, request: Request, key: Key):
    db = request.app.state.db

    async def reverse(session):
        delivery = await load(db.deliveries, delivery_id, session)
        booking = await load(db.bookings, delivery["booking_id"], session)
        allocation = await load(db.allocations, delivery["allocation_id"], session)
        if allocation["status"] != "Delivered" or booking["status"] not in {"Delivered", "Partially delivered"}:
            raise HTTPException(409, "This delivery is no longer active.")
        ownership = await load(db.ownerships, delivery["ownership_id"], session)
        if ownership["status"] != "Active":
            raise HTTPException(409, "Review the ownership transfer before reversing this delivery.")
        stock = await load(db.stock, delivery["unit_id"], session)
        record = new_record(delivery_id=delivery_id, booking_id=booking["id"], reason=data.reason)
        await db.delivery_reversals.insert_one(record, session=session)
        await db.allocations.update_one(scoped(id=delivery["allocation_id"]), {"$set": {"status": "Reversed"}}, session=session)
        attributes = {name: allocation[name] for name in ("model", "value", "ordinal") if name in allocation}
        replacement = new_record(booking_id=booking["id"], unit_id=stock["id"], status="Active", **attributes)
        await db.allocations.insert_one(replacement, session=session)
        await revise(db.ownerships, ownership, {"status": "Reversed", "ended_at": now()}, session)
        await db.tasks.update_one(
            scoped(id=delivery["task_id"], status="Open"), {"$set": {"status": "Cancelled"}, "$inc": {"revision": 1}}, session=session,
        )
        await db.retention.update_many(
            scoped(ownership_id=delivery["ownership_id"], status={"$in": ["Proposed", "Queued", "Send failed"]}),
            {"$set": {"status": "Cancelled", "updated_at": now()}}, session=session,
        )
        await db.service_requests.update_many(
            scoped(ownership_id=delivery["ownership_id"], status={"$in": ["Requested", "Confirmed"]}),
            {"$set": {"status": "Cancelled", "state_at": now()}, "$inc": {"revision": 1}}, session=session,
        )
        await revise(db.stock, stock, {"status": "Allocated"}, session)
        if booking.get("fleet"):
            delivered = booking["delivered_quantity"] - 1
            changes = {"status": "Partially delivered" if delivered else "Confirmed", "delivered_quantity": delivered}
        else:
            changes = {"status": "Confirmed", "delivery_id": None, "allocation_id": replacement["id"]}
        await revise(db.bookings, booking, changes, session)
        await event(db, "delivery.reversed", delivery_id, current_actor.get(), session, reversal_id=record["id"])
        return record

    return render_record(await once(db, f"reverse-delivery:{delivery_id}", key, data, reverse))
