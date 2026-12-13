from fastapi import APIRouter, Response

from ..models.customer_activity import CompleteFollowUp, CustomerActivity
from ..models.ownership import OwnershipTransfer
from ..services import customer_activity, ownership
from .dependencies import Database, Key, Tag

router = APIRouter(prefix="/api/v1")


@router.get("/customers/{customer_id}/activities")
async def list_customer_activity(customer_id: str, db: Database):
    return await customer_activity.list_customer_activity(db, customer_id)


@router.post("/customers/{customer_id}/activities", status_code=201)
async def record_customer_activity(customer_id: str, data: CustomerActivity, db: Database):
    return await customer_activity.record_customer_activity(db, customer_id, data)


@router.post("/customers/{customer_id}/activities/{activity_id}/complete")
async def complete_customer_follow_up(customer_id: str, activity_id: str, data: CompleteFollowUp, db: Database, tag: Tag):
    return await customer_activity.complete_customer_follow_up(db, customer_id, activity_id, data, tag)


@router.get("/ownerships/{ownership_id}")
async def get_ownership(ownership_id: str, db: Database, response: Response):
    record = await ownership.get_ownership(db, ownership_id)
    response.headers["ETag"] = f'"{record["revision"]}"'
    return record


@router.post("/ownerships/{ownership_id}/transfer", status_code=201)
async def transfer_ownership(ownership_id: str, data: OwnershipTransfer, db: Database, tag: Tag, key: Key):
    return await ownership.transfer_ownership(db, ownership_id, data, tag, key)
