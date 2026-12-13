from typing import Literal

from fastapi import APIRouter, Response
from fastapi.responses import HTMLResponse

from ..controllers.dependencies import Database, Key, Tag
from ..models.commercial import (
    AllocationInput,
    BookingInput,
    Deposit,
    Evidence,
    PaymentExpectation,
    QuoteInput,
    Reason,
    ReceiptInput,
    RefundInput,
    Waiver,
)
from ..services import bookings as booking_service
from ..services import payments, quotes
from ..views.commercial import quotation_html
from ..workspace import Text

router = APIRouter(prefix="/api/v1")


@router.get("/deals")
async def list_deals(db: Database, after: Text | None = None):
    return await quotes.list_deals(db, after)


@router.get("/deals/{deal_id}")
async def deal_details(deal_id: str, db: Database, response: Response):
    record = await quotes.deal_details(db, deal_id)
    response.headers["ETag"] = f'"{record["revision"]}"'
    return record


@router.get("/deals/{deal_id}/quote-revisions")
async def list_quotes(deal_id: str, db: Database):
    return await quotes.list_quotes(db, deal_id)


@router.post("/deals/{deal_id}/quote-revisions", status_code=201)
async def create_quote(deal_id: str, data: QuoteInput, db: Database, tag: Tag):
    return await quotes.create_quote(db, deal_id, data, tag)


@router.get("/quotes/{quote_id}")
async def get_quote(quote_id: str, db: Database, response: Response):
    record = await quotes.get_quote(db, quote_id)
    response.headers["ETag"] = f'"{record["revision"]}"'
    return record


@router.post("/quotes/{quote_id}/{action}")
async def transition_quote(
    quote_id: str, action: Literal["submit", "approve", "reject", "issue", "accept"],
    data: Evidence, db: Database, tag: Tag,
):
    return await quotes.transition_quote(db, quote_id, action, data, tag)


@router.get("/deals/{deal_id}/receipts")
async def list_receipts(deal_id: str, db: Database):
    return await payments.list_receipts(db, deal_id)


@router.post("/receipt-expectations", status_code=201)
async def payment_expectation(data: PaymentExpectation, db: Database, key: Key):
    return await payments.payment_expectation(db, data, key)


@router.post("/receipts", status_code=201)
async def save_deposit(data: ReceiptInput, db: Database, key: Key):
    return await payments.save_deposit(db, data, key)


@router.post("/bookings/{booking_id}/receipts", status_code=201)
async def booking_receipt(booking_id: str, data: Deposit, db: Database, key: Key):
    return await payments.booking_receipt(db, booking_id, data, key)


@router.post("/deposit-waivers", status_code=201)
async def approve_waiver(data: Waiver, db: Database, key: Key):
    return await payments.approve_waiver(db, data, key)


@router.post("/bookings", status_code=201)
async def confirm_booking(data: BookingInput, db: Database, key: Key, tag: Tag):
    return await booking_service.confirm_booking(db, data, key, tag)


@router.get("/bookings")
async def bookings(db: Database, after: Text | None = None):
    return await booking_service.bookings(db, after)


@router.get("/bookings/{booking_id}")
async def booking_detail(booking_id: str, db: Database, response: Response):
    record = await booking_service.booking_detail(db, booking_id)
    response.headers["ETag"] = f'"{record["revision"]}"'
    return record


@router.get("/bookings/{booking_id}/allocations")
async def list_booking_allocations(booking_id: str, db: Database):
    return await booking_service.list_booking_allocations(db, booking_id)


@router.post("/bookings/{booking_id}/allocate")
async def allocate(booking_id: str, data: AllocationInput, db: Database, tag: Tag):
    return await booking_service.allocate(db, booking_id, data, tag)


@router.post("/bookings/{booking_id}/cancellation-request")
async def request_cancellation(booking_id: str, data: Reason, db: Database, tag: Tag):
    return await booking_service.request_cancellation(db, booking_id, data, tag)


@router.post("/bookings/{booking_id}/cancel")
async def approve_cancellation(booking_id: str, data: Reason, db: Database, tag: Tag, key: Key):
    return await booking_service.approve_cancellation(db, booking_id, data, tag, key)


@router.post("/bookings/{booking_id}/refund")
async def process_refund(booking_id: str, data: RefundInput, db: Database, key: Key):
    return await payments.process_refund(db, booking_id, data, key)


@router.post("/receipts/{receipt_id}/reverse")
async def reverse_receipt(receipt_id: str, data: Reason, db: Database, key: Key):
    return await payments.reverse_receipt(db, receipt_id, data, key)


@router.get("/quotes/{quote_id}/document", response_class=HTMLResponse)
async def quote_document(quote_id: str, db: Database):
    quote, customer = await quotes.quote_document(db, quote_id)
    html = quotation_html(quote, customer)
    return HTMLResponse(html, headers={
        "Content-Disposition": 'attachment; filename="fieldwork-quotation.html"',
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
    })
