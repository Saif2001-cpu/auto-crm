from typing import Annotated

from fastapi import Depends, Header, Request
from pymongo.asynchronous.database import AsyncDatabase


def request_database(request: Request) -> AsyncDatabase:
    return request.app.state.db


Database = Annotated[AsyncDatabase, Depends(request_database)]
Tag = Annotated[str, Header(alias="If-Match", pattern=r'^"[1-9][0-9]*"$')]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=100)]
