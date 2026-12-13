from fastapi import APIRouter

from ..controllers.dependencies import Database, Tag
from ..models.appointments import Drive, DriveStatus, Outcome, Reschedule, SafetyCheck
from ..services import appointments as service

router = APIRouter(prefix="/api/v1/test-drives")


@router.get("")
async def list_drives(db: Database, status: DriveStatus | None = None):
    return await service.list_drives(db, status)


@router.post("", status_code=201)
async def schedule_drive(data: Drive, db: Database):
    return await service.schedule_drive(db, data)


@router.post("/{drive_id}/cancel")
async def cancel_drive(drive_id: str, db: Database):
    return await service.cancel_drive(db, drive_id)


@router.post("/{drive_id}/check-in")
async def check_in(drive_id: str, data: SafetyCheck, db: Database):
    return await service.check_in(db, drive_id, data)


@router.post("/{drive_id}/outcome")
async def record_outcome(drive_id: str, data: Outcome, db: Database):
    return await service.record_outcome(db, drive_id, data)


@router.post("/{drive_id}/reschedule")
async def reschedule_drive(drive_id: str, data: Reschedule, db: Database, tag: Tag):
    return await service.reschedule_drive(db, drive_id, data, tag)


@router.get("/{drive_id}")
async def get_drive(drive_id: str, db: Database):
    return await service.get_drive(db, drive_id)


@router.get("/{drive_id}/history")
async def drive_history(drive_id: str, db: Database):
    return await service.drive_history(db, drive_id)
