import hashlib
import re
from datetime import UTC

from bson import Decimal128
from pymongo.errors import DuplicateKeyError

from ..branch_rules import branch_rules, verify_advisors
from ..catalogue import require_variant
from ..commands import load, touch_customer, transaction
from ..errors import ApplicationError
from ..models.sales import (
    Contact,
    CustomerChoice,
    Enquiry,
    EnquiryUpdate,
    Status,
    normalize_phone,
)
from ..policy import (
    advisor_scope,
    has_permission,
    shared_customer,
    shared_grants,
    verify_assignment,
    visible_query,
)
from ..views.sales import customer_view, enquiry_view
from ..worklist_search import searchable
from ..workspace import (
    PILOT_ADVISOR,
    Text,
    current_actor,
    new_record,
    public,
    scoped,
)


def contact_keys(contact):
    keys = {}
    if contact.get("phone"):
        keys["phone_key"] = normalize_phone(contact["phone"])
    if contact.get("email"):
        keys["email_key"] = contact["email"].casefold()
    return keys


async def customer_matches(db, keys, session=None):
    return db.customers.find(
        await visible_query(db.customers, session, **{"$or": [{field: value} for field, value in keys.items()]}),
        session=session,
    ).sort([("name", 1), ("id", 1)])


async def resolve_customer(db, contact, choice, session):
    keys = contact_keys(contact)
    if not keys:
        raise ApplicationError(422, "The enquiry needs a reachable contact.")
    if choice.customer_id:
        customer = await db.customers.find_one(await visible_query(db.customers, session, id=choice.customer_id), session=session)
        if not customer:
            customer = await shared_customer(db, choice.customer_id, session)
        if not customer:
            raise ApplicationError(404, "Customer unavailable.")
        if not any(customer.get(key) == value for key, value in keys.items()):
            raise ApplicationError(422, "Select a customer matching this phone or email.")
        await touch_customer(db, customer, session)
        return customer["id"]

    # Serialize creation for overlapping contact methods before looking for existing people.
    for key, value in sorted(keys.items()):
        guard = hashlib.sha256(f"{key}:{value}".encode()).hexdigest()
        await db.contact_guards.update_one(
            scoped(id=guard), {"$inc": {"version": 1}}, upsert=True, session=session,
        )
    if not choice.separate_customer and await (await customer_matches(db, keys, session)).limit(1).to_list():
        raise ApplicationError(409, "Review customer matches or confirm this is a separate person.")
    record = new_record(name=contact["name"], phone=contact.get("phone"), email=contact.get("email"),
                        preferred_language=contact.get("preferred_language"), **keys)
    record = searchable("customers", record)
    await db.customers.insert_one(record, session=session)
    return record["id"]


def fingerprint(data):
    return hashlib.sha256(data.model_dump_json().encode()).hexdigest()


async def list_customers(db, q: Text | None = None, after: Text | None = None):
    filters = {}
    if q:
        filters["name"] = {"$regex": re.escape(q), "$options": "i"}
    if after:
        filters["id"] = {"$gt": after}
    collection = db.customers
    cursor = collection.find(await visible_query(collection, **filters)).sort("id", 1).limit(100)
    return [customer_view(record) async for record in cursor]


async def find_customers(db, data: Contact):
    keys = contact_keys(data.model_dump())
    cursor = (await customer_matches(db, keys)).limit(100)
    matches = {record["id"]: customer_view(record) async for record in cursor}
    for grant in await shared_grants(db):
        if len(matches) >= 100:
            break
        record = await db.customers.find_one({
            "organization_id": grant["organization_id"], "branch_id": grant["branch_id"],
            "id": grant["customer_id"], "privacy_status": {"$nin": ["Archived", "Erased"]}, "$or": [{field: value} for field, value in keys.items()],
        })
        if record:
            matches.setdefault(record["id"], customer_view(record))
    return list(matches.values())


async def customer_history(db, customer_id: str):
    customer = await db.customers.find_one(await visible_query(db.customers, id=customer_id))
    shared = await shared_customer(db, customer_id)
    if not customer and not shared:
        raise ApplicationError(404, "Customer unavailable.")
    customer = customer or shared
    cursor = db.enquiries.find(await visible_query(db.enquiries, customer_id=customer_id)).sort([("created_at", -1), ("id", -1)]).limit(100)
    owned = db.ownerships.find(await visible_query(db.ownerships, customer_id=customer_id)).sort("started_at", -1).limit(100)
    rules, _ = await branch_rules(db)
    enquiries = [enquiry_view(record, rules) async for record in cursor]
    vehicles = [public(record) async for record in owned]
    local_ids = [enquiry["id"] for enquiry in enquiries]
    drive_cursor = db.drives.find(await visible_query(db.drives, enquiry_id={"$in": local_ids})).sort("start", -1).limit(30)
    drives = [{
        "id": drive["id"], "model": drive["model"], "status": drive["status"], "start": drive["start"],
        "feedback": drive.get("outcome", {}).get("feedback"),
    } async for drive in drive_cursor]
    deal_cursor = db.deals.find(await visible_query(db.deals, customer_id=customer_id), {"id": 1})
    deal_ids = [row["id"] async for row in deal_cursor]
    quote_cursor = db.quotes.find(await visible_query(db.quotes, deal_id={"$in": deal_ids}, status="Accepted"))
    accepted_offers = [{
        "id": quote["id"], "model": quote["model"], "number": quote["number"], "accepted_at": quote.get("accept_at"),
        "total": format(quote["total"].to_decimal(), ".2f"), "currency": quote["currency"],
    } async for quote in quote_cursor.sort("created_at", -1).limit(30)]
    service = []
    if has_permission("service.read"):
        requests = db.service_requests.find(await visible_query(db.service_requests, customer_id=customer_id))
        service = [{
            "id": row["id"], "model": row["model"], "state_at": row["state_at"], "status": row["status"],
        } async for row in requests.sort("state_at", -1).limit(30)]
    if shared:
        source = {"organization_id": shared["organization_id"], "branch_id": shared["branch_id"], "customer_id": customer_id}
        history = db.enquiries.find(source).sort("created_at", -1).limit(100)
        enquiries += [{
            "id": row["id"], "model": row["model"], "source": row["source"], "status": row["status"],
            "originating_branch": shared["branch_id"],
        } async for row in history]
        ownerships = db.ownerships.find(source).sort("started_at", -1).limit(100)
        vehicles += [{
            "id": row["id"], "model": row["model"], "stock_number": row["stock_number"],
            "status": row["status"], "originating_branch": shared["branch_id"],
        } async for row in ownerships]
    return {"customer": customer_view(customer), "enquiries": enquiries, "vehicles": vehicles,
            "drives": drives, "accepted_offers": accepted_offers, "service": service}


async def create_enquiry(db, data: Enquiry):
    record = await capture_enquiry(db, data)
    rules, _ = await branch_rules(db)
    return enquiry_view(record, rules)


async def capture_enquiry(db, data, *, received_at=None, historical_import=False):
    values = data.model_dump(exclude={"customer_id", "separate_customer"}, exclude_none=True)
    values["owner"] = data.owner
    if "owner" in data.model_fields_set:
        verify_assignment(data.owner)
    for key in ("budget_min", "budget_max"):
        if key in values:
            values[key] = Decimal128(values[key])
    source_filter = {"source": data.source, "source_reference": data.source_reference}
    payload = fingerprint(data)
    if received_at is not None:
        received_at = received_at.astimezone(UTC)
        payload = hashlib.sha256((payload + received_at.isoformat()).encode()).hexdigest()
        values["received_at"] = received_at
        if historical_import:
            values["historical_import"] = True

    async def replay(session=None):
        if data.source_reference:
            record = await db.enquiries.find_one(await visible_query(db.enquiries, session, **source_filter), session=session)
            if record:
                if record.get("source_payload") != payload:
                    raise ApplicationError(409, "This source reference already belongs to a different intake request.")
                return record

    async def capture(session):
        existing = await replay(session)
        if existing:
            return existing
        await require_variant(db, data.model, session, active=True)
        assigned = data.owner
        if "owner" in data.model_fields_set and assigned:
            await verify_advisors(db, [assigned], session)
        if "owner" not in data.model_fields_set:
            rules, _ = await branch_rules(db, session)
            if advisor_scope():
                assigned = advisor_scope()
                await verify_advisors(db, [assigned], session)
            elif rules.intake_assignment == "Team queue":
                assigned = None
            elif rules.intake_assignment == "Rotation":
                sequence = await db.intake_counters.find_one_and_update(
                    scoped(id="rotation"), {"$inc": {"position": 1}}, upsert=True, return_document=True, session=session,
                )
                assigned = rules.rotation_advisors[(sequence["position"] - 1) % len(rules.rotation_advisors)]
            else:
                assigned = next(iter(rules.advisors), None)
        customer_id = await resolve_customer(db, values, data, session)
        if data.fleet_account_id and not await db.fleet_contacts.find_one(
            scoped(account_id=data.fleet_account_id, customer_id=customer_id), session=session,
        ):
            raise ApplicationError(422, "Link a contact from the selected fleet account.")
        record = new_record(**(values | {"owner": assigned}), customer_id=customer_id, status="New", note="", revision=1)
        if data.source_reference:
            record["source_payload"] = payload
        record = searchable("enquiries", record)
        await db.enquiries.insert_one(record, session=session)
        return record

    async with db.client.start_session() as session:
        try:
            record = await session.with_transaction(capture)
        except DuplicateKeyError:
            # An upsert can race when two transactions first use a contact or source key.
            try:
                record = await replay() or await session.with_transaction(capture)
            except DuplicateKeyError as exc:
                raise ApplicationError(409, "That intake reference is unavailable for this enquiry.") from exc
    return record


async def get_enquiry(db, enquiry_id: str):
    collection = db.enquiries
    record = await collection.find_one(await visible_query(collection, id=enquiry_id))
    if not record:
        raise ApplicationError(404, "Enquiry unavailable.")
    rules, _ = await branch_rules(db)
    return enquiry_view(record, rules)


async def convert_enquiry(db, enquiry_id: str, data: CustomerChoice, if_match: str, idempotency_key: str):
    payload = fingerprint(data)

    async def convert(session):
        enquiry = await db.enquiries.find_one(await visible_query(db.enquiries, session, id=enquiry_id), session=session)
        if not enquiry:
            raise ApplicationError(404, "Enquiry unavailable.")
        replay = await db.conversion_requests.find_one(scoped(id=idempotency_key), session=session)
        if replay:
            if replay["result"]["enquiry_id"] != enquiry_id or replay["payload"] != payload:
                raise ApplicationError(409, "This idempotency key already belongs to a different conversion.")
            return replay["result"]
        if enquiry["status"] == "Converted":
            if enquiry["conversion_payload"] != payload:
                raise ApplicationError(409, "This enquiry has already been converted with a different customer decision.")
            result = enquiry["conversion_result"]
            await db.conversion_requests.insert_one(
                scoped(id=idempotency_key, payload=payload, result=result), session=session,
            )
            return result
        if f'"{enquiry["revision"]}"' != if_match:
            raise ApplicationError(412, "This enquiry changed. Refresh and review it before converting.")
        if enquiry["status"] != "Qualified" or not enquiry.get("note") or not enquiry.get("model"):
            raise ApplicationError(409, "Qualify the enquiry before converting it.")
        # Qualified records from the first release belong to the pilot advisor.
        owner = enquiry.get("owner", PILOT_ADVISOR)
        if not owner:
            raise ApplicationError(409, "Assign an advisor before converting the enquiry.")
        customer_id = enquiry.get("customer_id")
        if customer_id and (data.separate_customer or data.customer_id not in (None, customer_id)):
            raise ApplicationError(409, "The enquiry already has a linked customer.")
        if not customer_id:
            customer_id = await resolve_customer(db, enquiry, data, session)
        deal = new_record(
            enquiry_id=enquiry_id, customer_id=customer_id, owner=owner,
            model=enquiry["model"], status="Open", revision=1,
            customer_type="Fleet" if enquiry.get("fleet_account_id") else "Retail",
            fleet_account_id=enquiry.get("fleet_account_id"),
        )
        result = {"enquiry_id": enquiry_id, "customer_id": customer_id, "deal_id": deal["id"]}
        await db.enquiries.update_one(
            scoped(id=enquiry_id),
            {"$set": {
                "status": "Converted", "owner": owner, "customer_id": customer_id, "deal_id": deal["id"],
                "conversion_payload": payload, "conversion_result": result,
            }, "$inc": {"revision": 1}},
            session=session,
        )
        deal = searchable("deals", deal)
        await db.deals.insert_one(deal, session=session)
        await db.conversion_requests.insert_one(
            scoped(id=idempotency_key, payload=payload, result=result), session=session,
        )
        event = {"event": "enquiry.converted", **result}
        await db.audit_events.insert_one(new_record(**event, actor=current_actor.get()), session=session)
        await db.outbox.insert_one(new_record(**event, status="Pending"), session=session)
        return result

    async with db.client.start_session() as session:
        try:
            return await session.with_transaction(convert)
        except DuplicateKeyError:
            return await session.with_transaction(convert)


async def workspace(db):
    return {
        "active_enquiries": await db.enquiries.count_documents(await visible_query(db.enquiries, status={"$nin": ["Lost", "Converted", "Transferred"]})),
        "qualified_enquiries": await db.enquiries.count_documents(await visible_query(db.enquiries, status="Qualified")),
        "scheduled_drives": await db.drives.count_documents(await visible_query(db.drives, status="Scheduled")),
    }

async def enquiries(db, status: Status | None = None, limit: int = 50):
    collection = db.enquiries
    where = await visible_query(collection, **({"status": status} if status else {}))
    cursor = collection.find(where).sort([("created_at", -1), ("id", -1)]).limit(limit)
    rules, _ = await branch_rules(db)
    return [enquiry_view(record, rules) async for record in cursor]

async def update_enquiry(db, enquiry_id: str, data: EnquiryUpdate):
    if data.status in {"Qualified", "Lost"} and not data.note:
        raise ApplicationError(422, "Add a qualification note or loss reason.")
    collection = db.enquiries
    eligible = {"id": enquiry_id, "revision": data.revision, "status": {"$nin": ["Converted", "Transferred"]}}
    if data.status == "Qualified":
        # Older enquiries omitted the owner and belong to the pilot advisor.
        eligible["$or"] = [{"owner": {"$exists": False}}, {"owner": {"$type": "string"}}]
    async def change(session):
        visible = await visible_query(collection, session, **eligible)
        existing = await collection.find_one(visible, {"customer_id": 1}, session=session)
        if not existing:
            return None
        if existing.get("customer_id"):
            customer = await load(db.customers, existing["customer_id"], session)
            await touch_customer(db, customer, session)
        return await collection.find_one_and_update(
            visible, {"$set": {"status": data.status, "note": data.note}, "$inc": {"revision": 1}},
            return_document=True, session=session,
        )
    record = await transaction(db, change)
    if record:
        rules, _ = await branch_rules(db)
        return enquiry_view(record, rules)
    existing = await collection.find_one(await visible_query(collection, id=enquiry_id))
    if not existing:
        raise ApplicationError(404, "Enquiry unavailable.")
    if data.status == "Qualified" and "owner" in existing and not existing["owner"] and existing["revision"] == data.revision:
        raise ApplicationError(422, "Assign an advisor before qualifying this enquiry.")
    raise ApplicationError(409, "This enquiry changed. Refresh and review the latest revision.")
