import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from pymongo import ASCENDING, AsyncMongoClient
from pymongo.errors import DuplicateKeyError, PyMongoError

SCOPE = {"organization_id": "horizon-motors", "branch_id": "indiranagar"}
ZONE = ZoneInfo("Asia/Kolkata")
ADVISORS = ("Maya Rao", "Arjun Mehta")
MODELS = {"Vela VX AT": "DEMO-V1", "Terra EV Long Range": "DEMO-E1"}
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Status = Literal["New", "Contacted", "Qualified", "Lost"]


class Enquiry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Text
    phone: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\+?[0-9][0-9 ()-]{6,22}[0-9]$")]
    model: Literal["Vela VX AT", "Terra EV Long Range"]
    source: Literal["Website", "Showroom", "Phone", "Referral"]


class EnquiryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Status
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""
    revision: int = Field(ge=1)


class Drive(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enquiry_id: Text
    advisor: Literal["Maya Rao", "Arjun Mehta"]
    start: datetime

    @field_validator("start")
    @classmethod
    def fixed_slot(cls, value: datetime) -> datetime:
        if not value.tzinfo:
            raise ValueError("Select a time with a timezone")
        local = value.astimezone(ZONE)
        if local.minute not in (0, 30) or local.second or local.microsecond or not 9 <= local.hour < 18:
            raise ValueError("Choose a half-hour slot from 09:00 to 17:30 IST")
        return value.astimezone(UTC)


def scoped(**fields):
    return {**SCOPE, **fields}


def public(record):
    return {key: value for key, value in record.items() if key not in {"_id", *SCOPE}}


def create_app(uri=None, database=None):
    @asynccontextmanager
    async def lifespan(app):
        async with AsyncMongoClient(
            uri or os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017"),
            tz_aware=True,
            serverSelectionTimeoutMS=3000,
        ) as client:
            db = client[database or os.getenv("MONGO_DATABASE", "fieldwork_auto")]
            await client.admin.command("ping")
            for collection in (db.enquiries, db.drives):
                await collection.create_index(
                    [("organization_id", ASCENDING), ("branch_id", ASCENDING), ("id", ASCENDING)],
                    unique=True,
                )
            for resource in ("advisor", "demonstrator"):
                await db.drives.create_index(
                    [(key, ASCENDING) for key in ("organization_id", "branch_id", resource, "start")],
                    unique=True,
                    partialFilterExpression={"status": "Scheduled"},
                )
            app.state.db = db
            yield

    app = FastAPI(title="Fieldwork Automotive CRM", version="0.1.0", lifespan=lifespan)

    @app.exception_handler(PyMongoError)
    async def database_error(_request, _error):
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=503, content={"detail": "Database unavailable. Try again."})

    @app.get("/api/v1/health")
    async def health(request: Request):
        await request.app.state.db.command("ping")
        return {"status": "ok"}

    @app.get("/api/v1/workspace")
    async def workspace(request: Request):
        db = request.app.state.db
        return {
            "active_enquiries": await db.enquiries.count_documents(scoped(status={"$ne": "Lost"})),
            "qualified_enquiries": await db.enquiries.count_documents(scoped(status="Qualified")),
            "scheduled_drives": await db.drives.count_documents(scoped(status="Scheduled")),
        }

    @app.get("/api/v1/enquiries")
    async def enquiries(request: Request, status: Status | None = None, limit: Annotated[int, Query(ge=1, le=100)] = 50):
        where = scoped(**({"status": status} if status else {}))
        cursor = request.app.state.db.enquiries.find(where).sort([("created_at", -1), ("id", -1)]).limit(limit)
        return [public(record) async for record in cursor]

    @app.post("/api/v1/enquiries", status_code=201)
    async def create_enquiry(data: Enquiry, request: Request):
        record = scoped(
            **data.model_dump(), id=str(uuid4()), status="New", note="",
            revision=1, created_at=datetime.now(UTC),
        )
        await request.app.state.db.enquiries.insert_one(record)
        return public(record)

    @app.patch("/api/v1/enquiries/{enquiry_id}")
    async def update_enquiry(enquiry_id: str, data: EnquiryUpdate, request: Request):
        if data.status in {"Qualified", "Lost"} and not data.note:
            raise HTTPException(422, "Add a qualification note or loss reason.")
        collection = request.app.state.db.enquiries
        record = await collection.find_one_and_update(
            scoped(id=enquiry_id, revision=data.revision),
            {"$set": {"status": data.status, "note": data.note}, "$inc": {"revision": 1}},
            return_document=True,
        )
        if record:
            return public(record)
        if not await collection.find_one(scoped(id=enquiry_id)):
            raise HTTPException(404, "Enquiry unavailable.")
        raise HTTPException(409, "This enquiry changed. Refresh and review the latest revision.")

    @app.get("/api/v1/test-drives")
    async def list_drives(request: Request):
        cursor = request.app.state.db.drives.find(scoped()).sort([("start", -1), ("id", -1)]).limit(100)
        return [public(record) async for record in cursor]

    @app.post("/api/v1/test-drives", status_code=201)
    async def schedule_drive(data: Drive, request: Request):
        db = request.app.state.db
        enquiry = await db.enquiries.find_one(scoped(id=data.enquiry_id))
        if not enquiry:
            raise HTTPException(404, "Enquiry unavailable.")
        if enquiry["status"] == "Lost":
            raise HTTPException(409, "Reopen this enquiry before scheduling a test drive.")
        if data.start.astimezone(ZONE).date() < datetime.now(ZONE).date():
            raise HTTPException(422, "Choose today or a future day.")
        record = scoped(
            **data.model_dump(), id=str(uuid4()), customer=enquiry["name"], model=enquiry["model"],
            demonstrator=MODELS[enquiry["model"]], status="Scheduled", created_at=datetime.now(UTC),
        )
        try:
            await db.drives.insert_one(record)
        except DuplicateKeyError as exc:
            raise HTTPException(409, "The advisor or demonstrator is already booked for that slot.") from exc
        return public(record)

    @app.post("/api/v1/test-drives/{drive_id}/cancel")
    async def cancel_drive(drive_id: str, request: Request):
        collection = request.app.state.db.drives
        record = await collection.find_one_and_update(
            scoped(id=drive_id, status="Scheduled"),
            {"$set": {"status": "Cancelled", "cancelled_at": datetime.now(UTC)}},
            return_document=True,
        )
        record = record or await collection.find_one(scoped(id=drive_id))
        if not record:
            raise HTTPException(404, "Test drive unavailable.")
        return public(record)

    return app


app = create_app()
