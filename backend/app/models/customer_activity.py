from datetime import datetime
from typing import Literal

from pydantic import model_validator

from ..workspace import Note
from .commercial import Input


class CustomerActivity(Input):
    kind: Literal["Customer note", "Customer follow-up"]
    note: Note
    due_at: datetime | None = None

    @model_validator(mode="after")
    def require_follow_up_time(self):
        if self.kind == "Customer follow-up" and (not self.due_at or self.due_at.utcoffset() is None):
            raise ValueError("Enter a follow-up time with a timezone.")
        if self.kind == "Customer note" and self.due_at is not None:
            raise ValueError("Add a follow-up to record a due time.")
        return self


class CompleteFollowUp(Input):
    resolution: Note
