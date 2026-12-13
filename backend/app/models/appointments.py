from datetime import datetime, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..workspace import (
    Advisor,
    Note,
    Text,
)

ACTIVE = ["Scheduled", "Checked in"]


SLOT = timedelta(minutes=30)


LOCATION = "Indiranagar showroom"


DriveStatus = Literal["Scheduled", "Checked in", "Completed", "Cancelled", "No-show"]


class Slot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    advisor: Advisor
    start: datetime | None = None
    local_start: datetime | None = None
    location: Text | None = None
    attendee_count: Annotated[int, Field(ge=1, le=25)] | None = None
    demonstrator_ids: Annotated[list[Text], Field(max_length=5)] | None = None
    additional_advisors: Annotated[list[Advisor], Field(max_length=2)] | None = None

    @model_validator(mode="after")
    def validate_start_format(self):
        if self.start and not self.local_start and self.start.utcoffset() is not None:
            return self
        if self.local_start and not self.start and self.local_start.tzinfo is None:
            return self
        raise ValueError("Supply an offset-aware start or a branch-local start.")


class Drive(Slot):
    enquiry_id: Text | None = None
    deal_id: Text | None = None

    @model_validator(mode="after")
    def validate_record(self):
        if bool(self.enquiry_id) == bool(self.deal_id):
            raise ValueError("Choose one enquiry or deal for the test drive.")
        return self


class Reschedule(Slot):
    reason: Note


class SafetyCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    checks_confirmed: Literal[True]


class Outcome(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["Completed", "No-show"]
    feedback: Note
    objections: Annotated[str, Field(max_length=1000)] = ""
    next_action: Note
