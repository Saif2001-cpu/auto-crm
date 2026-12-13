import os
from pathlib import Path

from dotenv import dotenv_values

ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"
LOCAL_MONGO = "mongodb://127.0.0.1:27017/?directConnection=true"


def setting(*names):
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    local = dotenv_values(ROOT_ENV)
    return next((local[name] for name in names if local.get(name)), None)


def deployment_mode():
    mode = setting("FIELDWORK_ENV") or "development"
    if mode not in {"development", "production"}:
        raise RuntimeError("Set FIELDWORK_ENV to development or production.")
    return mode


def database_settings(uri=None, database=None):
    mongo_uri = uri or setting("MONGO_URI", "MONGODB_URI")
    if not mongo_uri and deployment_mode() == "production":
        raise RuntimeError("Configure the MongoDB URI for production.")
    return (
        mongo_uri or LOCAL_MONGO,
        database or setting("MONGO_DATABASE", "MONGODB_DATABASE"),
    )
