from ..branch_rules import Rules, business_minutes
from ..commands import now
from ..workspace import public


def customer_view(record):
    return {key: value for key, value in public(record).items() if key not in {"phone_key", "email_key"}}


def enquiry_view(record, rules=None):
    rules = rules or Rules()
    fields = {key: value for key, value in public(record).items()
              if key not in {"source_payload", "conversion_payload", "conversion_result"}}
    for key in ("budget_min", "budget_max"):
        if key in fields:
            fields[key] = format(fields[key].to_decimal(), ".2f")
    intake = record.get("received_at") or record.get("created_at")
    fields["response_overdue"] = bool(
        record.get("status") in {"New", "Contacted", "Qualified"} and not record.get("first_contact_at") and
        intake and business_minutes(intake, now(), rules) > rules.first_contact_minutes
    )
    return fields
