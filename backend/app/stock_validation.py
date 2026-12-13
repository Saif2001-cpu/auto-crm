from datetime import datetime
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ValidationError

from .commands import now
from .settings import setting
from .workspace import Text, scoped


class Verification(BaseModel):
    stock_number: Text
    source_version: Text
    available: bool
    valid_until: datetime


def unavailable(message, status=409):
    return HTTPException(status, {"code": "stock_revalidation", "message": message})


async def verify_stock(stock):
    if stock.get("inventory_source") != "Dealer-management provider":
        return {}
    endpoint = setting("DMS_VERIFY_ENDPOINT")
    token = setting("DMS_VERIFY_TOKEN")
    if not endpoint or not token:
        raise unavailable("Live stock verification is unavailable. Retry or leave allocation pending.", 503)
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise unavailable("The live stock verifier requires a configured HTTPS endpoint.", 503)
    version = stock.get("source_version")
    if not version:
        raise unavailable("Refresh this unit from the dealership system before allocating it.")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(3), follow_redirects=False) as client:
            response = await client.post(endpoint, json={
                **scoped(), "stock_number": stock["stock_number"], "source_version": version,
            }, headers={"Authorization": "Bearer " + token})
            if response.status_code in {404, 409, 412}:
                raise unavailable("The dealership system reports that this unit is unavailable or changed.")
            response.raise_for_status()
            result = Verification.model_validate(response.json())
    except (httpx.HTTPError, ValidationError, ValueError) as exc:
        raise unavailable("The dealership system could not verify this unit. Try again or leave allocation pending.", 503) from exc
    if (not result.available or result.stock_number != stock["stock_number"] or result.source_version != version
            or not result.valid_until.tzinfo or result.valid_until <= now()):
        raise unavailable("The dealership system could not confirm this version of the unit. Refresh inventory.")
    return {"source_version": version, "source_verified_at": now(), "source_valid_until": result.valid_until}
