from datetime import date

from ..workspace import Text
from .commercial import Input


class WarrantyMilestone(Input):
    expires_on: date
    evidence_reference: Text
