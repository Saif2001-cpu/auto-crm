from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..workspace import Note, Text

Amount = Annotated[Decimal, Field(ge=0, max_digits=13, decimal_places=2, allow_inf_nan=False)]


PositiveAmount = Annotated[Decimal, Field(gt=0, max_digits=13, decimal_places=2, allow_inf_nan=False)]


CURRENCY = "INR"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuoteInput(Input):
    valid_until: date
    registration: Amount | None = None
    insurance: Amount = Decimal(0)
    accessories: Amount = Decimal(0)
    discount: Amount = Decimal(0)


class Evidence(Input):
    reference: Note


class Reason(Input):
    reason: Note


class Deposit(Input):
    reference: Text
    amount: PositiveAmount
    source: Literal["Manual cashier record", "Manual bank record"]
    expectation_id: Text | None = None


class ReceiptInput(Deposit):
    deal_id: Text


class PaymentExpectation(Input):
    deal_id: Text
    reference: Text
    amount: PositiveAmount
    status: Literal["Expected", "Pending verification"]


class Waiver(Input):
    deal_id: Text
    reason: Note


class BookingInput(Input):
    quote_id: Text
    buyer_name: Text
    requested_delivery: date | None = None
    payment_mode: Literal["Bank transfer", "Card", "Cash", "Financing"]
    finance_required: bool = False
    trade_in_required: bool = False
    unit_id: Text | None = None
    unit_ids: Annotated[list[Text], Field(max_length=50)] = []

    @model_validator(mode="after")
    def distinct_units(self):
        if (self.unit_id and self.unit_ids) or len(set(self.unit_ids)) != len(self.unit_ids):
            raise ValueError("Supply each selected unit once")
        return self


class AllocationInput(Input):
    unit_id: Text


class RefundInput(Input):
    status: Literal["Failed", "Verified"]
    reference: Text
    reason: Note


BOOKING_OPEN = {"Confirmed", "Partially delivered"}
