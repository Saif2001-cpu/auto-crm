from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query

from ..models.reporting import ReportMeasure, SalesFilters
from ..services import reports
from ..services.reconciliation_report import reconciliation_report
from .dependencies import Database

router = APIRouter(prefix="/api/v1/reports")


@router.get("/sales")
async def sales_report(db: Database, filters: Annotated[SalesFilters, Query()]):
    return await reports.sales_report(db, filters)


@router.get("/sales/{snapshot_id}/{measure}")
async def report_records(db: Database, snapshot_id: str, measure: ReportMeasure,
                         offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 25):
    return await reports.report_records(db, snapshot_id, measure, offset, limit)

@router.get("/reconciliation")
async def reconciliation(db: Database, start: date | None = None, end: date | None = None):
    return await reconciliation_report(db, start, end)
