import hashlib
import hmac
import time
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import Field, ValidationError
from pymongo.errors import DuplicateKeyError

from .commands import load, now, render_record, revise, transaction
from .fulfillment import FinanceUpdate, change_finance
from .models.aftersales import ServiceUpdate
from .models.commercial import Input, PositiveAmount
from .models.lead_intake import ProviderLead
from .services.aftersales import change_service
from .services.lead_intake import import_provider_lead
from .services.payments import write_receipt
from .settings import setting
from .workspace import Text, current_scope, new_record, scoped

router = APIRouter(prefix="/api/v1")
Source = Literal["payment", "lender", "workshop", "stock", "lead"]
LIMIT = 64 * 1024


class ProviderEvent(Input):
    id: Text
    occurred_at: datetime
    payload: dict = Field(max_length=20)


class Payment(Input):
    deal_id: Text
    reference: Text
    amount: PositiveAmount
    source: Literal["Provider settlement"] = "Provider settlement"
    expectation_id: Text | None = None


class Lender(FinanceUpdate):
    case_id: Text


class Workshop(ServiceUpdate):
    service_id: Text


class Inventory(Input):
    unit_id: Text
    source_version: Text | None = None
    status: Literal["Available", "Unavailable", "In transit"]
    evidence_reference: Text


MODELS = {"payment": Payment, "lender": Lender, "workshop": Workshop, "stock": Inventory, "lead": ProviderLead}


@router.post("/integrations/{source}/events", status_code=202)
async def receive_event(
    source: Source, request: Request, response: Response,
    stamp: Annotated[str, Header(alias="X-Event-Timestamp", pattern=r"^[0-9]{10}$")],
    signature: Annotated[str, Header(alias="X-Event-Signature", pattern=r"^[0-9a-f]{64}$")],
):
    secret = setting("INTEGRATION_" + source.upper() + "_SECRET")
    organization = setting("INTEGRATION_ORGANIZATION")
    branch = setting("INTEGRATION_BRANCH")
    if not secret or not organization or not branch:
        raise HTTPException(404, "Integration unavailable.")
    if abs(time.time() - int(stamp)) > 300:
        raise HTTPException(401, "The event signature expired.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > LIMIT:
            raise HTTPException(413, "The event exceeds the allowed size.")
        body.extend(chunk)
    expected = hmac.digest(secret.encode(), stamp.encode() + b"." + body, "sha256").hex()
    if not hmac.compare_digest(signature, expected):
        raise HTTPException(401, "Event authenticity could not be verified.")
    try:
        event_data = ProviderEvent.model_validate_json(body)
        payload = MODELS[source].model_validate(event_data.payload)
    except ValidationError:
        raise HTTPException(422, "The provider event does not match the integration schema.") from None
    if not event_data.occurred_at.tzinfo or event_data.occurred_at.timestamp() > time.time() + 60:
        raise HTTPException(422, "Include the provider event time with a timezone.")
    payload_hash = hashlib.sha256(
        (event_data.occurred_at.astimezone(UTC).isoformat() + payload.model_dump_json()).encode(),
    ).hexdigest()
    token = current_scope.set({"organization_id": organization, "branch_id": branch})
    try:
        db = request.app.state.db
        record = new_record(
            kind="Provider event", actor="provider:" + source, issuer=None, revision=1, status="Queued",
            attempts=0, available_at=now(), source=source, source_id=event_data.id,
            occurred_at=event_data.occurred_at.astimezone(UTC), payload=payload.model_dump(mode="json"),
            fingerprint=payload_hash,
        )
        try:
            await db.jobs.insert_one(record)
        except DuplicateKeyError:
            record = await db.jobs.find_one(scoped(kind="Provider event", source=source, source_id=event_data.id))
            if not record or record["fingerprint"] != payload_hash:
                raise HTTPException(409, "This provider event identifier already has a different payload.") from None
        response.headers["Location"] = "/api/v1/integrations/events/" + record["id"]
        return {"id": record["id"], "status": record["status"]}
    finally:
        current_scope.reset(token)


@router.get("/integrations/events/{event_id}")
async def event_status(event_id: str, request: Request):
    record = await load(request.app.state.db.jobs, event_id)
    if record["kind"] != "Provider event":
        raise HTTPException(404, "Integration event unavailable.")
    return {key: value for key, value in render_record(record).items()
            if key in {"id", "source", "source_id", "occurred_at", "status", "message", "enquiry_id"}}


async def apply_event(db, job):
    source = job["source"]
    data = MODELS[source].model_validate(job["payload"])
    timestamp = job["occurred_at"]
    if source == "lead":
        return {"enquiry_id": await import_provider_lead(db, data, job["source_id"], timestamp)}
    if source == "payment":
        event_key = "provider:" + hashlib.sha256(job["source_id"].encode()).hexdigest()
        await write_receipt(db, data, event_key)
    elif source == "lender":
        values = FinanceUpdate.model_validate(data.model_dump(exclude={"case_id"}))
        await change_finance(db, data.case_id, values, source_time=timestamp)
    elif source == "workshop":
        values = ServiceUpdate.model_validate(data.model_dump(exclude={"service_id"}))
        await change_service(db, data.service_id, values, source_time=timestamp)
    else:
        async def stock(session):
            unit = await load(db.stock, data.unit_id, session)
            if unit.get("provider_updated_at") and unit["provider_updated_at"] >= timestamp:
                return
            if unit["status"] not in {"Available", "Unavailable", "In transit"} or unit.get("transfer_id"):
                raise HTTPException(409, "The provider stock change requires reconciliation with an active allocation, hold or transfer.")
            await revise(db.stock, unit, {
                "status": data.status, "inventory_source": "Dealer-management provider", "status_evidence": data.evidence_reference,
                "provider_updated_at": timestamp, "synced_at": now(),
                "source_version": data.source_version or job["source_id"],
            }, session)
        await transaction(db, stock)
