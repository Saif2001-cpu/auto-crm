import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient

from app.main import ZONE, create_app


@pytest.fixture
def api():
    uri = os.getenv("MONGO_TEST_URI")
    if not uri:
        pytest.skip("Set MONGO_TEST_URI to run MongoDB integration tests")
    database = "fieldwork_test_" + uuid4().hex
    try:
        with TestClient(create_app(uri, database)) as client:
            yield client
    finally:
        with MongoClient(uri, serverSelectionTimeoutMS=3000) as client:
            client.drop_database(database)


def test_enquiry_revision_and_drive_slot_conflicts(api):
    enquiry = api.post("/api/v1/enquiries", json={
        "name": "Demo Buyer", "phone": "+91 90000 00000",
        "source": "Website", "model": "Vela VX AT",
    })
    assert enquiry.status_code == 201
    enquiry_id = enquiry.json()["id"]
    url = f"/api/v1/enquiries/{enquiry_id}"
    update = {"status": "Qualified", "note": "Automatic vehicle this month", "revision": 1}
    assert api.patch(url, json={**update, "note": " "}).status_code == 422
    assert api.patch(url, json=update).status_code == 200
    assert api.patch(url, json=update).status_code == 409

    tomorrow = datetime.now(ZONE) + timedelta(days=1)
    appointment = {
        "enquiry_id": enquiry_id, "advisor": "Maya Rao",
        "start": tomorrow.replace(hour=10, minute=0, second=0, microsecond=0).isoformat(),
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: api.post("/api/v1/test-drives", json=appointment), range(2)))
    assert sorted(result.status_code for result in results) == [201, 409]
    assert api.post("/api/v1/test-drives", json={**appointment, "advisor": "Arjun Mehta"}).status_code == 409

    drive_id = next(result.json()["id"] for result in results if result.status_code == 201)
    cancel = f"/api/v1/test-drives/{drive_id}/cancel"
    assert api.post(cancel).json()["status"] == "Cancelled"
    assert api.post(cancel).json()["status"] == "Cancelled"
    assert api.post("/api/v1/test-drives", json=appointment).status_code == 201
    assert api.get("/api/v1/workspace").json() == {
        "active_enquiries": 1, "qualified_enquiries": 1, "scheduled_drives": 1,
    }
