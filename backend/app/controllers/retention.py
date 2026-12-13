from fastapi import APIRouter, Request

from ..jobs import actor_grant
from ..models.retention import WarrantyMilestone
from ..policy import advisor_scope
from ..services import retention_messages
from .dependencies import Database, Tag

router = APIRouter(prefix="/api/v1")


@router.put("/ownerships/{ownership_id}/warranty")
async def warranty(ownership_id: str, data: WarrantyMilestone, db: Database, tag: Tag):
    return await retention_messages.warranty_milestone(db, ownership_id, data, tag)


@router.get("/aftersales/retention")
async def retention(db: Database):
    return await retention_messages.list_retention(db)


@router.post("/aftersales/retention/{retention_id}/send", status_code=202)
async def send(retention_id: str, request: Request, db: Database):
    return await retention_messages.queue_message(db, retention_id, {**actor_grant(request), "advisor_scope": advisor_scope()})
