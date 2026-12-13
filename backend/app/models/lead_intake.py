from typing import Literal

from ..workspace import Text
from .sales import Contact


class ProviderLead(Contact):
    name: Text
    model: Text
    source: Literal["Website", "Referral"]
    company: Text | None = None
    preferred_language: Text | None = None
