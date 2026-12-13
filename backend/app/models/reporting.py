from datetime import date
from typing import Literal

from pydantic import BaseModel

from ..workspace import Advisor, Text

ReportMeasure = Literal["enquiries", "confirmations", "cancellations", "delivered", "drive_attendance", "response_sla"]


class SalesFilters(BaseModel):
    start: date | None = None
    end: date | None = None
    model: Text | None = None
    advisor: Advisor | None = None
    source: Literal["Website", "Showroom", "Phone", "Referral"] | None = None
    customer_type: Literal["Retail", "Fleet"] | None = None
    cutoff: date | None = None
