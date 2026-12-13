"""Add search keys to existing records in one explicitly selected workspace."""

import argparse
import asyncio

from pymongo import AsyncMongoClient, UpdateOne

from .settings import database_settings
from .worklist_search import FIELDS, search_fields


async def backfill(organization, branch):
    uri, database_name = database_settings()
    scope = {"organization_id": organization, "branch_id": branch}
    async with AsyncMongoClient(uri, tz_aware=True) as client:
        db = client[database_name] if database_name else client.get_default_database(default="fieldwork_auto")
        for name, fields in FIELDS.items():
            collection = db[name]
            count = 0
            lookup = {**scope, "search_version": {"$exists": False}}
            commands = []
            cursor = collection.find(lookup, {field: 1 for field in ("id", *fields)}).batch_size(200)
            async for row in cursor:
                # Source conditions prevent replaying old PII after a concurrent redaction.
                latest = {**lookup, "_id": row["_id"], **{key: row.get(key) for key in fields}}
                commands.append(UpdateOne(latest, {"$set": search_fields(name, row)}))
                if len(commands) == 200:
                    result = await collection.bulk_write(commands, ordered=False)
                    count += result.modified_count
                    commands.clear()
            if commands:
                result = await collection.bulk_write(commands, ordered=False)
                count += result.modified_count
            print(f"{name}: {count} records indexed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization", required=True)
    parser.add_argument("--branch", required=True)
    options = parser.parse_args()
    asyncio.run(backfill(options.organization, options.branch))
