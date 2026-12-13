from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pymongo.errors import DuplicateKeyError

from .branch_rules import branch_rules
from .commands import (
    check_revision,
    event,
    load,
    now,
    render_record,
    revise,
    transaction,
)
from .controllers.dependencies import Tag
from .models.commercial import Reason
from .services.payments import ledger_balance
from .worklist_search import FIELDS as SEARCH_COLLECTIONS
from .worklist_search import SEARCH_FIELDS
from .workspace import SCOPE, current_actor, current_scope, new_record, scoped

router = APIRouter(prefix="/api/v1")
REMOVED = "[Erased]"
OPEN_CASE = ["Requested", "Archived"]
EVIDENCE_FINAL = {"Purging", "Purged"}


def org(**fields):
    return {"organization_id": scoped()["organization_id"], **fields}


def view(record):
    return {key: value for key, value in render_record(record).items() if key not in {"object_key", "sha256", "filename"}}


async def check_idle(db, customer_id, session):
    for collection, states in (
        (db.enquiries, {"New", "Contacted", "Qualified"}),
        (db.bookings, {"Confirmed", "Cancellation requested", "Partially delivered"}),
        (db.service_requests, {"Requested", "Confirmed", "Attended"}),
    ):
        if await collection.find_one(org(customer_id=customer_id, status={"$in": list(states)}), {"_id": 1}, session=session):
            raise HTTPException(409, "Resolve the customer’s open enquiries, bookings and service work first.")
    enquiry_ids = await db.enquiries.distinct("id", org(customer_id=customer_id), session=session)
    if await db.drives.find_one(org(enquiry_id={"$in": enquiry_ids}, status={"$in": ["Scheduled", "Checked in"]}),
                                {"_id": 1}, session=session):
        raise HTTPException(409, "Resolve active test drives before archiving this customer.")
    booking_ids = await db.bookings.distinct("id", org(customer_id=customer_id), session=session)
    if await db.refunds.find_one(org(booking_id={"$in": booking_ids}, status={"$ne": "Verified"}), session=session):
        raise HTTPException(409, "Resolve pending refunds before archiving this customer.")
    deals = await db.deals.distinct("id", org(customer_id=customer_id), session=session)
    delivered = await db.bookings.distinct("deal_id", org(customer_id=customer_id, status="Delivered"), session=session)
    unfinished = set(deals) - set(delivered)
    if unfinished:
        # Check each deal in its own operational branch before anonymizing shared history.
        cursor = db.deals.find(org(id={"$in": list(unfinished)}), session=session)
        async for deal in cursor:
            token = current_scope.set({key: deal[key] for key in SCOPE})
            try:
                balance = await ledger_balance(db, deal["id"], session)
            finally:
                current_scope.reset(token)
            if balance > 0:
                raise HTTPException(409, "Reconcile collected funds before archiving this customer.")
    return booking_ids


@router.get("/privacy/cases")
async def cases(request: Request):
    cursor = request.app.state.db.privacy_cases.find(scoped()).sort("created_at", -1).limit(100)
    return [view(row) async for row in cursor]


@router.post("/privacy/customers/{customer_id}/requests", status_code=201)
async def request_erasure(customer_id: str, data: Reason, request: Request):
    db = request.app.state.db

    async def start(session):
        customer = await db.customers.find_one(scoped(id=customer_id), session=session)
        if not customer or customer.get("privacy_status") == "Erased":
            raise HTTPException(404, "Customer unavailable.")
        record = new_record(
            customer_id=customer_id, status="Requested", reason=data.reason,
            requested_by=current_actor.get(), revision=1, on_hold=False,
        )
        await db.privacy_cases.insert_one(record, session=session)
        await event(db, "privacy.requested", record["id"], current_actor.get(), session)
        return view(record)

    try:
        return await transaction(db, start)
    except DuplicateKeyError as exc:
        raise HTTPException(409, "This customer already has an open privacy request.") from exc


@router.post("/privacy/cases/{case_id}/{action}")
async def change_case(case_id: str, action: Literal["archive", "restore", "hold", "release-hold", "erase"],
                      data: Reason, request: Request, tag: Tag):
    db = request.app.state.db

    async def apply(session):
        case = await load(db.privacy_cases, case_id, session)
        check_revision(case, tag)
        if case["status"] not in OPEN_CASE:
            raise HTTPException(409, "This privacy request is closed.")
        customer = await db.customers.find_one(scoped(id=case["customer_id"]), session=session)
        if not customer:
            raise HTTPException(404, "Customer unavailable.")
        actor = current_actor.get()
        updated = {"last_action_by": actor, "last_action_at": now(), "last_action_reason": data.reason}
        if action == "hold":
            booking_ids = await db.bookings.distinct("id", org(customer_id=case["customer_id"]), session=session)
            if await db.evidence.find_one(org(booking_id={"$in": booking_ids}, privacy_status="Purging"), session=session):
                raise HTTPException(409, "A related evidence purge is already in progress.")
            updated |= {"on_hold": True}
        elif action == "release-hold":
            if not case["on_hold"]:
                raise HTTPException(409, "This privacy request has no active hold.")
            updated |= {"on_hold": False}
        elif action == "archive":
            if case["status"] != "Requested" or case["on_hold"]:
                raise HTTPException(409, "This privacy request cannot be archived while a hold is active.")
            await check_idle(db, customer["id"], session)
            rules, policy_revision = await branch_rules(db, session)
            updated |= {"status": "Archived", "archived_by": actor,
                        "recover_until": now() + timedelta(days=rules.archive_recovery_days),
                        "branch_policy_revision": policy_revision}
            await db.customers.update_one(scoped(id=customer["id"]), {"$set": {"privacy_status": "Archived"}}, session=session)
        elif action == "restore":
            if case["status"] != "Archived":
                raise HTTPException(409, "Only archived cases can be restored.")
            await db.customers.update_one(scoped(id=customer["id"]), {"$unset": {"privacy_status": ""}}, session=session)
            updated |= {"status": "Restored"}
        else:
            if case["status"] != "Archived" or case["on_hold"] or now() < case["recover_until"]:
                raise HTTPException(409, "Wait for the archive recovery period to end and resolve any active holds.")
            if actor != "local-development" and actor in {case["requested_by"], case.get("archived_by")}:
                raise HTTPException(403, "A different privacy reviewer must approve erasure.")
            bookings = await check_idle(db, customer["id"], session)
            guarded = org(booking_id={"$in": bookings}, **{"$or": [{"on_hold": True}, {"privacy_status": "Purging"}]})
            if await db.evidence.find_one(guarded, {"_id": 1}, session=session):
                raise HTTPException(409, "Resolve the related evidence hold or purge before erasure.")
            await erase_customer(db, customer, bookings, session)
            updated |= {"status": "Erased", "erased_at": now(), "reason": REMOVED, "last_action_reason": REMOVED}
        record = await revise(db.privacy_cases, case, updated, session)
        await event(db, "privacy." + action, case_id, actor, session, status=record["status"])
        return view(record)

    return await transaction(db, apply)


async def erase_customer(db, customer, booking_ids, session):
    customer_id = customer["id"]
    scope = org(customer_id=customer_id)
    enquiry_ids = await db.enquiries.distinct("id", scope, session=session)
    drive_ids = await db.drives.distinct("id", org(enquiry_id={"$in": enquiry_ids}), session=session)
    deal_ids = await db.deals.distinct("id", scope, session=session)
    finance_ids = await db.finance_cases.distinct("id", org(booking_id={"$in": booking_ids}), session=session)
    service_ids = await db.service_requests.distinct("id", scope, session=session)
    ownership_ids = await db.ownerships.distinct("id", scope, session=session)
    quote_ids = await db.quotes.distinct("id", org(deal_id={"$in": deal_ids}), session=session)
    refund_ids = await db.refunds.distinct("id", org(booking_id={"$in": booking_ids}), session=session)
    followup_ids = await db.retention.distinct("id", org(ownership_id={"$in": ownership_ids}), session=session)
    evidence = await db.evidence.find(org(booking_id={"$in": booking_ids}, privacy_status={"$ne": "Purged"}),
                                     session=session).to_list()
    for row in evidence:
        await db.evidence.update_one({"_id": row["_id"]}, {
            "$set": {"privacy_status": "Archived", "recover_until": now(), "forced_purge": True},
        }, session=session)
        await queue_purge(db, row, now(), session)

    for collection, query, removed_fields, placeholder in (
        (db.workflow_history, scope, "evidence_reference", {}),
        (db.customers, org(id=customer_id), "phone phone_key email email_key preferred_language", {"name": REMOVED, "privacy_status": "Erased"}),
        (db.enquiries, scope, "phone email company next_action preferred_language handoff_reason source_payload", {"name": REMOVED, "note": REMOVED}),
        (db.drives, org(id={"$in": drive_ids}), "outcome location_detail", {"customer": REMOVED}),
        (db.drive_events, org(drive_id={"$in": drive_ids}), "feedback objections next_action reason", {}),
        (db.activities, org(**{"$or": [{"enquiry_id": {"$in": enquiry_ids}}, {"customer_id": customer_id}]}),
         "note next_action resolution", {}),
        (db.consents, scope, "source", {"decision": "Withdrawn"}),
        (db.quotes, org(id={"$in": quote_ids}),
         "submit_evidence approve_evidence reject_evidence issue_evidence accept_evidence", {}),
        (db.bookings, scope, "cancellation_reason cancellation_approval checks unit_checks funding_approval", {"buyer_name": REMOVED}),
        (db.deposit_waivers, org(deal_id={"$in": deal_ids}), "reason", {}),
        (db.receipts, org(deal_id={"$in": deal_ids}), "reason", {}),
        (db.refunds, org(deal_id={"$in": deal_ids}), "reason", {}),
        (db.finance_cases, org(id={"$in": finance_ids}), "application_reference consent_reference evidence_reference conditions", {}),
        (db.insurance_cases, org(booking_id={"$in": booking_ids}), "quote_reference evidence_reference", {}),
        (db.trade_ins, org(booking_id={"$in": booking_ids}), "vehicle owner_name condition evidence", {}),
        (db.deliveries, org(booking_id={"$in": booking_ids}), "acknowledgment_reference", {"recipient": REMOVED}),
        (db.delivery_reversals, org(booking_id={"$in": booking_ids}), "reason", {}),
        (db.service_requests, scope, "concern source_reference", {}),
        (db.ownerships, org(**{"$or": [{"customer_id": customer_id}, {"previous_ownership_id": {"$in": ownership_ids}}]}),
         "transfer_reference transfer_reason", {}),
        (db.tasks, org(**{"$or": [{"customer_id": customer_id}, {"enquiry_id": {"$in": enquiry_ids}}]}),
         "feedback resolution next_action", {}),
        (db.retention, org(ownership_id={"$in": ownership_ids}), "consent_id", {"status": "Cancelled"}),
        (db.customer_shares, scope, "reason", {"status": "Revoked"}),
        (db.privacy_cases, scope, "reason last_action_reason", {}),
        (db.jobs, org(kind="Provider event", **{"$or": [
            {"payload.case_id": {"$in": finance_ids}}, {"payload.service_id": {"$in": service_ids}},
            {"payload.deal_id": {"$in": deal_ids}},
        ]}), "payload message", {"status": "Erased"}),
        (db.commands, org(**{"$or": [
            {"result.customer_id": customer_id}, {"result.booking_id": {"$in": booking_ids}},
            {"result.deal_id": {"$in": deal_ids}}, {"result.id": {"$in": [*booking_ids, *followup_ids, *refund_ids]}},
        ]}), "result", {"erased": True}),
    ):
        removals = set(removed_fields.split())
        if collection.name in SEARCH_COLLECTIONS:
            removals.update(SEARCH_FIELDS)
        changes = {"$unset": {key: "" for key in removals}}
        if placeholder:
            changes["$set"] = placeholder
        await collection.update_many(query, changes, session=session)
    await db.fleet_contacts.delete_many(scope, session=session)
    await db.fleet_accounts.update_many(org(primary_contact_id=customer_id),
                                       {"$unset": {"primary_contact_id": ""}}, session=session)


async def queue_purge(db, evidence, available, session):
    job = new_record(
        kind="Evidence purge", actor="system", issuer=None, evidence_id=evidence["id"],
        status="Queued", available_at=available, attempts=0, revision=1,
    ) | {"branch_id": evidence["branch_id"]}
    await db.jobs.insert_one(job, session=session)


@router.get("/privacy/evidence/{evidence_id}")
async def evidence_retention_state(evidence_id: str, request: Request):
    item = await load(request.app.state.db.evidence, evidence_id)
    return {
        "id": item["id"], "status": item.get("privacy_status", "Active"),
        "on_hold": item.get("on_hold", False), "recover_until": item.get("recover_until"),
        "purged_at": item.get("purged_at"),
    }


@router.post("/privacy/evidence/{evidence_id}/{action}")
async def change_evidence(evidence_id: str, action: Literal["archive", "restore", "hold", "release-hold", "retry-purge"],
                          data: Reason, request: Request):
    db = request.app.state.db

    async def apply(session):
        record = await load(db.evidence, evidence_id, session)
        state = record.get("privacy_status", "Active")
        if action == "retry-purge":
            if state != "Purging" or not record.get("purge_job_id"):
                raise HTTPException(409, "This evidence has no interrupted purge.")
            job = await db.jobs.find_one_and_update(
                scoped(id=record["purge_job_id"], kind="Evidence purge", status="Failed"),
                {"$set": {"status": "Queued", "attempts": 0, "available_at": now()}, "$inc": {"revision": 1}},
                session=session, return_document=True,
            )
            if not job:
                raise HTTPException(409, "The purge is still running or has already been queued.")
            await event(db, "privacy.evidence_purge_retried", evidence_id, current_actor.get(), session)
            return view(record)
        if state in EVIDENCE_FINAL or record.get("forced_purge"):
            raise HTTPException(409, "The file is already marked for permanent deletion.")
        values = {"privacy_updated_at": now()}
        if action in {"hold", "release-hold"}:
            values["on_hold"] = action == "hold"
        elif action == "archive":
            if state != "Active" or record.get("on_hold"):
                raise HTTPException(409, "This evidence cannot be archived while a hold is active.")
            rules, _ = await branch_rules(db, session)
            due = now() + timedelta(days=rules.archive_recovery_days)
            values |= {"privacy_status": "Archived", "recover_until": due}
            await queue_purge(db, record, due, session)
        else:
            if state != "Archived" or now() >= record["recover_until"]:
                raise HTTPException(409, "The evidence is outside its recovery period.")
            values |= {"privacy_status": "Active", "recover_until": None}
        await db.evidence.update_one(scoped(id=evidence_id), {"$set": values}, session=session)
        await event(db, "privacy.evidence_" + action, evidence_id, current_actor.get(), session)
        return view(record | values)

    return await transaction(db, apply)


async def purge_evidence(db, job):
    async def reserve(session):
        evidence = await db.evidence.find_one(scoped(id=job["evidence_id"]), session=session)
        if not evidence or evidence.get("privacy_status") not in {"Archived", "Purging"}:
            return None
        if evidence.get("purge_job_id") and evidence["purge_job_id"] != job["id"]:
            return None
        booking = await db.bookings.find_one(scoped(id=evidence["booking_id"]), session=session)
        case = await db.privacy_cases.find_one(
            org(customer_id=booking["customer_id"], status={"$in": OPEN_CASE}), session=session,
        ) if booking else None
        if evidence.get("on_hold") or (case and case["on_hold"]) or evidence["recover_until"] > now():
            return max(now() + timedelta(hours=1), evidence["recover_until"])
        reservation = await db.evidence.find_one_and_update(
            scoped(id=evidence["id"], privacy_status=evidence["privacy_status"]),
            {"$set": {"privacy_status": "Purging", "purge_job_id": job["id"]}},
            return_document=True, session=session,
        )
        if case:
            await db.privacy_cases.update_one({"_id": case["_id"]}, {"$inc": {"purge_serial": 1}}, session=session)
        return reservation

    reservation = await transaction(db, reserve)
    if reservation is None:
        return {"status": "Skipped"}
    if not isinstance(reservation, dict):
        return {"status": "Queued", "available_at": reservation, "attempts": 0}
    from starlette.concurrency import run_in_threadpool

    from .evidence import evidence_storage
    await run_in_threadpool(evidence_storage().remove, reservation["object_key"])

    async def finish(session):
        result = await db.evidence.update_one(scoped(id=reservation["id"], privacy_status="Purging", purge_job_id=job["id"]), {
            "$set": {"privacy_status": "Purged", "purged_at": now()},
            "$unset": {"object_key": "", "sha256": "", "filename": "", "purge_job_id": ""},
        }, session=session)
        if result.modified_count:
            await event(db, "privacy.file_purged", reservation["id"], "system", session)

    await transaction(db, finish)
    return {"status": "Completed"}
