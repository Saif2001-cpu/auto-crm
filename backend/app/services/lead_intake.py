import hashlib

from ..models.sales import Enquiry
from .sales import capture_enquiry


async def import_provider_lead(db, data, source_id, received_at):
    reference = "signed-lead:" + hashlib.sha256(source_id.encode()).hexdigest()
    enquiry = Enquiry.model_validate({
        **data.model_dump(exclude_unset=True), "source_reference": reference,
    })
    captured = await capture_enquiry(db, enquiry, received_at=received_at)
    return captured["id"]
