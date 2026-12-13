from ..workspace import Note, Text
from .commercial import Input


class OwnershipTransfer(Input):
    customer_id: Text
    evidence_reference: Text
    reason: Note
