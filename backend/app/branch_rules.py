from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pymongo.errors import DuplicateKeyError

from .catalogue import branch_variants
from .commands import check_revision, event, revise, transaction
from .settings import deployment_mode
from .workspace import (
    PILOT_ADVISORS,
    ZONE,
    Advisor,
    Text,
    current_actor,
    new_record,
    scoped,
)

router = APIRouter(prefix="/api/v1")
Money = Annotated[Decimal, Field(ge=0, max_digits=13, decimal_places=2, allow_inf_nan=False)]
Percent = Annotated[Decimal, Field(ge=0, le=100, decimal_places=4, allow_inf_nan=False)]
Tag = Annotated[str, Header(alias="If-Match", pattern=r'^"(0|[1-9][0-9]*)"$')]


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timezone: Text = ZONE.key
    weekdays: Annotated[set[Annotated[int, Field(ge=0, le=6)]], Field(min_length=1, max_length=7)] = {0, 1, 2, 3, 4}
    opens_at: time = time(9)
    closes_at: time = time(18)
    intake_assignment: Literal["Manual", "Team queue", "Rotation"] = "Manual"
    advisors: Annotated[list[Advisor], Field(max_length=100)] = Field(default_factory=lambda: list(PILOT_ADVISORS))
    rotation_advisors: Annotated[list[Advisor], Field(max_length=100)] = []
    drive_locations: Annotated[list[Text], Field(min_length=1, max_length=30)] = ["Indiranagar showroom", "Home test drive"]
    late_drive_cancellation_minutes: Annotated[int, Field(ge=0, le=1440)] = 0
    first_contact_minutes: Annotated[int, Field(ge=1, le=1440)] = 30
    satisfaction_business_days: Annotated[int, Field(ge=1, le=30)] = 2
    advisor_discount_limit: Money = Decimal("25000.00")
    reviewer_discount_limit: Money | None = None
    registration_rate_percent: Percent | None = None
    tax_rate_percent: Percent | None = None
    quote_charge_reference: Text | None = None
    separate_quote_approver: bool = True
    max_quote_valid_days: Annotated[int, Field(ge=1, le=365)] = 365
    minimum_deposit: Money = Decimal("25000.00")
    deposit_waiver_allowed: bool = True
    waivable_delivery_checks: set[Literal["registration", "insurance"]] = {"registration", "insurance"}
    allowed_funding_arrangements: set[Literal["Funding undertaking", "Approved credit"]] = {
        "Funding undertaking", "Approved credit",
    }
    stock_max_age_seconds: Annotated[int, Field(ge=60, le=86400)] = 900
    archive_recovery_days: Annotated[int, Field(ge=1, le=365)] = 30

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise ValueError("Choose an IANA time zone") from None
        return value

    @model_validator(mode="after")
    def valid_hours(self):
        if len({advisor.casefold() for advisor in self.advisors}) != len(self.advisors):
            raise ValueError("List each branch advisor once")
        if len({location.casefold() for location in self.drive_locations}) != len(self.drive_locations):
            raise ValueError("List each test-drive location once")
        if self.reviewer_discount_limit is not None and self.reviewer_discount_limit < self.advisor_discount_limit:
            raise ValueError("The reviewer discount limit must be at least the advisor limit")
        if (self.registration_rate_percent is not None or self.tax_rate_percent is not None) and not self.quote_charge_reference:
            raise ValueError("Record the approved reference for configured quote charges")
        if (len(set(self.rotation_advisors)) != len(self.rotation_advisors)
                or not set(self.rotation_advisors) <= set(self.advisors)
                or (self.intake_assignment == "Rotation" and not self.rotation_advisors)):
            raise ValueError("Choose distinct active branch advisors for intake rotation")
        if self.opens_at.tzinfo or self.closes_at.tzinfo or self.opens_at >= self.closes_at:
            raise ValueError("Business hours must be local times with opening before closing")
        return self

    @property
    def zone(self):
        return ZoneInfo(self.timezone)


async def branch_rules(db, session=None, branch=None):
    scope = scoped(id="active", **({"branch_id": branch} if branch else {}))
    row = await db.branch_rules.find_one(scope, session=session)
    if row:
        return Rules.model_validate(row["settings"]), row["revision"]
    return (Rules(advisors=[], drive_locations=["Showroom", "Home test drive"])
            if deployment_mode() == "production" else Rules()), 0


async def verify_advisors(db, names, session=None, branch=None):
    if not names:
        return
    rules, _ = await branch_rules(db, session, branch)
    if not set(names) <= set(rules.advisors):
        raise HTTPException(422, "Choose advisors from the active roster for this branch.")


@router.get("/workspace/options")
async def workspace_options(request: Request):
    db = request.app.state.db
    rules, _ = await branch_rules(db)
    variants = await branch_variants(db)
    return {"advisors": rules.advisors, "intake_assignment": rules.intake_assignment, "timezone": rules.timezone,
            "drive_locations": rules.drive_locations, "opens_at": rules.opens_at, "closes_at": rules.closes_at,
            "workshop_confirms_capacity": deployment_mode() == "production",
            "variants": [{key: variant[key] for key in ("id", "colours", "active")} for variant in variants]}


def business_minutes(start, end, rules=None):
    rules = rules or Rules()
    if start >= end:
        return 0
    first, last = start.astimezone(rules.zone), end.astimezone(rules.zone)
    day = first.date()

    def minutes_on(date):
        if date.weekday() not in rules.weekdays:
            return 0
        opens = datetime.combine(date, rules.opens_at, rules.zone)
        closes = datetime.combine(date, rules.closes_at, rules.zone)
        return max((min(last, closes) - max(first, opens)).total_seconds() / 60, 0)

    minutes = minutes_on(day)
    if last.date() != day:
        minutes += minutes_on(last.date())
        whole, remainder = divmod((last.date() - day).days - 1, 7)
        workdays = whole * len(rules.weekdays) + sum(
            (day.weekday() + offset) % 7 in rules.weekdays for offset in range(1, remainder + 1)
        )
        daily = datetime.combine(day, rules.closes_at) - datetime.combine(day, rules.opens_at)
        minutes += workdays * daily.total_seconds() / 60
    return minutes


def business_due(start, days, rules):
    due = start.astimezone(rules.zone).date()
    while days:
        due += timedelta(days=1)
        if due.weekday() in rules.weekdays:
            days -= 1
    return due


@router.get("/branch-rules")
async def get_branch_rules(request: Request, response: Response):
    rules, revision = await branch_rules(request.app.state.db)
    response.headers["ETag"] = f'"{revision}"'
    return {"revision": revision, **rules.model_dump(mode="json")}


@router.put("/branch-rules")
async def save_branch_rules(data: Rules, request: Request, response: Response, tag: Tag):
    db = request.app.state.db

    async def save(session):
        row = await db.branch_rules.find_one(scoped(id="active"), session=session)
        check_revision(row or {"revision": 0}, tag)
        settings = data.model_dump(mode="json")
        if row:
            updated = await revise(db.branch_rules, row, {"settings": settings}, session)
        else:
            updated = new_record(settings=settings, revision=1) | {"id": "active"}
            await db.branch_rules.insert_one(updated, session=session)
        await event(db, "branch.rules_changed", "active", current_actor.get(), session,
                    policy_revision=updated["revision"])
        return updated["revision"]

    try:
        revision = await transaction(db, save)
    except DuplicateKeyError as exc:
        raise HTTPException(412, "Branch rules changed. Reload and review the current version.") from exc
    response.headers["ETag"] = f'"{revision}"'
    return {"revision": revision, **data.model_dump(mode="json")}
