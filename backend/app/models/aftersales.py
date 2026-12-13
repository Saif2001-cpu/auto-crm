from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from ..models.commercial import Input
from ..workspace import Note, Text


class Satisfaction(Input):
    feedback: Note
    category: Literal["Satisfied", "General concern", "Quality concern", "Safety concern"]
    resolution: Note | None = None
    follow_up_due: date | None = None

    @model_validator(mode="after")
    def require_action(self):
        if self.category != "Satisfied" and not (self.follow_up_due or self.resolution):
            raise ValueError("Resolve the concern or record a follow-up date")
        return self


class ServiceRequest(Input):
    ownership_id: Text
    preferred_at: datetime
    concern: Note

    @field_validator("preferred_at")
    @classmethod
    def has_timezone(cls, value):
        if not value.tzinfo:
            raise ValueError("Include the appointment timezone")
        return value


class ServiceUpdate(Input):
    status: Literal["Confirmed", "Attended", "Completed", "Cancelled", "No-show"]
    source_reference: Text
    odometer_km: Annotated[int, Field(ge=0, le=2000000)] | None = None
    next_due: date | None = None
    schedule_reference: Text | None = None

    @model_validator(mode="after")
    def require_schedule_source(self):
        if self.next_due and not self.schedule_reference:
            raise ValueError("Provide the source of the next service date")
        return self


class RetentionInput(Input):
    kind: Literal["Insurance renewal", "Upgrade enquiry"]
    reason: Note
    channel: Literal["Phone", "Email", "Messaging"]
    milestone_source: Literal["Ownership", "Warranty"] = "Ownership"
