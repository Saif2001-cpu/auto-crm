from typing import Annotated

from fastapi import APIRouter, Header, Query, Response

from ..controllers.dependencies import Database
from ..models.sales import Contact, CustomerChoice, Enquiry, EnquiryUpdate, Status
from ..services import sales as service
from ..workspace import Text

router = APIRouter(prefix="/api/v1")


@router.get("/customers")
async def list_customers(db: Database, q: Text | None = None, after: Text | None = None):
    return await service.list_customers(db, q, after)


@router.post("/customers/matches")
async def find_customers(data: Contact, db: Database):
    return await service.find_customers(db, data)


@router.get("/customers/{customer_id}")
async def customer_history(customer_id: str, db: Database):
    return await service.customer_history(db, customer_id)


@router.post("/enquiries", status_code=201)
async def create_enquiry(data: Enquiry, db: Database, response: Response):
    record = await service.create_enquiry(db, data)
    response.headers["ETag"] = f'"{record["revision"]}"'
    return record


@router.get("/enquiries/{enquiry_id}")
async def get_enquiry(enquiry_id: str, db: Database, response: Response):
    record = await service.get_enquiry(db, enquiry_id)
    response.headers["ETag"] = f'"{record["revision"]}"'
    return record


@router.post("/enquiries/{enquiry_id}/convert")
async def convert_enquiry(
    enquiry_id: str,
    data: CustomerChoice,
    db: Database,
    if_match: Annotated[str, Header(pattern=r'^"[1-9][0-9]*"$')],
    idempotency_key: Annotated[str, Header(min_length=1, max_length=120)],
):
    return await service.convert_enquiry(db, enquiry_id, data, if_match, idempotency_key)


@router.get("/workspace")
async def workspace(db: Database):
    return await service.workspace(db)


@router.get("/enquiries")
async def enquiries(db: Database, status: Status | None = None, limit: Annotated[int, Query(ge=1, le=100)] = 50):
    return await service.enquiries(db, status, limit)


@router.patch("/enquiries/{enquiry_id}")
async def update_enquiry(enquiry_id: str, data: EnquiryUpdate, db: Database, response: Response):
    record = await service.update_enquiry(db, enquiry_id, data)
    response.headers["ETag"] = f'"{record["revision"]}"'
    return record
