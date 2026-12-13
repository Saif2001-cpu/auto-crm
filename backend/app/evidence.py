import asyncio
import hashlib
import re
import struct
from datetime import timedelta
from pathlib import PurePath
from secrets import token_urlsafe
from typing import Annotated, Literal

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from .commands import event, load, now, render_record, touch_customer, transaction
from .policy import has_permission
from .settings import setting
from .workspace import Text, current_actor, new_record, scoped

router = APIRouter(prefix="/api/v1")
Category = Literal["Finance", "Delivery", "Commercial"]
LIMIT = 5 * 1024 * 1024
FILE_TYPES = {
    "application/pdf": (b"%PDF-", ".pdf"),
    "image/jpeg": (b"\xff\xd8\xff", ".jpg"),
    "image/png": (b"\x89PNG\r\n\x1a\n", ".png"),
}


class ObjectStorage:
    def __init__(self, bucket, kms_key, endpoint=None):
        self.bucket = bucket
        self.kms_key = kms_key
        self.client = boto3.client(
            "s3", endpoint_url=endpoint,
            config=Config(connect_timeout=4, read_timeout=15, retries={"max_attempts": 2}),
        )

    def put(self, key, content, mime):
        self.client.put_object(
            Bucket=self.bucket, Key=key, Body=content, ContentType=mime,
            ServerSideEncryption="aws:kms", SSEKMSKeyId=self.kms_key,
        )

    def read(self, key):
        result = self.client.get_object(Bucket=self.bucket, Key=key)
        with result["Body"] as body:
            return body.read(LIMIT + 1)

    def discard(self, key):
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def remove(self, key):
        pages = self.client.get_paginator("list_object_versions").paginate(Bucket=self.bucket, Prefix=key)
        versions = [
            version["VersionId"] for page in pages
            for version in page.get("Versions", []) + page.get("DeleteMarkers", [])
            if version["Key"] == key
        ]
        for version_id in versions:
            self.client.delete_object(Bucket=self.bucket, Key=key, VersionId=version_id)


def evidence_storage():
    bucket = setting("EVIDENCE_BUCKET")
    kms_key = setting("EVIDENCE_KMS_KEY")
    if not bucket or not kms_key:
        raise HTTPException(503, "Private evidence storage is unavailable.")
    return ObjectStorage(bucket, kms_key, setting("EVIDENCE_S3_ENDPOINT"))


def get_storage(request):
    configured = getattr(request.app.state, "evidence_storage", None)
    return configured if configured is not None else evidence_storage()


async def scan_content(content):
    host = setting("CLAMD_HOST")
    if not host:
        raise HTTPException(503, "Evidence scanning is unavailable.")
    writer = None
    try:
        async with asyncio.timeout(15):
            port = int(setting("CLAMD_PORT") or "3310")
            reader, writer = await asyncio.open_connection(host, port)
            writer.write(b"zINSTREAM\0")
            for offset in range(0, len(content), 64 * 1024):
                chunk = content[offset:offset + 64 * 1024]
                writer.write(struct.pack(">I", len(chunk)))
                writer.write(chunk)
                await writer.drain()
            writer.write(b"\x00\x00\x00\x00")
            await writer.drain()
            answer = await reader.readuntil(b"\0")
    except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
        raise HTTPException(503, "Evidence scanning is unavailable.") from None
    finally:
        if writer is not None:
            writer.close()
    if answer.endswith(b" FOUND\0"):
        raise HTTPException(422, "The upload did not pass the file scan.")
    if answer != b"stream: OK\0":
        raise HTTPException(503, "The file scan did not complete.")


def permitted(category, write=False):
    if not has_permission("documents.write" if write else "documents.read"):
        return False
    if category == "Finance":
        return has_permission("finance.write" if write else "finance.read")
    if category == "Delivery":
        return has_permission("delivery.write" if write else "delivery.evidence")
    return has_permission("sales.write" if write else "sales.read")


def fingerprint(content):
    return hashlib.sha256(content).hexdigest()


def public_evidence(record):
    return {key: value for key, value in render_record(record).items()
            if key not in {"object_key", "sha256"}}


async def evidence_record(db, evidence_id):
    record = await load(db.evidence, evidence_id)
    await load(db.bookings, record["booking_id"])
    if record.get("privacy_status", "Active") != "Active" or not permitted(record["category"]):
        raise HTTPException(404, "Evidence unavailable.")
    return record


@router.get("/bookings/{booking_id}/evidence")
async def list_evidence(booking_id: str, request: Request):
    db = request.app.state.db
    await load(db.bookings, booking_id)
    categories = [category for category in ("Finance", "Delivery", "Commercial") if permitted(category)]
    cursor = db.evidence.find(scoped(booking_id=booking_id, category={"$in": categories},
                                     privacy_status={"$nin": ["Archived", "Purging", "Purged"]})).sort("created_at", -1).limit(100)
    return [public_evidence(row) async for row in cursor]


@router.post("/bookings/{booking_id}/evidence", status_code=201)
async def upload_evidence(booking_id: str, request: Request, category: Category, filename: Text = Query()):
    db = request.app.state.db
    booking = await load(db.bookings, booking_id)
    if not permitted(category, write=True):
        raise HTTPException(403, "This evidence category is unavailable.")
    await load(db.customers, booking["customer_id"])
    mime = request.headers.get("content-type", "").partition(";")[0].lower()
    if mime not in FILE_TYPES or filename != PurePath(filename).name or "\\" in filename:
        raise HTTPException(415, "Upload a PDF, PNG or JPEG with a valid filename.")
    prefix, extension = FILE_TYPES[mime]
    if PurePath(filename).suffix.lower() not in {extension, ".jpeg" if mime == "image/jpeg" else extension}:
        raise HTTPException(415, "The filename extension must match the uploaded file type.")
    buffer = bytearray()
    async for chunk in request.stream():
        if len(buffer) + len(chunk) > LIMIT:
            raise HTTPException(413, "Upload a file up to 5 MB.")
        buffer.extend(chunk)
    content = bytes(buffer)
    if not content.startswith(prefix):
        raise HTTPException(415, "The file contents do not match the selected type.")
    await scan_content(content)
    storage = get_storage(request)
    record = new_record(booking_id=booking_id, category=category, filename=filename,
                        mime=mime, size=len(content), sha256=fingerprint(content),
                        scanned_at=now(), uploaded_by=current_actor.get())
    record["object_key"] = "evidence/" + record["id"] + extension
    try:
        await run_in_threadpool(storage.put, record["object_key"], content, mime)
    except (BotoCoreError, ClientError, OSError):
        raise HTTPException(503, "Private evidence storage is unavailable.") from None

    async def persist(session):
        customer = await load(db.customers, booking["customer_id"], session)
        await touch_customer(db, customer, session)
        await db.evidence.insert_one(record, session=session)
        await event(db, "evidence.uploaded", record["id"], current_actor.get(), session, category=category)

    try:
        await transaction(db, persist)
    except Exception:
        # Ambiguous DB commits are resolved by checking the metadata before deleting the object.
        existing = await db.evidence.find_one(scoped(id=record["id"]), {"_id": 1})
        if not existing:
            await run_in_threadpool(getattr(storage, "discard", storage.remove), record["object_key"])
        raise
    return public_evidence(record)


@router.post("/evidence/{evidence_id}/ticket")
async def request_ticket(evidence_id: str, request: Request):
    db = request.app.state.db
    await evidence_record(db, evidence_id)
    token = token_urlsafe(32)
    token_id = fingerprint(token.encode())
    expires = now() + timedelta(seconds=90)
    await db.evidence_tickets.insert_one(new_record(
        token_id=token_id, evidence_id=evidence_id, actor=current_actor.get(), expires_at=expires,
    ))
    return {"ticket": token, "expires_at": expires}


@router.get("/evidence/{evidence_id}/download")
async def download_evidence(
    evidence_id: str, request: Request, ticket: Annotated[str, Header(alias="X-Download-Ticket", max_length=120)],
):
    db = request.app.state.db
    record = await evidence_record(db, evidence_id)
    lookup = scoped(
        token_id=fingerprint(ticket.encode()), evidence_id=evidence_id,
        actor=current_actor.get(), expires_at={"$gt": now()},
    )
    if not await db.evidence_tickets.find_one_and_delete(lookup):
        raise HTTPException(404, "Download authorization is unavailable or expired.")
    storage = get_storage(request)
    try:
        content = await run_in_threadpool(storage.read, record["object_key"])
    except (BotoCoreError, ClientError, OSError):
        raise HTTPException(503, "Private evidence storage is unavailable.") from None
    if len(content) != record["size"] or fingerprint(content) != record["sha256"]:
        raise HTTPException(503, "The stored evidence could not be verified.")
    safe_filename = re.sub(r"[^a-zA-Z0-9._ -]", "_", record["filename"])

    async def audit(session):
        await event(db, "evidence.downloaded", evidence_id, current_actor.get(), session, category=record["category"])

    await transaction(db, audit)
    return Response(content, media_type=record["mime"], headers={
        "Content-Disposition": f'attachment; filename="{safe_filename}"',
        "Content-Security-Policy": "sandbox; default-src 'none'",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    })
