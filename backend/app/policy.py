from contextvars import ContextVar

from fastapi import HTTPException

from .workspace import scoped

membership = ContextVar("fieldwork_membership", default=None)

DEAL_CHILDREN = {"bookings", "quotes", "receipts", "deposit_waivers", "refunds"}
BOOKING_CHILDREN = {"finance_cases", "insurance_cases", "trade_ins", "deliveries"}


def has_permission(permission):
    grant = membership.get()
    return grant is None or permission in grant["permissions"]


def advisor_scope():
    grant = membership.get()
    if grant and grant.get("record_scope") == "Assigned":
        return grant.get("advisor")
    return None


async def ids(collection, query, key, session=None):
    return await collection.distinct(key, query, session=session)


async def ownership_filter(db, name, session=None):
    advisor = advisor_scope()
    if not advisor:
        return {}
    if name in {"enquiries", "deals"}:
        return {"owner": advisor}
    if name in {"customers", "activities", "drives", "drive_events", "consents", "fleet_contacts", "fleet_accounts",
                "ownerships", "service_requests", "retention", "tasks"}:
        customer = name not in {"activities", "drives", "drive_events"}
        key = "customer_id" if customer else "id"
        visible = await ids(db.enquiries, scoped(owner=advisor), key, session)
        if name == "fleet_accounts":
            visible = await ids(db.fleet_contacts, scoped(customer_id={"$in": visible}), "account_id", session)
        if name == "drives":
            return {"$or": [{"advisor": advisor}, {"additional_advisors": advisor}, {"enquiry_id": {"$in": visible}}]}
        if name == "activities":
            customers = await ids(db.enquiries, scoped(owner=advisor), "customer_id", session)
            return {"$or": [
                {"enquiry_id": {"$in": visible}},
                {"kind": {"$in": ["Customer note", "Customer follow-up"]}, "customer_id": {"$in": customers}},
            ]}
        return {("id" if name in {"customers", "fleet_accounts"} else "customer_id" if customer else "enquiry_id"): {"$in": visible}}
    if name in DEAL_CHILDREN | BOOKING_CHILDREN:
        deals = await ids(db.deals, scoped(owner=advisor), "id", session)
        if name in DEAL_CHILDREN:
            return {"deal_id": {"$in": deals}}
        bookings = await ids(db.bookings, scoped(deal_id={"$in": deals}), "id", session)
        return {"booking_id": {"$in": bookings}}
    return {}


async def visible_query(collection, session=None, **fields):
    policy = await ownership_filter(collection.database, collection.name, session)
    checks = [policy] if policy else []
    if collection.name == "customers":
        checks.append({"privacy_status": {"$nin": ["Archived", "Erased"]}})
    return scoped(**fields, **({"$and": checks} if checks else {}))


def verify_assignment(owner):
    if advisor_scope() and owner != advisor_scope():
        raise HTTPException(403, "Assign this enquiry to your own worklist or ask a branch manager.")


def booking_fields(record):
    view = dict(record)
    if not has_permission("payments.read"):
        for field in ("verified_deposit_at_confirmation", "verified_balance", "remaining_balance", "waiver_id",
                      "refund", "cancellation_approval"):
            view.pop(field, None)
    if not has_permission("finance.read"):
        view.pop("funding_approval", None)
        if "checks" in view:
            view["checks"] = {key: value for key, value in view["checks"].items() if key != "insurance"}
        if "unit_checks" in view:
            view["unit_checks"] = {
                unit: {key: value for key, value in checks.items() if key != "insurance"}
                for unit, checks in view["unit_checks"].items()
            }
    return view


async def shared_grants(db, customer_id=None, session=None):
    branch = scoped()["branch_id"]
    lookup = {"organization_id": scoped()["organization_id"], "destination": branch, "status": "Active"}
    if advisor_scope():
        lookup["destination_advisor"] = advisor_scope()
    if customer_id:
        lookup["customer_id"] = customer_id
    return await db.customer_shares.find(lookup, session=session).sort("id", 1).limit(100).to_list()


async def shared_customer(db, customer_id, session=None):
    for grant in await shared_grants(db, customer_id, session):
        record = await db.customers.find_one({
            "organization_id": grant["organization_id"], "branch_id": grant["branch_id"], "id": customer_id,
            "privacy_status": {"$nin": ["Archived", "Erased"]},
        }, session=session)
        if record:
            return record
    return None
