from fastapi import APIRouter

from .dependencies import Database

router = APIRouter(prefix="/api/v1")


@router.get("/health/live")
async def live():
    return {"status": "ok"}

@router.get("/health")
@router.get("/health/ready")
async def health(db: Database):
    await db.command("ping")
    return {"status": "ok"}
