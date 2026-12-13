from datetime import date
from typing import Literal

from ..workspace import Text
from .commercial import Input, PositiveAmount


class FundingApproval(Input):
    kind: Literal["Funding undertaking", "Approved credit"]
    amount: PositiveAmount
    valid_until: date
    reference: Text
