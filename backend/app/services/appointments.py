from datetime import UTC, datetime, timedelta

from pymongo.errors import DuplicateKeyError

from ..branch_rules import branch_rules
from ..catalogue import demo_variants, find_variant
from ..commands import load, touch_customer, transaction
from ..errors import ApplicationError
from ..models.appointments import (
    ACTIVE,
    LOCATION,
    SLOT,
    Drive,
    DriveStatus,
    Outcome,
    Reschedule,
    SafetyCheck,
)
from ..policy import visible_query
from ..reminders import queue_drive_reminder
from ..views.appointments import drive_view
from ..worklist_search import search_fields, searchable
from ..workspace import (
    MODELS,
    current_actor,
    new_record,
    public,
    scoped,
)


def resources(advisors, demonstrators):
    return [f"advisor:{advisor}" for advisor in advisors] + [f"demonstrator:{unit}" for unit in demonstrators]


async def appointment_resources(db, data, enquiry, rules, original=None, session=None):
    original = original or {}
    attendees = data.attendee_count or original.get("attendee_count", 1)
    extra = data.additional_advisors if data.additional_advisors is not None else original.get("additional_advisors", [])
    demonstrators = data.demonstrator_ids if data.demonstrator_ids is not None else original.get("demonstrator_ids")
    if not demonstrators:
        if original.get("demonstrator"):
            demonstrators = [original["demonstrator"]]
        else:
            variant = await find_variant(db, enquiry["model"], session)
            if variant and not variant["revision"]:
                demonstrators = [MODELS[enquiry["model"]]]
            else:
                stock = await db.stock.find_one(
                    scoped(model=enquiry["model"], purpose="Demonstrator", status="Available"),
                    sort=[("stock_number", 1)], session=session,
                )
                if not stock:
                    raise ApplicationError(409, "Add an available demonstrator for this variant or select one explicitly.")
                demonstrators = [stock["stock_number"]]
    if not enquiry.get("fleet_account_id") and (attendees > 1 or extra or len(demonstrators) > 1):
        raise ApplicationError(422, "Multiple attendees or resources require a fleet enquiry.")
    if not {data.advisor, *extra} <= set(rules.advisors):
        raise ApplicationError(422, "Choose advisors from the active roster for this branch.")
    if len(set(extra)) != len(extra) or data.advisor in extra or len(set(demonstrators)) != len(demonstrators):
        raise ApplicationError(422, "Select each advisor and demonstrator once.")
    for demonstrator in demonstrators:
        stock = await db.stock.find_one(scoped(stock_number=demonstrator), session=session)
        if stock and stock["purpose"] == "Demonstrator" and stock["status"] == "Available":
            continue
        if stock or demonstrator not in {MODELS[model] for model in demo_variants()}:
            raise ApplicationError(409, "A selected demonstrator is unavailable.")
    return {
        "attendee_count": attendees, "additional_advisors": extra, "demonstrator_ids": demonstrators,
        "demonstrator": demonstrators[0], "resource_keys": resources([data.advisor, *extra], demonstrators),
    }


def appointment_time(data, rules):
    zone = rules.zone
    if data.local_start:
        local = data.local_start
        candidates = {
            aware for fold in (0, 1)
            if (aware := local.replace(tzinfo=zone, fold=fold).astimezone(UTC)).astimezone(zone).replace(tzinfo=None) == local
        }
        if len(candidates) != 1:
            raise ApplicationError(422, "Choose a different time because the branch clock changes at that time.")
        instant = candidates.pop()
    else:
        instant = data.start.astimezone(UTC)
    if instant <= datetime.now(UTC) or not inside_hours(instant, rules):
        raise ApplicationError(422, {
            "message": "Choose a future half-hour slot within the branch appointment hours.",
            "field_errors": {"start": "Choose a future half-hour slot during branch hours."},
        })
    return instant


def inside_hours(instant, rules):
    local = instant.astimezone(rules.zone)
    end = (instant + SLOT).astimezone(rules.zone)
    return (local.minute in (0, 30) and not local.second and not local.microsecond
            and rules.opens_at <= local.time() < end.time() <= rules.closes_at)


def appointment_location(value, rules, previous=None):
    location = value or previous or rules.drive_locations[0]
    if location not in rules.drive_locations and location != previous:
        raise ApplicationError(422, "Choose a test-drive location configured for this branch.")
    return location


async def slot_options(db, keys, start, rules):
    end = start + timedelta(days=7)
    occupied = {
        row["start"] async for row in db.drives.find(
            scoped(status={"$in": ACTIVE}, start={"$gt": start, "$lt": end + SLOT}, resource_keys={"$in": keys}),
            {"start": 1},
        )
    }
    available = []
    now = datetime.now(UTC)
    slot = start + SLOT
    while slot < end and len(available) < 3:
        if slot > now and inside_hours(slot, rules) and all(abs(slot - used) >= SLOT for used in occupied):
            available.append(slot.isoformat())
        slot += SLOT
    return available


async def ensure_available(db, keys, start, session, exclude=None):
    filters = {"id": {"$ne": exclude}} if exclude else {}
    if await db.drives.find_one(scoped(
        **filters, status={"$in": ACTIVE}, resource_keys={"$in": keys},
        start={"$gt": start - SLOT, "$lt": start + SLOT},
    ), {"_id": 1}, session=session):
        raise DuplicateKeyError("Appointment resources are reserved.")


async def list_drives(db, status: DriveStatus | None = None):
    filters = {"status": status} if status else {}
    collection = db.drives
    cursor = collection.find(await visible_query(collection, **filters)).sort([("start", -1), ("id", -1)]).limit(100)
    return [drive_view(record) async for record in cursor]


async def schedule_drive(db, data: Drive):
    unavailable = {}

    async def reserve(session):
        deal = await load(db.deals, data.deal_id, session) if data.deal_id else None
        current = await load(db.enquiries, deal["enquiry_id"] if deal else data.enquiry_id, session)
        if current["status"] in {"Lost", "Transferred"}:
            raise ApplicationError(409, "Reopen this enquiry before scheduling a test drive.")
        if current.get("customer_id"):
            customer = await load(db.customers, current["customer_id"], session)
            await touch_customer(db, customer, session)
        rules, _ = await branch_rules(db, session)
        start = appointment_time(data, rules)
        location = appointment_location(data.location, rules)
        selected = await appointment_resources(db, data, current, rules, session=session)
        unavailable.update(resources=selected["resource_keys"], start=start, rules=rules)
        await ensure_available(db, unavailable["resources"], start, session)
        appointment = new_record(
            **selected, revision=1, enquiry_id=current["id"], advisor=data.advisor,
            customer=current["name"], model=current["model"], status="Scheduled",
            fleet=bool(current.get("fleet_account_id")), start=start, end=start + SLOT,
            timezone=rules.timezone, location=location,
        )
        if current.get("deal_id"):
            appointment["deal_id"] = current["deal_id"]
        appointment = searchable("drives", appointment)
        await db.drives.insert_one(appointment, session=session)
        await queue_drive_reminder(db, appointment, session)
        return appointment

    try:
        record = await transaction(db, reserve)
    except DuplicateKeyError as exc:
        raise ApplicationError(409, {
            "code": "slot_conflict", "field_errors": {"start": "This advisor or demonstrator is already reserved."},
            "message": "The advisor or demonstrator is already booked for that slot.",
            "alternatives": await slot_options(db, unavailable["resources"], unavailable["start"], unavailable["rules"]),
        }) from exc
    return drive_view(record)


async def cancel_drive(db, drive_id: str):
    collection = db.drives
    record = await collection.find_one_and_update(
        await visible_query(collection, id=drive_id, status={"$in": ACTIVE}),
        {"$set": {"status": "Cancelled", "cancelled_at": datetime.now(UTC)}, "$inc": {"revision": 1}},
        return_document=True,
    )
    record = record or await collection.find_one(await visible_query(collection, id=drive_id))
    if not record:
        raise ApplicationError(404, "Test drive unavailable.")
    if record["status"] != "Cancelled":
        raise ApplicationError(409, "This test drive already has a recorded outcome.")
    return drive_view(record)


async def check_in(db, drive_id: str, data: SafetyCheck):
    collection = db.drives
    record = await collection.find_one_and_update(
        await visible_query(collection, id=drive_id, status="Scheduled"),
        {"$set": {"status": "Checked in", "safety_checked_at": datetime.now(UTC),
                  "safety_checked_by": current_actor.get()}, "$inc": {"revision": 1}},
        return_document=True,
    )
    record = record or await collection.find_one(await visible_query(collection, id=drive_id))
    if not record:
        raise ApplicationError(404, "Test drive unavailable.")
    if record["status"] != "Checked in":
        raise ApplicationError(409, "This test drive can no longer be checked in.")
    return drive_view(record)


async def record_outcome(db, drive_id: str, data: Outcome):
    outcome = data.model_dump()

    async def finish(session):
        drive = await db.drives.find_one(await visible_query(db.drives, session, id=drive_id), session=session)
        if not drive:
            raise ApplicationError(404, "Test drive unavailable.")
        if drive["status"] == data.status and drive.get("outcome") == outcome:
            return drive_view(drive)
        prerequisite = "Checked in" if data.status == "Completed" else "Scheduled"
        if drive["status"] != prerequisite:
            raise ApplicationError(409, f"Recording {data.status.lower()} requires a {prerequisite.lower()} drive.")
        now = datetime.now(UTC)
        if data.status == "No-show" and now < drive.get("end", drive["start"] + SLOT):
            raise ApplicationError(409, "Record a no-show after the scheduled end.")
        if data.status == "Completed" and now < drive["start"]:
            raise ApplicationError(409, "Record completion after the scheduled start.")
        task = new_record(
            drive_id=drive_id, enquiry_id=drive["enquiry_id"], owner=drive["advisor"], status="Open",
            subject="Follow up after test drive" if data.status == "Completed" else "Call after missed test drive",
            next_action=data.next_action,
        )
        await db.tasks.insert_one(task, session=session)
        await db.drive_events.insert_one(
            new_record(drive_id=drive_id, enquiry_id=drive["enquiry_id"], **outcome), session=session,
        )
        updated = await db.drives.find_one_and_update(
            scoped(id=drive_id), {"$set": {
                "status": data.status, "outcome": outcome, "outcome_at": now,
                "follow_up": {"id": task["id"], "subject": task["subject"], "owner": task["owner"]},
            }, "$inc": {"revision": 1}}, session=session, return_document=True,
        )
        return drive_view(updated)

    async with db.client.start_session() as session:
        return await session.with_transaction(finish)


async def reschedule_drive(db, drive_id: str, data: Reschedule, tag: str):
    unavailable = {}

    async def change(session):
        original = await db.drives.find_one(await visible_query(db.drives, session, id=drive_id), session=session)
        if not original:
            raise ApplicationError(404, "Test drive unavailable.")
        revision = original.get("revision", 1)
        if tag != f'"{revision}"':
            raise ApplicationError(412, "The appointment changed. Refresh and review it.")
        if original["status"] != "Scheduled":
            raise ApplicationError(409, "Only a scheduled drive can be rescheduled.")
        existing_location = original.get("location", LOCATION)
        enquiry = await db.enquiries.find_one(scoped(id=original["enquiry_id"]), session=session)
        if not enquiry:
            raise ApplicationError(404, "Enquiry unavailable.")
        rules, _ = await branch_rules(db, session)
        start = appointment_time(data, rules)
        location = appointment_location(data.location, rules, existing_location)
        selected = await appointment_resources(db, data, enquiry, rules, original, session)
        if (original["advisor"], original["start"], existing_location) == (data.advisor, start, location) and all(
            original.get(field) == value for field, value in selected.items()
        ):
            return drive_view(original)
        unavailable.update(resources=selected["resource_keys"], start=start, rules=rules)
        await ensure_available(db, unavailable["resources"], start, session, exclude=drive_id)
        changes = {"advisor": data.advisor, "start": start, "end": start + SLOT,
                   "location": location, "timezone": rules.timezone, "revision": revision + 1, **selected}
        changes.update(search_fields("drives", original | changes))
        updated = await db.drives.find_one_and_update(scoped(id=drive_id), {"$set": changes},
                                                    session=session, return_document=True)
        await db.drive_events.insert_one(new_record(
            drive_id=drive_id, enquiry_id=original["enquiry_id"], status="Rescheduled", reason=data.reason,
            actor=current_actor.get(), before={"advisor": original["advisor"], "start": original["start"],
                                               "location": existing_location},
            after={"advisor": data.advisor, "start": start, "location": location,
                   "demonstrators": selected["demonstrator_ids"], "attendee_count": selected["attendee_count"]},
        ), session=session)
        if original["start"] != start:
            await queue_drive_reminder(db, updated, session)
        return drive_view(updated)

    try:
        return await transaction(db, change)
    except DuplicateKeyError as exc:
        raise ApplicationError(409, {
            "code": "slot_conflict", "field_errors": {"start": "This advisor or demonstrator is already reserved."}, "message": "That slot is unavailable. The existing appointment is still reserved.",
            "alternatives": await slot_options(db, unavailable["resources"], unavailable["start"], unavailable["rules"]),
        }) from exc


async def get_drive(db, drive_id: str):
    record = await db.drives.find_one(await visible_query(db.drives, id=drive_id))
    if not record:
        raise ApplicationError(404, "Test drive unavailable.")
    return drive_view(record)


async def drive_history(db, drive_id: str):
    if not await db.drives.find_one(await visible_query(db.drives, id=drive_id)):
        raise ApplicationError(404, "Test drive unavailable.")
    cursor = db.drive_events.find(scoped(drive_id=drive_id)).sort("created_at", -1).limit(100)
    return [public(record) async for record in cursor]
