from ..models.appointments import LOCATION, SLOT
from ..workspace import ZONE, public


def drive_view(record):
    return {
        "end": record["start"] + SLOT, "timezone": ZONE.key, "location": LOCATION, "revision": 1,
        **{key: value for key, value in public(record).items() if key != "resource_keys"},
    }
