from decimal import Decimal

from bson import Decimal128

from ..branch_rules import branch_rules
from ..commands import (
    check_revision,
    event,
    load,
    now,
    render_record,
    revise,
    transaction,
)
from ..errors import ApplicationError
from ..models.commercial import BOOKING_OPEN
from ..policy import booking_fields
from ..workspace import current_actor, scoped

ZERO = Decimal(0)


def funding_credit(booking, finance, rules):
    approval = booking.get("funding_approval")
    today = now().astimezone(rules.zone).date().isoformat()
    if (not approval or not finance or finance["status"] != "Approved"
            or approval["finance_id"] != finance["id"] or approval["valid_until"] < today
            or approval["kind"] not in rules.allowed_funding_arrangements):
        return ZERO
    if finance.get("approval_expiry") and finance["approval_expiry"] < today:
        return ZERO
    return approval["amount"].to_decimal()


async def approve_funding(db, booking_id, data, tag):
    async def approve(session):
        booking = await load(db.bookings, booking_id, session)
        check_revision(booking, tag)
        rules, revision = await branch_rules(db, session)
        if booking["status"] not in BOOKING_OPEN or not booking.get("finance_required"):
            raise ApplicationError(409, "Choose an active booking with a finance dependency.")
        if data.kind not in rules.allowed_funding_arrangements:
            raise ApplicationError(409, "The branch policy does not permit that funding arrangement.")
        finance = await db.finance_cases.find_one(scoped(booking_id=booking_id, status="Approved"), session=session)
        if not finance:
            raise ApplicationError(409, "Record lender approval before approving a funding arrangement.")
        valid_until = data.valid_until.isoformat()
        if valid_until < now().astimezone(rules.zone).date().isoformat() or (
            finance.get("approval_expiry") and valid_until > finance["approval_expiry"]
        ):
            raise ApplicationError(422, {"message": "Choose a validity date within the lender approval.",
                                         "field_errors": {"valid_until": "Use the lender approval period."}})
        if data.amount > min(booking["total"].to_decimal(), finance["requested_amount"].to_decimal()):
            raise ApplicationError(422, {"message": "Funding exceeds the approved booking or lender amount.",
                                         "field_errors": {"amount": "Reduce the amount to the approved limit."}})
        approval = {"kind": data.kind, "amount": Decimal128(data.amount), "valid_until": valid_until,
                    "reference": data.reference, "approved_by": current_actor.get(), "approved_at": now(),
                    "finance_id": finance["id"], "branch_policy_revision": revision}
        updated = await revise(db.bookings, booking, {"funding_approval": approval}, session)
        await event(db, "funding.approved", booking_id, current_actor.get(), session, status=data.kind)
        return booking_fields(render_record(updated))

    return await transaction(db, approve)
