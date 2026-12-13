from typing import Literal

from fastapi import APIRouter

from ..controllers.dependencies import Key, Tag
from ..models.aftersales import (
    RetentionInput,
    Satisfaction,
    ServiceRequest,
    ServiceUpdate,
)
from ..services import aftersales as service
from ..workspace import Text
from .dependencies import Database

router = APIRouter(prefix="/api/v1")


@router.get("/ownerships")
async def ownerships(db: Database, customer_id: Text | None = None):
    return await service.ownerships(db, customer_id)


@router.get("/aftersales/tasks")
async def tasks(db: Database, status: Literal["Open", "Completed", "Escalated", "Cancelled"] | None = None):
    return await service.tasks(db, status)


@router.post("/aftersales/tasks/{task_id}/satisfaction")
async def satisfy(task_id: str, data: Satisfaction, db: Database, tag: Tag):
    return await service.satisfy(db, task_id, data, tag)


@router.get("/service-requests")
async def service_requests(db: Database):
    return await service.service_requests(db)


@router.post("/service-requests", status_code=201)
async def request_service(data: ServiceRequest, db: Database):
    return await service.request_service(db, data)


@router.post("/service-requests/{service_id}/status")
async def update_service(service_id: str, data: ServiceUpdate, db: Database, tag: Tag):
    return await service.update_service(db, service_id, data, tag)


@router.post("/ownerships/{owned_id}/retention", status_code=201)
async def plan_retention(owned_id: str, data: RetentionInput, db: Database, key: Key):
    return await service.plan_retention(db, owned_id, data, key)


@router.get("/service-requests/{service_id}/history")
async def service_history(service_id: str, db: Database):
    return await service.service_history(db, service_id)
