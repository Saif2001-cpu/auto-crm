"""Search keys shared by write paths, worklists, and maintenance."""

import re
import unicodedata

FIELDS = {
    "enquiries": ("name", "phone", "email", "model"),
    "customers": ("name", "phone", "email"),
    "drives": ("customer", "model", "advisor", "demonstrator"),
    "stock": ("stock_number", "model", "colour"),
    "deals": ("model", "owner"),
    "bookings": ("buyer_name", "model"),
}
SEARCH_FIELDS = {"search_keys", "search_version"}


def folded(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def search_term(value):
    normalized = folded(value)
    if re.fullmatch(r"[+0-9 ()-]+", normalized) and any(char.isdigit() for char in normalized):
        return re.sub(r"[^0-9]", "", normalized) or normalized
    return normalized


def search_fields(collection, record):
    keys = {folded(record["id"])}
    for field in FIELDS[collection]:
        value = record.get(field)
        if not value:
            continue
        normalized = folded(value)
        if not normalized:
            continue
        keys.add(normalized)
        if field in {"name", "customer", "buyer_name", "model", "owner", "advisor"}:
            keys.update(normalized.split())
        if field == "phone":
            digits = search_term(value)
            if digits:
                keys.add(digits)
    return {"search_keys": sorted(keys), "search_version": 1}


def searchable(collection, record):
    return record | search_fields(collection, record)
