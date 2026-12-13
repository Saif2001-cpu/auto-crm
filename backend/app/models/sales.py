import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from ..workspace import (
    PILOT_ADVISOR,
    Advisor,
    Text,
)

Phone = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\+?[0-9][0-9 ()-]{6,22}[0-9]$")]


Email = Annotated[str, StringConstraints(strip_whitespace=True, max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")]


Status = Literal["New", "Contacted", "Qualified", "Lost", "Converted", "Transferred"]


class Contact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone: Phone | None = None
    email: Email | None = None

    @model_validator(mode="after")
    def require_contact(self):
        if not (self.phone or self.email):
            raise ValueError("Enter a phone number or email address")
        if self.phone and not 8 <= len(normalize_phone(self.phone)) <= 15:
            raise ValueError("Enter a phone number with 8 to 15 digits")
        return self


class CustomerChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: Text | None = None
    separate_customer: bool = False

    @model_validator(mode="after")
    def one_choice(self):
        if self.customer_id and self.separate_customer:
            raise ValueError("Choose an existing customer or a separate customer")
        return self


class Enquiry(Contact, CustomerChoice):
    name: Text
    model: Text
    source: Literal["Website", "Showroom", "Phone", "Referral"]
    source_reference: Text | None = None
    owner: Advisor | None = PILOT_ADVISOR
    company: Text | None = None
    fleet_account_id: Text | None = None
    preferred_language: Text | None = None
    purchase_timeframe: Text | None = None
    powertrain: Literal["Petrol", "Diesel", "Electric", "Hybrid", "Any"] | None = None
    finance_interest: bool = False
    trade_in_interest: bool = False
    budget_min: Annotated[Decimal, Field(ge=0, max_digits=13, decimal_places=2)] | None = None
    budget_max: Annotated[Decimal, Field(ge=0, max_digits=13, decimal_places=2)] | None = None

    @model_validator(mode="after")
    def budget_order(self):
        if self.budget_min is not None and self.budget_max is not None and self.budget_min > self.budget_max:
            raise ValueError("The upper budget must be at least the lower budget")
        return self


def normalize_phone(phone):
    return re.sub(r"[^0-9]", "", phone)


class EnquiryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["New", "Contacted", "Qualified", "Lost"]
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""
    revision: int = Field(ge=1)


class ImportedEnquiry(Enquiry):
    received_at: datetime | None = None

    @model_validator(mode="after")
    def validate_received_at(self):
        if self.received_at is not None and (
            self.received_at.utcoffset() is None or self.received_at > datetime.now(UTC)
        ):
            raise ValueError("Use an ISO timestamp with a timezone at or before the current time.")
        return self
