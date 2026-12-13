import csv
from datetime import timedelta
from io import StringIO
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field, ValidationError

from .branch_rules import branch_rules
from .catalogue import branch_variants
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
from .errors import ApplicationError
from .models.commercial import Input
from .models.sales import Enquiry, ImportedEnquiry
from .policy import advisor_scope, has_permission, visible_query
from .services.sales import capture_enquiry
from .workspace import Text, current_actor, new_record, scoped

router = APIRouter(prefix="/api/v1")
IMPORT_COLUMNS = {"name", "phone", "email", "model", "source", "source_reference", "owner", "company", "received_at"}
REQUIRED_COLUMNS = {"name", "model", "source", "source_reference"}
MAX_TRIES = 5


class ImportInput(Input):
    csv_text: Annotated[str, Field(min_length=1, max_length=1_000_000)]


class ExportInput(Input):
    kind: Literal["Bookings", "Deliveries", "Enquiries", "Sales report", "Finance reconciliation"]
    snapshot_id: Text | None = None


def actor_grant(request):
    grant = getattr(request.state, "grant", None)
    return {"actor": current_actor.get(), "issuer": grant["issuer"] if grant else None}


@router.post("/imports/enquiries/preview", status_code=201)
async def preview(data: ImportInput, request: Request):
    reader = csv.DictReader(StringIO(data.csv_text.lstrip("\ufeff")), strict=True)
    valid = []
    errors = []
    try:
        columns = reader.fieldnames or []
        if len(columns) != len(set(columns)) or set(columns) - IMPORT_COLUMNS or not REQUIRED_COLUMNS <= set(columns):
            raise HTTPException(422, "Use the documented CSV headers and include a distinct source reference per row.")
        db = request.app.state.db
        models = {variant["id"] for variant in await branch_variants(db) if variant["active"]}
        rules, _ = await branch_rules(db)
        advisors = set(rules.advisors)
        seen = set()
        for index, values in enumerate(reader, start=2):
            if index > 10001:
                raise HTTPException(422, "Split the CSV into batches of at most 10,000 entries.")
            if None in values or None in values.values():
                errors.append({"row": index, "message": "The number of values does not match the header."})
                continue
            data = {key: value.strip() for key, value in values.items() if value.strip()}
            try:
                record = ImportedEnquiry.model_validate(data)
                if record.model not in models:
                    raise ValueError("Choose an active variant from the branch catalogue.")
                if "owner" in data and (record.owner not in advisors or advisor_scope() not in (None, record.owner)):
                    raise ValueError("Choose an active advisor you can assign to this enquiry.")
                if not record.source_reference:
                    raise ValueError("Source reference is required.")
                ref = (record.source, record.source_reference)
                if ref in seen:
                    raise ValueError("The source reference is duplicated in this file.")
                seen.add(ref)
                valid.append({"row": index, "data": record.model_dump(mode="json", exclude_unset=True)})
            except ValidationError as exc:
                errors.append({"row": index, "message": "; ".join(error["msg"] for error in exc.errors())})
            except ValueError as exc:
                errors.append({"row": index, "message": str(exc)})
    except csv.Error:
        raise HTTPException(422, "Check the CSV delimiter and quoted fields.") from None
    batch = new_record(
        **actor_grant(request), advisor_scope=advisor_scope(), kind="Enquiry import", status="Preview", valid_count=len(valid),
        errors=errors, inputs=valid, revision=1, expires_at=now() + timedelta(hours=24),
    )
    await request.app.state.db.jobs.insert_one(batch)
    return job_view(batch)


def job_view(job):
    return {key: value for key, value in render_record(job).items() if key not in {
        "inputs", "actor", "issuer", "snapshot", "lease_id", "lease_until",
    }}


async def owned_job(db, job_id, session=None):
    job = await load(db.jobs, job_id, session)
    if job["actor"] != current_actor.get() or job.get("advisor_scope") != advisor_scope():
        raise HTTPException(404, "Job unavailable.")
    return job


@router.post("/imports/{job_id}/confirm", status_code=202)
async def confirm_import(job_id: str, request: Request, tag: Tag, response: Response):
    db = request.app.state.db

    async def enqueue(session):
        job = await owned_job(db, job_id, session)
        if job["kind"] != "Enquiry import":
            raise HTTPException(404, "Import unavailable.")
        check_revision(job, tag)
        if job["status"] != "Preview" or not job["valid_count"]:
            raise HTTPException(409, "Preview at least one valid row before confirming.")
        if job["errors"]:
            raise HTTPException(422, "Correct the listed CSV rows before confirming.")
        return await revise(db.jobs, job, {"status": "Queued", "available_at": now(), "attempts": 0, "expires_at": None}, session)

    job = await transaction(db, enqueue)
    response.headers["Location"] = "/api/v1/jobs/" + job_id
    return job_view(job)


@router.post("/exports", status_code=202)
async def begin_export(data: ExportInput, request: Request, response: Response):
    db = request.app.state.db
    snapshot_kinds = {"Sales report", "Finance reconciliation"}
    if data.kind == "Finance reconciliation" and not has_permission("payments.read"):
        raise HTTPException(403, "Financial reporting requires payment read access.")
    if data.kind in snapshot_kinds and not data.snapshot_id:
        raise HTTPException(422, "Select a report snapshot to export.")
    if data.snapshot_id:
        if data.kind not in snapshot_kinds:
            raise HTTPException(422, "Select the related report type.")
        snapshot = await load(db.report_snapshots, data.snapshot_id)
        if (snapshot.get("kind", "Sales report") != data.kind or snapshot["actor"] != current_actor.get()
                or snapshot.get("advisor_scope") != advisor_scope() or now() >= snapshot["expires_at"]):
            raise HTTPException(404, "The report snapshot expired or is unavailable.")
    job = new_record(**actor_grant(request), kind="Export", export_kind=data.kind, revision=1,
                     status="Queued", available_at=now(), attempts=0, report_snapshot_id=data.snapshot_id,
                     advisor_scope=advisor_scope())
    async def enqueue(session):
        await db.jobs.insert_one(job, session=session)
        await event(db, "export.queued", job["id"], current_actor.get(), session, status="Queued",
                    changes={"export_kind": data.kind})
    await transaction(db, enqueue)
    response.headers["Location"] = "/api/v1/jobs/" + job["id"]
    return job_view(job)


@router.get("/jobs/{job_id}")
async def job_details(job_id: str, request: Request):
    return job_view(await owned_job(request.app.state.db, job_id))


@router.get("/jobs/{job_id}/download")
async def download(job_id: str, request: Request):
    job = await owned_job(request.app.state.db, job_id)
    if job["kind"] != "Export" or job["status"] != "Completed" or now() >= job["expires_at"]:
        raise HTTPException(404, "Export unavailable.")
    if job.get("export_kind") == "Finance reconciliation" and not has_permission("payments.read"):
        raise HTTPException(403, "Financial reporting requires payment read access.")
    return Response(job["snapshot"], media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="fieldwork-export.csv"'})


async def is_granted(db, job):
    if not job.get("issuer"):
        return True
    permission = "sales.write" if job["kind"] == "Enquiry import" else "reports.export"
    return bool(await job_membership(db, job, permission))


async def job_membership(db, job, permission=None):
    permission = permission or {"Enquiry import": "sales.write", "Retention message": "service.write"}.get(job["kind"], "reports.export")
    permissions = {"$all": [permission, "payments.read"]} if job.get("export_kind") == "Finance reconciliation" else permission
    grant = await db.memberships.find_one(scoped(
        issuer=job["issuer"], subject=job["actor"], active=True, permissions=permissions,
    ))
    if grant and (grant.get("advisor") if grant.get("record_scope") == "Assigned" else None) == job.get("advisor_scope"):
        return grant
    return None


async def importing(db, job, lease):
    for entry in job["inputs"]:
        if not await is_granted(db, job):
            return "Revoked"
        criteria = scoped(id=job["id"], lease_id=lease, status="Running")
        extension = await db.jobs.update_one(criteria, {"$set": {"lease_until": now() + timedelta(minutes=2)}})
        if not extension.matched_count:
            return "Lease lost"
        address = scoped(job_id=job["id"], row=entry["row"])
        if await db.job_rows.find_one(address, {"_id": 1}):
            continue
        try:
            imported = ImportedEnquiry.model_validate(entry["data"])
            intake = Enquiry.model_validate(imported.model_dump(exclude_unset=True, exclude={"received_at"}))
            enquiry = await capture_enquiry(db, intake, received_at=imported.received_at, historical_import=True)
            result = {"status": "Imported", "enquiry_id": enquiry["id"]}
        except (ApplicationError, HTTPException) as exc:
            result = {"status": "Rejected", "message": str(exc.detail)}
        await db.job_rows.update_one(address, {"$setOnInsert": new_record(
            job_id=job["id"], row=entry["row"], **result,
        )}, upsert=True)
    return "Completed"


def cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return str(value) if value is not None else ""


async def export_csv(db, job):
    if job["export_kind"] in {"Sales report", "Finance reconciliation"}:
        snapshot = await db.report_snapshots.find_one(scoped(id=job["report_snapshot_id"]))
        if not snapshot or now() >= snapshot["expires_at"]:
            raise ValueError("The report snapshot expired. Run the report again.")
        output = StringIO()
        writer = csv.writer(output)
        report = snapshot["report"]
        if job["export_kind"] == "Finance reconciliation":
            if snapshot.get("kind") != "Finance reconciliation":
                raise ValueError("The financial report snapshot is unavailable.")
            writer.writerow(["Period start", "Period end", "Time zone", "Computed at", "Currency", "Date basis"])
            writer.writerow([report[key] for key in ("start", "end", "timezone", "computed_at", "currency", "basis")])
            writer.writerow(["Ledger entry", "Count", "Amount"])
            writer.writerows([row["status"], row["count"], row["amount"]] for row in report["lines"])
            writer.writerow(["Net verified", "", report["net_verified"]])
            writer.writerow(["Entries without date", report["entries_without_date"], ""])
            return output.getvalue()
        writer.writerow(["Period start", "Period end", "Time zone", "Computed at", "Currency"])
        writer.writerow([report[key] for key in ("start", "end", "timezone", "computed_at", "currency")])
        writer.writerow(["Measure", "Count", "Date basis", "Value", "Record ID"])
        for key in ("enquiries", "confirmations", "cancellations", "delivered", "drive_attendance", "response_sla"):
            section = report[key]
            if "ids" not in section:
                continue
            writer.writerow([key, section["count"], section.get("basis", "Enquiry intake date"), section.get("quote_value"), ""])
            writer.writerows((key, "", "", "", cell(record_id)) for record_id in section["ids"])
        diagnostics = report.get("drive_attendance", {})
        writer.writerow(["Late drive cancellations", diagnostics.get("late_cancellations", 0)])
        writer.writerow(["Handovers with unknown value", report["delivered"].get("unknown_quote_values", 0)])
        quality = report.get("data_quality", {})
        if quality:
            writer.writerow(["Missing dates basis", quality["missing_dates_basis"]])
            writer.writerow(["Bookings without confirmation dates", quality["bookings_without_confirmation_date"]])
            writer.writerow(["Handovers without actual dates", quality["handovers_without_actual_date"]])
        writer.writerow(["Model", "Stock under 30 days", "30–59 days", "60+ days", "Unknown age"])
        for model in report.get("model_demand", []):
            if age := model.get("stock_age"):
                writer.writerow([cell(model["model"]), age["under_30"], age["days_30_to_59"], age["days_60_plus"], age["unknown"]])
        if output.tell() > 2_000_000:
            raise ValueError("Export exceeds the pilot file limit.")
        return output.getvalue()
    collection_name, fields = {
        "Bookings": ("bookings", ["id", "status", "model", "total", "currency", "confirmed_at"]),
        "Deliveries": ("deliveries", ["id", "booking_id", "model", "stock_number", "total", "currency", "actual_at"]),
        "Enquiries": ("enquiries", ["id", "status", "model", "source", "owner", "created_at"]),
    }[job["export_kind"]]
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(fields)
    cursor = db[collection_name].find(await visible_query(db[collection_name]), {field: 1 for field in fields}).sort("id", 1)
    async for record in cursor:
        writer.writerow(cell(record.get(field)) for field in fields)
        if output.tell() > 2_000_000:
            raise ValueError("Export exceeds the pilot file limit.")
    return output.getvalue()


@router.get("/jobs/{job_id}/rows")
async def job_rows(job_id: str, request: Request):
    db = request.app.state.db
    await owned_job(db, job_id)
    cursor = db.job_rows.find(scoped(job_id=job_id)).sort("row", 1).limit(100)
    return [render_record(row) async for row in cursor]
