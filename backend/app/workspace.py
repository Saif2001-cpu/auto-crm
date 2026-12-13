from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Annotated
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import StringConstraints

from .worklist_search import SEARCH_FIELDS

SCOPE = {"organization_id": "horizon-motors", "branch_id": "indiranagar"}
current_scope = ContextVar("fieldwork_scope", default=SCOPE)
current_actor = ContextVar("fieldwork_actor", default="local-development")
request_id = ContextVar("fieldwork_request_id", default=None)
ZONE = ZoneInfo("Asia/Kolkata")
PILOT_ADVISOR = "Maya Rao"
PILOT_ADVISORS = (PILOT_ADVISOR, "Arjun Mehta")
MODELS = {"Vela VX AT": "DEMO-V1", "Terra EV Long Range": "DEMO-E1"}
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Advisor = Text


def scoped(**fields):
    return {**current_scope.get(), **fields}


def public(record):
    return {key: value for key, value in record.items() if key not in {"_id", *SCOPE, *SEARCH_FIELDS}}


def new_record(**fields):
    return scoped(id=str(uuid4()), schema_version=1, created_at=datetime.now(UTC), **fields)
