from fastapi import APIRouter

from ..models.funding import FundingApproval
from ..services.funding import approve_funding
from .dependencies import Database, Tag

router = APIRouter(prefix="/api/v1")


@router.put("/bookings/{booking_id}/funding")
async def funding_approval(booking_id: str, data: FundingApproval, db: Database, tag: Tag):
    return await approve_funding(db, booking_id, data, tag)
