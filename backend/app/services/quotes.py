from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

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
from ..inventory import priced_variant
from ..models.commercial import (
    CURRENCY,
    Evidence,
    QuoteInput,
)
from ..policy import visible_query
from ..views.commercial import quote_view
from ..workspace import Text, current_actor, new_record, scoped


async def list_deals(db, after: Text | None = None):
    filters = {"id": {"$gt": after}} if after else {}
    cursor = db.deals.find(await visible_query(db.deals, **filters)).sort("id", 1).limit(100)
    return [render_record(row) async for row in cursor]


async def deal_details(db, deal_id: str):
    deal = await load(db.deals, deal_id)
    customer = await load(db.customers, deal["customer_id"])
    rules, _ = await branch_rules(db)
    policy = rules.model_dump(mode="json")
    return {**render_record(deal), "customer_name": customer["name"], "quote_timezone": rules.timezone,
            "quote_validity_days": min(7, rules.max_quote_valid_days),
            "quote_charges": {field: policy[field] for field in
                              ("registration_rate_percent", "tax_rate_percent", "quote_charge_reference")}}


async def list_quotes(db, deal_id: str):
    await load(db.deals, deal_id)
    cursor = db.quotes.find(await visible_query(db.quotes, deal_id=deal_id)).sort("number", -1).limit(100)
    return [quote_view(row) async for row in cursor]


async def create_quote(db, deal_id: str, data: QuoteInput, tag: str):
    async def create(session):
        rules, policy_revision = await branch_rules(db, session)
        local_date = now().astimezone(rules.zone).date()
        if not local_date <= data.valid_until <= local_date + timedelta(days=rules.max_quote_valid_days):
            raise ApplicationError(422, "The validity date is outside the branch’s quote policy.")
        deal = await load(db.deals, deal_id, session)
        check_revision(deal, tag)
        fleet = deal.get("customer_type") == "Fleet"
        demand = deal.get("fleet_demand") if fleet else [{"model": deal["model"], "quantity": 1}]
        if not demand:
            raise ApplicationError(422, "Record the requested vehicle quantities before preparing a fleet quote.")
        offer_lines = []
        amounts = []
        for line in demand:
            model, quantity = line["model"], line["quantity"]
            spec, price_revision, _ = await priced_variant(db, model, local_date, session)
            price = Decimal(spec["price"])
            offer_lines.append({
                "model": model, "quantity": quantity, "price_revision": price_revision,
                "specification": spec, "unit_price": Decimal128(price),
            })
            amounts.append((model if fleet else "Vehicle", price * quantity, False, quantity))
        vehicle_subtotal = sum((item[1] for item in amounts), Decimal(0))
        registration = data.registration or Decimal(0)
        configured_registration = rules.registration_rate_percent
        if configured_registration is not None:
            registration = quote_charge(vehicle_subtotal, configured_registration)
            if data.registration is not None and data.registration != registration:
                raise ApplicationError(422, "Registration is calculated from the approved branch charge policy.")
        if rules.tax_rate_percent is not None:
            amounts.append(("Vehicle tax", quote_charge(vehicle_subtotal, rules.tax_rate_percent), False, 1))
        amounts += [
            ("Registration", registration, True, 1), ("Insurance", data.insurance, True, 1),
            ("Accessories", data.accessories, False, 1), ("Discount", -data.discount, False, 1),
        ]
        total = sum((item[1] for item in amounts), Decimal(0))
        if total < 0:
            raise ApplicationError(422, "The discount exceeds the quote total.")
        number = deal.get("quote_number", 0) + 1
        previous = await db.quotes.find_one(scoped(id=deal["latest_quote_id"], deal_id=deal_id),
                                            {"number": 1, "total": 1, "discount": 1}, session=session) if deal.get("latest_quote_id") else None
        quote = new_record(
            deal_id=deal_id, customer_id=deal["customer_id"], model=deal["model"],
            specification=offer_lines[0]["specification"], price_revision=offer_lines[0]["price_revision"],
            fleet=fleet, vehicle_lines=offer_lines, currency=CURRENCY, branch_policy_revision=policy_revision,
            quote_timezone=rules.timezone,
            quantity=sum(line["quantity"] for line in offer_lines),
            number=number, status="Draft", revision=1, valid_until=data.valid_until.isoformat(),
            lines=[{"description": name, "amount": Decimal128(value), "estimated": estimated, "quantity": quantity}
                   for name, value, estimated, quantity in amounts],
            total=Decimal128(total), discount=Decimal128(data.discount), prepared_by=current_actor.get(),
            previous_quote_id=deal.get("latest_quote_id"),
        )
        if previous:
            quote["prior_offer"] = {key: previous[key] for key in ("number", "total", "discount")}
        if configured_registration is not None or rules.tax_rate_percent is not None:
            quote["charge_policy"] = {
                "reference": rules.quote_charge_reference, "vehicle_subtotal": Decimal128(vehicle_subtotal),
                "registration_rate_percent": str(configured_registration) if configured_registration is not None else None,
                "tax_rate_percent": str(rules.tax_rate_percent) if rules.tax_rate_percent is not None else None,
            }
        await db.quotes.insert_one(quote, session=session)
        await revise(db.deals, deal, {"quote_number": number, "latest_quote_id": quote["id"]}, session)
        return quote_view(quote)

    return await transaction(db, create)


def quote_charge(subtotal, rate):
    return (subtotal * rate / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def get_quote(db, quote_id: str):
    quote = await load(db.quotes, quote_id)
    return quote_view(quote)


async def transition_quote(db, quote_id: str, action: Literal['submit', 'approve', 'reject', 'issue', 'accept'], data: Evidence, tag: str):
    transitions = {
        "submit": ({"Draft"}, "Pending approval"),
        "approve": ({"Pending approval"}, "Approved"),
        "reject": ({"Pending approval"}, "Rejected"),
        "issue": ({"Draft", "Approved"}, "Issued"),
        "accept": ({"Issued"}, "Accepted"),
    }

    async def transition(session):
        quote = await load(db.quotes, quote_id, session)
        check_revision(quote, tag)
        deal = await load(db.deals, quote["deal_id"], session)
        if deal.get("latest_quote_id") != quote_id:
            raise ApplicationError(409, "Use the latest quote revision.")
        allowed, status = transitions[action]
        if quote_view(quote)["status"] not in allowed:
            raise ApplicationError(409, f"This quote cannot move to {status.lower()} from its current state.")
        rules, policy_revision = await branch_rules(db, session)
        if action == "issue" and quote["status"] == "Draft" and quote["discount"].to_decimal() > rules.advisor_discount_limit:
            raise ApplicationError(409, "This discount requires manager approval before issue.")
        actor = current_actor.get()
        if (rules.separate_quote_approver and action in {"approve", "reject"} and actor != "local-development"
                and actor in {quote.get("submit_by"), quote.get("prepared_by")}):
            raise ApplicationError(403, "A different authorized reviewer must decide this approval.")
        if (action == "approve" and rules.reviewer_discount_limit is not None
                and quote["discount"].to_decimal() > rules.reviewer_discount_limit):
            raise ApplicationError(409, "The proposed discount exceeds the branch reviewer limit.")
        changes = {"status": status, f"{action}_evidence": data.reference, f"{action}_at": now(), f"{action}_by": actor, f"{action}_policy_revision": policy_revision}
        if action == "issue":
            await db.quotes.update_many(
                scoped(deal_id=deal["id"], status={"$in": ["Issued", "Draft", "Pending approval", "Approved"]},
                       id={"$ne": quote_id}),
                {"$set": {"status": "Superseded", "superseded_by": quote_id}, "$inc": {"revision": 1}},
                session=session,
            )
        updated = await revise(db.quotes, quote, changes, session)
        # Serialize quote transitions with creation of another revision.
        await revise(db.deals, deal, {}, session)
        await event(db, f"quote.{action}", quote_id, current_actor.get(), session, quote_number=quote["number"],
                    changes={"from_status": quote["status"], "to_status": status})
        return quote_view(updated)

    return await transaction(db, transition)


async def quote_document(db, quote_id: str):
    quote = await load(db.quotes, quote_id)
    if not quote.get("issue_at"):
        raise ApplicationError(409, "Issue the quote before downloading the offer.")
    view = quote_view(quote)
    customer = await load(db.customers, quote["customer_id"])
    return view, customer
