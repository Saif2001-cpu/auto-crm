from fastapi import APIRouter

from ..services.overview import workspace_actions
from .dependencies import Database

router = APIRouter(prefix="/api/v1/workspace")


@router.get("/actions")
async def actions(db: Database):
    return await workspace_actions(db)
