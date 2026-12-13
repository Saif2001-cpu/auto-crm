import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient

from app.main import ZONE, create_app
from app.schema_setup import SCHEMA_VERSION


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


def test_shared_contact_and_intake_replay(api):
    intake = {
        "name": "Aarav Shah", "phone": "+91 90000 00001", "email": "Aarav@Example.com",
        "source": "Referral", "source_reference": "partner-1", "model": "Vela VX AT",
    }
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: api.post("/api/v1/enquiries", json=intake), range(4)))
    assert [response.status_code for response in responses] == [201] * 4
    first = responses[0].json()
    assert {response.json()["id"] for response in responses} == {first["id"]}
    assert api.post("/api/v1/enquiries", json={**intake, "name": "Different name"}).status_code == 409

    sibling = {**intake, "name": "Priya Shah", "phone": "919000000001", "source_reference": "partner-2"}
    del sibling["email"]
    assert api.post("/api/v1/enquiries", json=sibling).status_code == 409
    second = api.post("/api/v1/enquiries", json={**sibling, "separate_customer": True})
    assert second.status_code == 201
    assert second.json()["customer_id"] != first["customer_id"]

    with MongoClient(os.environ["MONGO_TEST_URI"]) as client:
        client[api.app.state.db.name].customers.insert_one({
            "organization_id": "another-dealer", "branch_id": "indiranagar",
            "id": "outside-pilot", "name": "Other dealer customer", "phone_key": "919000000001",
        })
    assert api.get("/api/v1/customers/outside-pilot").status_code == 404
    assert api.post("/api/v1/enquiries", json={
        **sibling, "source_reference": "outside-scope", "customer_id": "outside-pilot",
    }).status_code == 404
    matches = api.post("/api/v1/customers/matches", json={"phone": intake["phone"]}).json()
    assert {match["name"] for match in matches} == {"Aarav Shah", "Priya Shah"}
    email_matches = api.post("/api/v1/customers/matches", json={"email": "aarav@example.com"}).json()
    assert [match["id"] for match in email_matches] == [first["customer_id"]]

    repeat = api.post("/api/v1/enquiries", json={
        **sibling, "source_reference": "partner-3", "customer_id": second.json()["customer_id"],
    }).json()
    history = api.get("/api/v1/customers/" + second.json()["customer_id"]).json()
    assert {enquiry["id"] for enquiry in history["enquiries"]} == {second.json()["id"], repeat["id"]}
    assert len(api.get("/api/v1/enquiries").json()) == 3

    email_only = {"name": "Email Buyer", "email": "buyer@example.com", "source": "Website", "model": "Vela VX AT"}
    assert api.post("/api/v1/enquiries", json=email_only).status_code == 201
    assert api.post("/api/v1/enquiries", json={**email_only, "email": None}).status_code == 422


def test_conversion_atomic_for_legacy_enquiry(api):
    db_name = api.app.state.db.name
    with MongoClient(os.environ["MONGO_TEST_URI"]) as client:
        db = client[db_name]
        db.enquiries.insert_one({
            "organization_id": "horizon-motors", "branch_id": "indiranagar", "id": "legacy-enquiry",
            "name": "Legacy Buyer", "phone": "+91 90000 00003", "model": "Vela VX AT",
            "source": "Showroom", "note": "Buyer confirmed the vehicle and timeframe.",
            "status": "Qualified", "revision": 2, "created_at": datetime.now(ZONE),
        })
        url = "/api/v1/enquiries/legacy-enquiry"
        assert api.get(url).headers["ETag"] == '"2"'
        headers = {"Idempotency-Key": "legacy-conversion", "If-Match": '"2"'}
        assert api.post(url + "/convert", json={}, headers={**headers, "If-Match": '"1"'}).status_code == 412
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: api.post(url + "/convert", json={}, headers=headers), range(2)))
        assert [response.status_code for response in responses] == [200, 200]
        result = responses[0].json()
        assert responses[1].json() == result
        assert api.post(url + "/convert", json={}, headers={**headers, "Idempotency-Key": "manual-retry"}).json() == result
        assert api.post(url + "/convert", json={"separate_customer": True}, headers=headers).status_code == 409
        enquiry = api.get(url).json()
        assert enquiry["status"] == "Converted"
        assert enquiry["note"] == "Buyer confirmed the vehicle and timeframe."
        assert enquiry["customer_id"] == result["customer_id"]
        assert enquiry["deal_id"] == result["deal_id"]
        for collection in (db.customers, db.deals, db.audit_events, db.outbox):
            assert collection.count_documents({}) == 1


def test_drive_detail_and_alternatives_use_branch_appointment_settings(api):
    checked(api.put("/api/v1/branch-rules", json={
        "timezone": "America/New_York", "opens_at": "10:00", "closes_at": "12:00",
        "drive_locations": ["Main showroom"],
    }, headers={"If-Match": '"0"'}))
    buyer = checked(api.post("/api/v1/enquiries", json={
        "name": "Local time buyer", "phone": "919100004133", "source": "Website", "model": "Vela VX AT",
    }), 201)
    zone = ZoneInfo("America/New_York")
    tomorrow = datetime.now(zone).date() + timedelta(days=1)
    local_start = datetime.combine(tomorrow, datetime.min.time()).replace(hour=10)
    appointment = {"enquiry_id": buyer["id"], "advisor": "Maya Rao",
                   "local_start": local_start.isoformat(), "location": "Main showroom"}
    checked(api.post("/api/v1/test-drives", json={**appointment, "location": "Indiranagar showroom"}), 422)
    checked(api.post("/api/v1/test-drives", json={
        **appointment, "local_start": local_start.replace(hour=9).isoformat(),
    }), 422)
    drive = checked(api.post("/api/v1/test-drives", json=appointment), 201)
    assert datetime.fromisoformat(drive["start"]) == local_start.replace(tzinfo=zone).astimezone(UTC)
    assert drive["timezone"] == zone.key
    assert checked(api.get("/api/v1/test-drives/" + drive["id"]))["location"] == "Main showroom"
    checked(api.get("/api/v1/test-drives/unknown"), 404)
    conflict = checked(api.post("/api/v1/test-drives", json=appointment), 409)
    alternative = datetime.fromisoformat(conflict["detail"]["alternatives"][0]).astimezone(zone)
    assert alternative.replace(tzinfo=None) == local_start + timedelta(minutes=30)
    buyer_url = "/api/v1/enquiries/" + buyer["id"]
    qualified = checked(api.patch(buyer_url, json={"status": "Qualified", "note": "Ready to buy.", "revision": 1}))
    deal = checked(api.post(buyer_url + "/convert", json={}, headers=change_headers(qualified, "drive-deal")))
    attached = checked(api.post("/api/v1/test-drives", json={
        "deal_id": deal["deal_id"], "advisor": "Maya Rao", "start": alternative.isoformat(),
    }), 201)
    assert attached["enquiry_id"] == buyer["id"]
    assert attached["deal_id"] == deal["deal_id"]


def test_drive_outcome_creates_one_task_and_event(api):
    enquiry = api.post("/api/v1/enquiries", json={
        "name": "Drive Buyer", "phone": "+91 90000 00004", "source": "Website", "model": "Vela VX AT",
    }).json()
    tomorrow = datetime.now(ZONE) + timedelta(days=1)
    appointment = {
        "enquiry_id": enquiry["id"], "advisor": "Maya Rao",
        "start": tomorrow.replace(hour=10, minute=0, second=0, microsecond=0).isoformat(),
    }
    drive = api.post("/api/v1/test-drives", json=appointment).json()
    url = "/api/v1/test-drives/" + drive["id"]
    completed = {"status": "Completed", "feedback": "Smooth drive.", "next_action": "Call with availability."}
    assert api.post(url + "/outcome", json=completed).status_code == 409
    assert api.post(url + "/check-in", json={"checks_confirmed": False}).status_code == 422
    assert api.post(url + "/check-in", json={"checks_confirmed": True}).json()["status"] == "Checked in"
    conflict = api.post("/api/v1/test-drives", json=appointment)
    assert conflict.status_code == 409
    alternative = conflict.json()["detail"]["alternatives"][0]
    second = api.post("/api/v1/test-drives", json={**appointment, "start": alternative})
    assert second.status_code == 201
    missed = {"status": "No-show", "feedback": "Customer did not arrive.", "next_action": "Call to reschedule."}
    second_url = "/api/v1/test-drives/" + second.json()["id"]
    assert api.post(second_url + "/outcome", json=missed).status_code == 409

    with MongoClient(os.environ["MONGO_TEST_URI"]) as client:
        db = client[api.app.state.db.name]
        past = datetime.now(ZONE) - timedelta(hours=2)
        for offset, record in enumerate((drive, second.json())):
            start = past + timedelta(minutes=30 * offset)
            db.drives.update_one({"id": record["id"]}, {"$set": {"start": start, "end": start + timedelta(minutes=30)}})
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: api.post(url + "/outcome", json=completed), range(2)))
        assert [response.status_code for response in responses] == [200, 200]
        assert responses[0].json()["follow_up"] == responses[1].json()["follow_up"]
        assert api.post(url + "/cancel").status_code == 409
        missed_result = api.post(second_url + "/outcome", json=missed)
        assert missed_result.json()["follow_up"]["subject"] == "Call after missed test drive"
        assert api.post(second_url + "/outcome", json=missed).json() == missed_result.json()
        for collection in (db.tasks, db.drive_events):
            assert collection.count_documents({"drive_id": drive["id"]}) == 1
            assert collection.count_documents({"drive_id": second.json()["id"]}) == 1


def change_headers(record, key=None):
    headers = {"If-Match": f'"{record["revision"]}"'}
    if key:
        headers["Idempotency-Key"] = key
    return headers


def checked(result, expected=200):
    assert result.status_code == expected, result.text
    return result.json()


def qualified_deal(api, suffix):
    enquiry = checked(api.post("/api/v1/enquiries", json={
        "name": "Pilot buyer " + suffix, "phone": "+91 90000 100" + suffix, "model": "Vela VX AT", "source": "Showroom",
    }), 201)
    url = "/api/v1/enquiries/" + enquiry["id"]
    qualified = checked(api.patch(url, json={"status": "Qualified", "note": "Vehicle and timing confirmed.", "revision": 1}))
    conversion = checked(api.post(url + "/convert", json={}, headers=change_headers(qualified, "convert-" + suffix)))
    return checked(api.get("/api/v1/deals/" + conversion["deal_id"]))


def accepted_quote(api, deal, *, requires_approval=False):
    validity = (datetime.now(ZONE).date() + timedelta(days=5)).isoformat()
    quote = checked(api.post("/api/v1/deals/" + deal["id"] + "/quote-revisions", json={
        "valid_until": validity, "registration": "120000", "insurance": "45000",
        "accessories": "20000", "discount": "26000" if requires_approval else "25000",
    }, headers=change_headers(deal)), 201)
    assert quote["total"] == ("1559000.00" if requires_approval else "1560000.00")
    url = "/api/v1/quotes/" + quote["id"]
    if requires_approval:
        checked(api.post(url + "/issue", json={"reference": "Issue attempt"}, headers=change_headers(quote)), 409)
        quote = checked(api.post(url + "/submit", json={"reference": "Manager review"}, headers=change_headers(quote)))
        quote = checked(api.post(url + "/approve", json={"reference": "Pilot branch approval"}, headers=change_headers(quote)))
    issued = checked(api.post(url + "/issue", json={"reference": "Issued in showroom"}, headers=change_headers(quote)))
    return checked(api.post(url + "/accept", json={"reference": "Signed acceptance"}, headers=change_headers(issued)))


def add_unit(api, name):
    return checked(api.post("/api/v1/stock", json={
        "stock_number": name, "model": "Vela VX AT", "colour": "Graphite", "arrival_date": datetime.now(ZONE).date().isoformat(),
    }), 201)


def record_deposit(api, deal, ref, amount):
    return checked(api.post("/api/v1/receipts", json={
        "deal_id": deal["id"], "amount": amount, "reference": ref, "source": "Manual cashier record",
    }, headers={"Idempotency-Key": ref}), 201)


def test_quote_snapshots_approved_charges_and_compares_previous_offer(api):
    deal = qualified_deal(api, "82")
    endpoint = "/api/v1/deals/" + deal["id"] + "/quote-revisions"
    validity = (datetime.now(ZONE).date() + timedelta(days=5)).isoformat()
    first = checked(api.post(endpoint, json={"valid_until": validity}, headers=change_headers(deal)), 201)
    rules = {"registration_rate_percent": "2.25", "tax_rate_percent": "5", "quote_charge_reference": "Approved charges",
             "advisor_discount_limit": "1000", "reviewer_discount_limit": "2000"}
    checked(api.put("/api/v1/branch-rules", json={**rules, "quote_charge_reference": None},
                    headers={"If-Match": '"0"'}), 422)
    checked(api.put("/api/v1/branch-rules", json=rules, headers={"If-Match": '"0"'}))
    deal = checked(api.get("/api/v1/deals/" + deal["id"]))
    checked(api.post(endpoint, json={"valid_until": validity, "registration": "1"}, headers=change_headers(deal)), 422)
    second = checked(api.post(endpoint, json={"valid_until": validity, "discount": "2001"},
                              headers=change_headers(deal)), 201)
    assert second["prior_offer"] == {"number": 1, "total": first["total"], "discount": "0.00"}
    assert second["charge_policy"]["reference"] == "Approved charges"
    assert {line["description"]: line["amount"] for line in second["lines"]}["Registration"] == "31500.00"
    assert second["total"] == "1499499.00"
    quote_path = "/api/v1/quotes/" + second["id"]
    submitted = checked(api.post(quote_path + "/submit", json={"reference": "Manager review"}, headers=change_headers(second)))
    checked(api.post(quote_path + "/approve", json={"reference": "Manager review"}, headers=change_headers(submitted)), 409)
    assert checked(api.get("/api/v1/quotes/" + first["id"]))["total"] == "1400000.00"


def test_reconciliation_detects_broken_restored_allocation(api):
    import asyncio

    from pymongo import AsyncMongoClient

    from app.reconcile import reconciliation

    deal = qualified_deal(api, "84")
    quote = accepted_quote(api, deal)
    unit = add_unit(api, "VIN-RESTORE-1")
    record_deposit(api, deal, "restore-receipt", "25000")
    checked(api.post("/api/v1/bookings", json={
        "quote_id": quote["id"], "unit_id": unit["id"],
        "buyer_name": deal["customer_name"], "payment_mode": "Cash",
    }, headers=change_headers(quote, "restore-booking")), 201)

    async def check_restored_copy():
        async with AsyncMongoClient(os.environ["MONGO_TEST_URI"]) as client:
            source = client[api.app.state.db.name]
            restored = client[source.name + "_restored"]
            try:
                for name in await source.list_collection_names():
                    documents = await source[name].find().to_list()
                    if documents:
                        await restored[name].insert_many(documents)
                clean = await reconciliation(restored, "horizon-motors")
                assert clean == await reconciliation(source, "horizon-motors")
                assert not any(clean["anomalies"].values())
                assert clean["counts"]["bookings"] == 1
                assert clean["receipt_totals"] == [{"currency": "INR", "status": "Verified", "amount": "25000"}]
                await restored.stock.update_one({"id": unit["id"]}, {"$set": {"status": "Available"}})
                broken = await reconciliation(restored, "horizon-motors")
                assert broken["anomalies"]["active_allocations_without_matching_stock"] == 1
            finally:
                await client.drop_database(restored.name)

    asyncio.run(check_restored_copy())


def test_quote_booking_allocation_contention_and_refund(api):
    deals = [qualified_deal(api, suffix) for suffix in ("51", "52")]
    offers = [accepted_quote(api, deal, requires_approval=index == 0) for index, deal in enumerate(deals)]
    effective_on = datetime.now(ZONE).date().isoformat()
    checked(api.post("/api/v1/catalogue/prices", json={
        "model": "Vela VX AT", "effective_from": effective_on, "price": "1450000.00", "reference": "Pilot price update",
    }), 201)
    assert checked(api.get("/api/v1/catalogue"))[0]["price"] == "1450000.00"
    saved_quote = checked(api.get("/api/v1/quotes/" + offers[1]["id"]))
    assert saved_quote["total"] == "1560000.00"
    document = api.get("/api/v1/quotes/" + offers[1]["id"] + "/document")
    assert document.status_code == 200
    assert "1560000.00" in document.text
    assert "Registration (estimate)" in document.text
    unit = add_unit(api, "VIN-COMPETITION-1")
    inputs = [
        {"quote_id": offer["id"], "unit_id": unit["id"], "buyer_name": deal["customer_name"], "payment_mode": "Bank transfer"}
        for offer, deal in zip(offers, deals)
    ]
    headers = [change_headers(offer, "booking-" + str(index)) for index, offer in enumerate(offers)]
    checked(api.post("/api/v1/bookings", json=inputs[0], headers=headers[0]), 409)
    expectation = checked(api.post("/api/v1/receipt-expectations", json={
        "deal_id": deals[0]["id"], "reference": "promise-1", "amount": "25000.00", "status": "Pending verification",
    }, headers={"Idempotency-Key": "promise"}), 201)
    assert expectation["status"] == "Pending verification"
    checked(api.post("/api/v1/bookings", json=inputs[0], headers=headers[0]), 409)
    for index, deal in enumerate(deals):
        receipt = record_deposit(api, deal, "dep-" + str(index), "25000.00")
        assert record_deposit(api, deal, "dep-" + str(index), "25000.00")["id"] == receipt["id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda index: api.post("/api/v1/bookings", json=inputs[index], headers=headers[index]), range(2)))
    assert sorted(result.status_code for result in results) == [201, 409]
    winner = next(index for index, result in enumerate(results) if result.status_code == 201)
    booking = results[winner].json()
    assert checked(api.post("/api/v1/bookings", json=inputs[winner], headers=headers[winner]), 201) == booking
    url = "/api/v1/bookings/" + booking["id"]
    pending = checked(api.post(url + "/cancellation-request", json={"reason": "Buyer withdrew"}, headers=change_headers(booking)))
    cancellation = {"reason": "Manager approved refund"}
    cancel_headers = change_headers(pending, "cancel-1")
    cancelled = checked(api.post(url + "/cancel", json=cancellation, headers=cancel_headers))
    assert checked(api.post(url + "/cancel", json=cancellation, headers=cancel_headers)) == cancelled
    assert checked(api.get("/api/v1/stock/" + unit["id"]))["status"] == "Available"
    assert checked(api.get(url))["refund"]["status"] == "Pending"
    verified = checked(api.post(url + "/refund", json={
        "status": "Verified", "reference": "BANK-REFUND-1", "reason": "Settlement confirmed",
    }, headers={"Idempotency-Key": "refund-1"}))
    assert verified["amount"] == "25000.00"
    assert checked(api.get(url))["verified_balance"] == "0.00"

    other = 1 - winner
    checked(api.post("/api/v1/bookings", json=inputs[other], headers=headers[other]), 201)
    report = checked(api.get("/api/v1/reports/sales"))
    assert report["confirmations"]["count"] == 2
    assert report["cancellations"]["count"] == 1
    assert report["active_confirmation_cohort"] == 1


def test_customer_activity_and_owned_vehicle_transfer(api):
    first = qualified_deal(api, "85")
    second = qualified_deal(api, "86")
    third = qualified_deal(api, "87")
    first_customer = first["customer_id"]
    activity_path = f"/api/v1/customers/{first_customer}/activities"
    checked(api.post(activity_path, json={"kind": "Customer note", "note": "Requested a callback."}), 201)
    follow_up = checked(api.post(activity_path, json={
        "kind": "Customer follow-up", "note": "Call about service options.",
        "due_at": (datetime.now(ZONE) + timedelta(days=1)).isoformat(),
    }), 201)
    completion = f"{activity_path}/{follow_up['id']}/complete"
    updated = checked(api.post(completion, json={"resolution": "Called and reviewed options."},
                               headers=change_headers(follow_up)))
    assert updated["status"] == "Completed"
    checked(api.post(completion, json={"resolution": "Stale revision."}, headers=change_headers(follow_up)), 412)
    assert len(checked(api.get(activity_path))) == 2
    assert checked(api.get(f"/api/v1/customers/{second['customer_id']}/activities")) == []

    quote = accepted_quote(api, first)
    unit = add_unit(api, "TRANSFER-OWNERSHIP-1")
    record_deposit(api, first, "transfer-full-payment", quote["total"])
    booking = checked(api.post("/api/v1/bookings", json={
        "quote_id": quote["id"], "unit_id": unit["id"], "buyer_name": first["customer_name"], "payment_mode": "Cash",
    }, headers=change_headers(quote, "transfer-booking")), 201)
    path = "/api/v1/bookings/" + booking["id"]
    assert checked(api.get("/api/v1/workspace/actions"))["handovers"][0]["blockers"]
    for gate in ("inspection", "registration", "insurance"):
        booking = checked(api.put(path + "/checks/" + gate, json={"status": "Complete", "reference": gate},
                                  headers=change_headers(booking)))
    delivery = checked(api.post(path + "/deliveries", json={
        "actual_at": datetime.now(ZONE).isoformat(), "odometer_km": 30,
        "recipient": first["customer_name"], "acknowledgment_reference": "Signed handover",
    }, headers=change_headers(booking, "transfer-delivery")), 201)
    original = checked(api.get("/api/v1/ownerships/" + delivery["ownership_id"]))

    def transfer(old, buyer, key):
        return api.post(f"/api/v1/ownerships/{old['id']}/transfer", json={
            "customer_id": buyer["customer_id"], "evidence_reference": "Signed transfer", "reason": "Resold vehicle",
        }, headers=change_headers(old, key))

    new_owner = checked(transfer(original, second, "ownership-first"), 201)
    assert checked(transfer(original, second, "ownership-first"), 201) == new_owner
    checked(transfer(original, third, "ownership-stale"), 412)
    third_owner = checked(transfer(new_owner, third, "ownership-second"), 201)
    assert third_owner["previous_ownership_id"] == new_owner["id"]
    assert "delivery_id" not in third_owner
    history = checked(api.get("/api/v1/ownerships"))
    assert {row["customer_id"]: row["status"] for row in history} == {
        first_customer: "Transferred", second["customer_id"]: "Transferred", third["customer_id"]: "Active",
    }
    assert checked(api.get(f"/api/v1/customers/{first_customer}"))["vehicles"][0]["ended_at"]
    checked(api.post("/api/v1/deliveries/" + delivery["id"] + "/reverse", json={"reason": "Review transfer"},
                     headers={"Idempotency-Key": "reverse-transferred-delivery"}), 409)


def test_report_drill_down_and_late_cancellation(api):
    checked(api.put("/api/v1/branch-rules", json={"late_drive_cancellation_minutes": 60}, headers={"If-Match": '"0"'}))
    enquiry = checked(api.post("/api/v1/enquiries", json={
        "name": "Report customer", "phone": "919100004187", "source": "Website", "model": "Vela VX AT",
    }), 201)
    tomorrow = (datetime.now(ZONE) + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    drive = checked(api.post("/api/v1/test-drives", json={
        "enquiry_id": enquiry["id"], "advisor": "Maya Rao", "start": tomorrow.isoformat(),
    }), 201)
    checked(api.post(f"/api/v1/test-drives/{drive['id']}/cancel"))
    early_report = checked(api.get("/api/v1/reports/sales", params={"end": tomorrow.date().isoformat(), "cutoff": tomorrow.date().isoformat()}))
    assert early_report["drive_attendance"]["eligible"] == 0
    with MongoClient(os.environ["MONGO_TEST_URI"]) as client:
        db = client[api.app.state.db.name]
        db.drives.update_one({"id": drive["id"]}, {"$set": {"cancelled_at": tomorrow - timedelta(minutes=20)}})
    result = checked(api.get("/api/v1/reports/sales", params={"end": tomorrow.date().isoformat(), "cutoff": tomorrow.date().isoformat()}))
    assert result["drive_attendance"]["late_cancellations"] == 1
    source = checked(api.get(f"/api/v1/reports/sales/{result['snapshot_id']}/drive_attendance"))
    assert source["count"] == 1 and source["items"][0]["id"] == drive["id"]
    assert "customer" not in source["items"][0]
    checked(api.get("/api/v1/reports/sales/unavailable/drive_attendance"), 404)


def test_retention_send_rechecks_consent_and_uses_warranty_milestone(api, monkeypatch):
    import asyncio

    from pymongo import AsyncMongoClient

    from app.services import retention_messages
    from app.worker import process_next

    buyer = checked(api.post("/api/v1/enquiries", json={
        "name": "Retention fixture", "phone": "919100007611", "source": "Website", "model": "Vela VX AT",
    }), 201)
    owner_id = uuid4().hex
    with MongoClient(os.environ["MONGO_TEST_URI"]) as connection:
        connection[api.app.state.db.name].ownerships.insert_one({
            "id": owner_id, "organization_id": "horizon-motors", "branch_id": "indiranagar",
            "unit_id": "fixture-warranty", "status": "Active", "revision": 1, "customer_id": buyer["customer_id"],
            "stock_number": "FIXTURE-WARRANTY", "model": "Vela VX AT", "started_at": datetime.now(UTC),
        })
    owned = "/api/v1/ownerships/" + owner_id
    expires = (datetime.now(ZONE).date() + timedelta(days=30)).isoformat()
    checked(api.put(owned + "/warranty", json={"expires_on": expires, "evidence_reference": "Warranty fixture"},
                    headers={"If-Match": '"1"'}))
    consent_url = "/api/v1/customers/" + buyer["customer_id"] + "/consents"
    consent = {"purpose": "Promotion", "channel": "Messaging", "source": "Customer decision"}
    checked(api.post(consent_url, json={**consent, "decision": "Granted"}), 201)
    proposal = checked(api.post(owned + "/retention", json={
        "kind": "Upgrade enquiry", "channel": "Messaging", "milestone_source": "Warranty", "reason": "Warranty is ending",
    }, headers={"Idempotency-Key": "warranty-retention"}), 201)
    assert proposal["milestone"] == expires
    send_url = f"/api/v1/aftersales/retention/{proposal['id']}/send"
    queued = checked(api.post(send_url), 202)
    assert checked(api.post(send_url), 202)["id"] == queued["id"]
    monkeypatch.setenv("MESSAGING_ENDPOINT", "https://messages.example.test/send")
    monkeypatch.setenv("MESSAGING_TOKEN", "test-only")
    sent = []

    async def send(_endpoint, _token, payload, key):
        sent.append((payload, key))

    monkeypatch.setattr(retention_messages, "send_message", send)

    async def work():
        async with AsyncMongoClient(os.environ["MONGO_TEST_URI"], tz_aware=True) as connection:
            assert await process_next(connection[api.app.state.db.name])

    checked(api.post(consent_url, json={**consent, "decision": "Withdrawn"}), 201)
    asyncio.run(work())
    assert not sent
    assert checked(api.get("/api/v1/aftersales/retention"))[0]["status"] == "Permission withdrawn"
    checked(api.post(consent_url, json={**consent, "decision": "Granted"}), 201)
    upgrade = checked(api.post(owned + "/retention", json={
        "kind": "Upgrade enquiry", "channel": "Messaging", "milestone_source": "Ownership", "reason": "Upgrade offer",
    }, headers={"Idempotency-Key": "ownership-retention"}), 201)
    next_job = checked(api.post(f"/api/v1/aftersales/retention/{upgrade['id']}/send"), 202)
    asyncio.run(work())
    assert len(sent) == 1 and sent[0][1] == next_job["id"]
    assert sent[0][0]["template"] == "vehicle-upgrade"
    assert checked(api.get("/api/v1/aftersales/retention"))[0]["status"] == "Sent"


def test_finance_snapshot_and_operations_alerts(api):
    import asyncio

    from pymongo import AsyncMongoClient

    from app.worker import process_next

    deal = qualified_deal(api, "96")
    quote = accepted_quote(api, deal)
    record_deposit(api, deal, "finance-export-receipt", "25000")
    ledger = checked(api.get(f"/api/v1/deals/{deal['id']}/receipts"))
    assert ledger["total_due"] == quote["total"] and ledger["verified_receipts"] == "25000.00"
    assert ledger["remaining_balance"] == "1535000.00"
    snapshot = checked(api.get("/api/v1/reports/reconciliation"))
    assert snapshot["net_verified"] == "25000.00"
    checked(api.post("/api/v1/exports", json={"kind": "Sales report", "snapshot_id": snapshot["snapshot_id"]}), 404)
    job = checked(api.post("/api/v1/exports", json={
        "kind": "Finance reconciliation", "snapshot_id": snapshot["snapshot_id"],
    }), 202)
    record_deposit(api, deal, "receipt-after-snapshot", "1")

    async def work():
        async with AsyncMongoClient(os.environ["MONGO_TEST_URI"], tz_aware=True) as connection:
            assert await process_next(connection[api.app.state.db.name])

    asyncio.run(work())
    exported = api.get(f"/api/v1/jobs/{job['id']}/download")
    assert exported.status_code == 200 and "Net verified,,25000.00" in exported.text
    event = checked(api.get("/api/v1/audit/events", params={"event": "export.queued"}))[0]
    assert event["change_summary"] == {"status": "Queued", "export_kind": "Finance reconciliation"}
    stamp = datetime.now(UTC)
    with MongoClient(os.environ["MONGO_TEST_URI"]) as connection:
        db = connection[api.app.state.db.name]
        scope = {"organization_id": "horizon-motors", "branch_id": "indiranagar"}
        db.operations_counters.insert_one({**scope, "code": "slot_conflict",
            "hour": stamp.replace(minute=0, second=0, microsecond=0), "count": 5,
            "expires_at": stamp + timedelta(days=1)})
        db.jobs.insert_one({**scope, "id": "failed-alert-test", "status": "Failed"})
    alerts = checked(api.get("/api/v1/operations/jobs"))["alerts"]
    assert {item["code"] for item in alerts} == {"failed_jobs", "slot_conflict"}


def test_handover_funding_gate_ownership_and_service(api):
    deal = qualified_deal(api, "61")
    quote = accepted_quote(api, deal)
    unit = add_unit(api, "VIN-HANDOVER-1")
    record_deposit(api, deal, "full-payment", quote["total"])
    booked = checked(api.post("/api/v1/bookings", json={
        "quote_id": quote["id"], "unit_id": unit["id"], "buyer_name": deal["customer_name"], "payment_mode": "Financing",
    }, headers=change_headers(quote, "handover-booking")), 201)
    url = "/api/v1/bookings/" + booked["id"]
    finance_input = {
        "lender": "Demo lender", "requested_amount": "500000", "consent_reference": "unrecorded",
        "application_reference": "application-1",
    }
    checked(api.post(url + "/finance", json=finance_input, headers=change_headers(booked)), 422)
    consent = checked(api.post("/api/v1/customers/" + deal["customer_id"] + "/consents", json={
        "channel": "Email", "purpose": "Finance sharing", "decision": "Granted", "source": "Signed lender consent",
    }), 201)
    assert [item["id"] for item in checked(api.get(url + "/finance-consents"))] == [consent["id"]]
    finance = checked(api.post(url + "/finance", json={**finance_input, "consent_reference": consent["id"]},
                               headers=change_headers(booked)), 201)
    finance_url = "/api/v1/finance/" + finance["id"] + "/status"
    for status in ("Submitted", "Approved"):
        finance = checked(api.post(finance_url, json={"status": status, "evidence_reference": "lender-" + status},
                                  headers=change_headers(finance)))
    booking = checked(api.get(url))
    for gate in ("inspection", "registration", "insurance"):
        booking = checked(api.put(url + "/checks/" + gate, json={"status": "Complete", "reference": gate + "-record"},
                                  headers=change_headers(booking)))
    delivery = {
        "actual_at": datetime.now(ZONE).isoformat(), "odometer_km": 15,
        "recipient": deal["customer_name"], "acknowledgment_reference": "signed-handover",
    }
    blocked = checked(api.post(url + "/deliveries", json=delivery, headers=change_headers(booking, "handover")), 409)
    assert [gate["id"] for gate in blocked["detail"]["gates"]] == ["finance"]
    funding = {"kind": "Funding undertaking", "amount": "500000",
               "valid_until": (datetime.now(ZONE).date() + timedelta(days=3)).isoformat(), "reference": "Approved undertaking"}
    checked(api.put(url + "/funding", json={**funding, "amount": "500001"}, headers=change_headers(booking)), 422)
    booking = checked(api.put(url + "/funding", json=funding, headers=change_headers(booking)))
    readiness = checked(api.get(url + "/readiness"))
    assert readiness["ready_to_record_handover"] and readiness["approved_funding"] == "500000.00"
    inspection = next(item for item in readiness["gates"] if item["id"] == "inspection")
    assert inspection["source"]["gate"] == "inspection"
    assert checked(api.get(url + "/checks/inspection"))["reference"] == "inspection-record"
    statuses = checked(api.get(url + "/dependencies"))["finance"]["history"]
    assert [item["status"] for item in statuses] == ["Approved", "Submitted", "Requested"]
    assert statuses[0]["evidence_reference"] == "lender-Approved"
    checked(api.post(finance_url, json={"status": "Disbursed", "evidence_reference": "lender-disbursement"},
                     headers=change_headers(finance)))
    ready = checked(api.get(url + "/readiness"))
    assert ready["ready_to_record_handover"]
    booking = checked(api.get(url))
    handover_headers = change_headers(booking, "handover")
    with ThreadPoolExecutor(max_workers=2) as pool:
        deliveries = list(pool.map(lambda _: checked(api.post(url + "/deliveries", json=delivery, headers=handover_headers), 201), range(2)))
    assert deliveries[1] == deliveries[0]
    handed_over = deliveries[0]
    owned = checked(api.get("/api/v1/ownerships"))
    assert owned[0]["id"] == handed_over["ownership_id"]
    assert checked(api.get("/api/v1/reports/sales"))["delivered"]["quote_value"] == quote["total"]
    task = next(task for task in checked(api.get("/api/v1/aftersales/tasks")) if task["id"] == handed_over["task_id"])
    assert checked(api.post("/api/v1/aftersales/tasks/" + task["id"] + "/satisfaction", json={
        "feedback": "Concern about a warning light", "category": "Safety concern", "follow_up_due": task["due_on"],
    }, headers=change_headers(task)))["status"] == "Escalated"
    service = checked(api.post("/api/v1/service-requests", json={
        "ownership_id": owned[0]["id"], "preferred_at": (datetime.now(ZONE) + timedelta(days=7)).isoformat(),
        "concern": "Request first service",
    }), 201)
    status_url = "/api/v1/service-requests/" + service["id"] + "/status"
    for status in ("Confirmed", "Attended", "Completed"):
        service = checked(api.post(status_url, json={"status": status, "source_reference": "WORKSHOP-1"},
                                   headers=change_headers(service)))
    service_states = checked(api.get("/api/v1/service-requests/" + service["id"] + "/history"))
    assert [item["status"] for item in service_states] == ["Completed", "Attended", "Confirmed", "Requested"]
    assert service_states[0]["evidence_reference"] == "WORKSHOP-1"
    assert checked(api.get("/api/v1/ownerships"))[0]["last_service_source"] == "WORKSHOP-1"
    consent_url = "/api/v1/customers/" + deal["customer_id"] + "/consents"
    offer = {"kind": "Upgrade enquiry", "channel": "Phone", "reason": "Requested by buyer"}
    retention_url = "/api/v1/ownerships/" + owned[0]["id"] + "/retention"
    retention_headers = {"Idempotency-Key": "retention"}
    checked(api.post(retention_url, json=offer, headers=retention_headers), 409)
    consent = {"channel": "Phone", "purpose": "Promotion", "source": "Customer stated preference"}
    checked(api.post(consent_url, json={**consent, "decision": "Granted"}), 201)
    follow_up = checked(api.post(retention_url, json=offer, headers=retention_headers), 201)
    follow_up_enquiry = checked(api.get("/api/v1/enquiries/" + follow_up["enquiry_id"]))
    assert follow_up_enquiry["customer_id"] == deal["customer_id"]
    checked(api.post(consent_url, json={**consent, "decision": "Withdrawn"}), 201)
    with MongoClient(os.environ["MONGO_TEST_URI"]) as client:
        assert client[api.app.state.db.name].retention.find_one({"id": follow_up["id"]})["status"] == "Permission withdrawn"
    reversal = "/api/v1/deliveries/" + handed_over["id"] + "/reverse"
    checked(api.post(reversal, json={"reason": "Correct mistaken delivery"}, headers={"Idempotency-Key": "reversal"}))
    assert checked(api.get("/api/v1/stock/" + unit["id"]))["status"] == "Allocated"
    assert checked(api.get("/api/v1/ownerships"))[0]["status"] == "Reversed"
    assert checked(api.get("/api/v1/reports/sales"))["delivered"]["count"] == 0


def test_rescheduling_releases_only_the_old_slot(api):
    enquiry = checked(api.post("/api/v1/enquiries", json={
        "name": "Reschedule Buyer", "phone": "919000001099", "source": "Showroom", "model": "Vela VX AT",
    }), 201)
    morning = (datetime.now(ZONE) + timedelta(days=2)).replace(hour=10, minute=0, second=0, microsecond=0)
    initial = {"enquiry_id": enquiry["id"], "advisor": "Maya Rao", "start": morning.isoformat()}
    drive = checked(api.post("/api/v1/test-drives", json=initial), 201)
    other = {"start": (morning + timedelta(minutes=30)).isoformat(), "advisor": "Arjun Mehta"}
    checked(api.post("/api/v1/test-drives", json={**initial, **other}), 201)
    url = "/api/v1/test-drives/" + drive["id"]
    move = {**other, "location": "Home test drive", "reason": "Buyer requested another time"}
    result = checked(api.post(url + "/reschedule", json=move, headers=change_headers(drive)), 409)
    assert result["detail"]["alternatives"]
    checked(api.post("/api/v1/test-drives", json=initial), 409)
    move["start"] = result["detail"]["alternatives"][0]
    moved = checked(api.post(url + "/reschedule", json=move, headers=change_headers(drive)))
    assert moved["location"] == "Home test drive"
    checked(api.post("/api/v1/test-drives", json=initial), 201)
    history = checked(api.get(url + "/history"))
    assert history[0]["status"] == "Rescheduled"
    assert history[0]["before"]["advisor"] == "Maya Rao"
    assert history[0]["after"]["advisor"] == "Arjun Mehta"


def test_csv_validation_and_durable_worker(api):
    import asyncio
    from pymongo import AsyncMongoClient
    from app.worker import process_next

    header = "name,phone,model,source,source_reference\n"
    row = "CSV Buyer,919000000061,Vela VX AT,Website,csv-1\n"
    invalid = checked(api.post("/api/v1/imports/enquiries/preview", json={"csv_text": header + row * 2}), 201)
    assert invalid["valid_count"] == 1
    assert invalid["errors"][0]["row"] == 3
    checked(api.post("/api/v1/imports/" + invalid["id"] + "/confirm", headers=change_headers(invalid)), 422)
    assert checked(api.get("/api/v1/enquiries")) == []
    preview = checked(api.post("/api/v1/imports/enquiries/preview", json={"csv_text": header + row}), 201)
    checked(api.post("/api/v1/imports/" + preview["id"] + "/confirm", headers=change_headers(preview)), 202)
    export = checked(api.post("/api/v1/exports", json={"kind": "Enquiries"}), 202)
    report = checked(api.get("/api/v1/reports/sales"))
    snapshot_job = checked(api.post("/api/v1/exports", json={
        "kind": "Sales report", "snapshot_id": report["snapshot_id"],
    }), 202)

    async def work():
        async with AsyncMongoClient(os.environ["MONGO_TEST_URI"], tz_aware=True) as client:
            db = client[api.app.state.db.name]
            assert await process_next(db)
            assert await process_next(db)
            assert await process_next(db)
            assert not await process_next(db)

    asyncio.run(work())
    assert checked(api.get("/api/v1/jobs/" + preview["id"]))["status"] == "Completed"
    rows = checked(api.get("/api/v1/jobs/" + preview["id"] + "/rows"))
    assert rows[0]["status"] == "Imported"
    response = api.get("/api/v1/jobs/" + export["id"] + "/download")
    assert response.status_code == 200
    assert rows[0]["enquiry_id"] in response.text
    assert "CSV Buyer" not in response.text
    snapshot_csv = api.get("/api/v1/jobs/" + snapshot_job["id"] + "/download")
    assert snapshot_csv.status_code == 200
    assert "enquiries,0,Enquiry intake date" in snapshot_csv.text


def test_historical_import_uses_original_intake_date_in_reports(api):
    import asyncio

    from pymongo import AsyncMongoClient

    from app.worker import process_next

    intake = (datetime.now(ZONE) - timedelta(days=14)).replace(hour=10, minute=0, second=0, microsecond=0)
    header = "name,phone,model,source,source_reference,received_at\n"
    row = "Historical buyer,919000000699,Vela VX AT,Website,historical-source,"
    invalid = checked(api.post("/api/v1/imports/enquiries/preview", json={
        "csv_text": header + row + intake.replace(tzinfo=None).isoformat() + "\n",
    }), 201)
    assert invalid["valid_count"] == 0
    staged = checked(api.post("/api/v1/imports/enquiries/preview", json={"csv_text": header + row + intake.isoformat() + "\n"}), 201)
    checked(api.post(f"/api/v1/imports/{staged['id']}/confirm", headers=change_headers(staged)), 202)

    async def import_file():
        async with AsyncMongoClient(os.environ["MONGO_TEST_URI"], tz_aware=True) as client:
            assert await process_next(client[api.app.state.db.name])

    asyncio.run(import_file())
    report = checked(api.get("/api/v1/reports/sales", params={"start": intake.date(), "end": intake.date()}))
    assert report["enquiries"]["count"] == 1
    assert report["response_sla"]["historical_imports"] == 1
    row = checked(api.get(f"/api/v1/reports/sales/{report['snapshot_id']}/enquiries"))["items"][0]
    assert datetime.fromisoformat(row["date"]) == intake


def test_oidc_membership_scope_csrf_and_revocation(api, monkeypatch):
    from app.access import SESSION, token_hash
    from app.commands import now
    from app.main import create_app

    uri = os.environ["MONGO_TEST_URI"]
    name = api.app.state.db.name
    config = {
        "OIDC_ISSUER": "https://identity.example.com", "OIDC_CLIENT_ID": "crm-test",
        "OIDC_CLIENT_SECRET": "fixture-only", "FIELDWORK_WEB_ORIGIN": "https://crm.example.com",
    }
    for key, value in config.items():
        monkeypatch.setenv(key, value)
    with MongoClient(uri) as mongo:
        db = mongo[name]
        db.web_sessions.insert_one({
            "token": token_hash("session-fixture"), "subject": "actor-1", "csrf": "csrf-fixture",
            "expires_at": now() + timedelta(hours=1),
        })
        db.memberships.insert_one({
            "active": True, "issuer": config["OIDC_ISSUER"], "subject": "actor-1",
            "organization_id": "demo-org", "branch_id": "demo-branch", "permissions": ["sales.read", "sales.write"],
        })
        with TestClient(create_app(uri, name), base_url="https://crm.example.com") as secured:
            assert secured.get("/api/v1/enquiries").status_code == 401
            secured.cookies.set(SESSION, "session-fixture")
            assert checked(secured.get("/api/v1/access/session"))["scope"] == "demo-org/demo-branch"
            assert secured.get("/api/v1/enquiries", headers={"X-Fieldwork-Scope": "other-org/demo-branch"}).status_code == 404
            assert secured.get("/api/v1/bookings/unknown/dependencies").status_code == 403
            assert secured.get("/api/v1/access/permissions").status_code == 403
            db.memberships.update_one({"subject": "actor-1"}, {"$push": {"permissions": "identity.admin"}})
            assert "audit.read" in checked(secured.get("/api/v1/access/permissions"))
            assert secured.put("/api/v1/access/memberships", json={
                "subject": "actor-1", "branch_id": "demo-branch", "permissions": [], "active": False,
            }, headers={"Origin": config["FIELDWORK_WEB_ORIGIN"], "X-CSRF-Token": "csrf-fixture"}).status_code == 409
            payload = {"name": "Scoped Buyer", "phone": "919000000067", "model": "Vela VX AT", "source": "Website"}
            assert secured.post("/api/v1/enquiries", json=payload).status_code == 403
            assert secured.post("/api/v1/enquiries", json=payload, headers={
                "Origin": config["FIELDWORK_WEB_ORIGIN"], "X-CSRF-Token": "csrf-fixture",
            }).status_code == 201
            assert checked(api.get("/api/v1/enquiries")) == []
            db.memberships.update_one({"subject": "actor-1"}, {"$set": {"active": False}})
            assert secured.get("/api/v1/enquiries").status_code == 403


def test_assigned_records_cross_branch_and_finance_evidence(api, monkeypatch):
    from app import evidence
    from app.access import SESSION, token_hash
    from app.commands import now
    from app.main import create_app

    class LocalStorage:
        contents = {}

        def put(self, key, content, mime):
            self.contents[key] = content

        def read(self, key):
            return self.contents[key]

        def remove(self, key):
            del self.contents[key]

    async def clean_scan(content):
        assert content.startswith(b"%PDF-")

    monkeypatch.setattr(evidence, "scan_content", clean_scan)
    deal = qualified_deal(api, "91")
    quote = accepted_quote(api, deal)
    record_deposit(api, deal, "scope-deposit", "25000")
    booked = checked(api.post("/api/v1/bookings", json={
        "quote_id": quote["id"], "buyer_name": deal["customer_name"], "payment_mode": "Cash",
    }, headers=change_headers(quote, "scope-booking")), 201)
    second = checked(api.post("/api/v1/enquiries", json={"owner": "Arjun Mehta", "name": "Other buyer",
        "phone": "919000000098", "source": "Showroom", "model": "Vela VX AT"}), 201)
    config = {
        "OIDC_ISSUER": "https://identity.example.com", "OIDC_CLIENT_ID": "crm-test",
        "OIDC_CLIENT_SECRET": "fixture-only", "FIELDWORK_WEB_ORIGIN": "https://crm.example.com",
    }
    for name, value in config.items():
        monkeypatch.setenv(name, value)
    uri = os.environ["MONGO_TEST_URI"]
    db_name = api.app.state.db.name
    secured_app = create_app(uri, db_name)
    secured_app.state.evidence_storage = LocalStorage()
    with MongoClient(uri) as client:
        db = client[db_name]
        permissions = ["sales.read", "sales.write", "customers.share", "reports.read", "documents.read", "documents.write"]
        for subject, branch, extra, advisor in (
            ("maya", "indiranagar", ["finance.read", "finance.write"], "Maya Rao"),
            ("arjun", "indiranagar", [], "Arjun Mehta"),
            ("branch2", "koramangala", [], "Arjun Mehta"),
        ):
            db.memberships.insert_one({
                "issuer": config["OIDC_ISSUER"], "active": True, "organization_id": "horizon-motors",
                "subject": subject, "branch_id": branch, "permissions": permissions + extra,
                "record_scope": "Assigned", "advisor": advisor,
            })
            db.web_sessions.insert_one({
                "subject": subject, "token": token_hash(f"session-{subject}"), "csrf": "scope-csrf",
                "expires_at": now() + timedelta(hours=1),
            })
        with TestClient(secured_app, base_url=config["FIELDWORK_WEB_ORIGIN"]) as session:
            def sign_in(subject):
                session.cookies.set(SESSION, f"session-{subject}")

            headers = {"Origin": config["FIELDWORK_WEB_ORIGIN"], "X-CSRF-Token": "scope-csrf"}
            sign_in("maya")
            assert [row["id"] for row in checked(session.get("/api/v1/enquiries"))] == [deal["enquiry_id"]]
            assert session.get("/api/v1/enquiries/" + second["id"]).status_code == 404
            assert checked(session.get("/api/v1/workspace"))["active_enquiries"] == 0
            assert checked(session.get("/api/v1/reports/sales"))["enquiries"]["count"] == 1
            assert checked(session.post("/api/v1/customers/matches", json={"phone": second["phone"]}, headers=headers)) == []
            booking_path = "/api/v1/bookings/" + booked["id"]
            checked(session.put(booking_path + "/checks/insurance", json={
                "status": "Complete", "reference": "Restricted insurance reference",
            }, headers={**headers, **change_headers(booked)}))
            path = booking_path + "/evidence"
            document = b"%PDF-1.7\n% pilot fixture"
            uploaded = checked(session.post(path + "?category=Finance&filename=case.pdf", content=document,
                               headers={**headers, "Content-Type": "application/pdf"}), 201)
            assert "object_key" not in uploaded
            evidence_path = "/api/v1/evidence/" + uploaded["id"]
            ticket = checked(session.post(evidence_path + "/ticket", headers=headers))["ticket"]
            assert session.get(evidence_path + "/download", headers={"X-Download-Ticket": ticket}).content == document
            assert session.get(evidence_path + "/download", headers={"X-Download-Ticket": ticket}).status_code == 404
            ticket = checked(session.post(evidence_path + "/ticket", headers=headers))["ticket"]
            db.memberships.update_one({"subject": "maya"}, {"$pull": {"permissions": "finance.read"}})
            assert checked(session.get(path)) == []
            booking_view = checked(session.get(booking_path))
            assert "insurance" not in booking_view["checks"] and "remaining_balance" not in booking_view
            readiness = checked(session.get(booking_path + "/readiness"))
            insurance = next(gate for gate in readiness["gates"] if gate["id"] == "insurance")
            assert insurance["ready"] and insurance["reference"] is None
            assert "trade_in_credit" not in readiness
            assert session.get(evidence_path + "/download", headers={"X-Download-Ticket": ticket}).status_code == 404
            customer_path = "/api/v1/customers/" + deal["customer_id"]
            share = checked(session.post(customer_path + "/shares", json={
                "destination": "koramangala", "destination_advisor": "Arjun Mehta", "reason": "Approved by branch lead",
            }, headers=headers), 201)
            sign_in("branch2")
            assert checked(session.get(customer_path))["enquiries"][0]["originating_branch"] == "indiranagar"
            assert session.get("/api/v1/enquiries/" + deal["enquiry_id"]).status_code == 404
            sign_in("maya")
            checked(session.post(customer_path + "/shares/" + share["id"] + "/revoke",
                                  headers={**headers, **change_headers(share)}))
            sign_in("branch2")
            assert session.get(customer_path).status_code == 404


def test_signed_lead_event_is_processed_once(api, monkeypatch):
    import asyncio
    import hmac
    import json
    import time

    from pymongo import AsyncMongoClient

    from app.worker import process_next

    monkeypatch.setenv("INTEGRATION_ORGANIZATION", "horizon-motors")
    monkeypatch.setenv("INTEGRATION_BRANCH", "indiranagar")
    monkeypatch.setenv("INTEGRATION_LEAD_SECRET", "lead-test-secret")
    stamp = str(int(time.time()))
    event = {"id": "website-signup-1", "occurred_at": datetime.now(UTC).isoformat(),
             "payload": {"name": "Signed lead", "phone": "919100005875", "source": "Website", "model": "Vela VX AT"}}

    def send(payload, verified=True):
        content = json.dumps(payload).encode()
        signature = hmac.digest(b"lead-test-secret", stamp.encode() + b"." + content, "sha256").hex()
        return api.post("/api/v1/integrations/lead/events", content=content, headers={
            "X-Event-Timestamp": stamp, "X-Event-Signature": signature if verified else "0" * 64,
        })

    checked(send(event, verified=False), 401)
    accepted = checked(send(event), 202)
    assert checked(send(event), 202)["id"] == accepted["id"]
    checked(send({**event, "payload": {**event["payload"], "name": "Different payload"}}), 409)

    async def run():
        async with AsyncMongoClient(os.environ["MONGO_TEST_URI"], tz_aware=True) as client:
            db = client[api.app.state.db.name]
            assert await process_next(db)
            assert not await process_next(db)
            assert "payload" not in await db.jobs.find_one({"id": accepted["id"]})

    asyncio.run(run())
    status = checked(api.get("/api/v1/integrations/events/" + accepted["id"]))
    assert status["status"] == "Completed"
    enquiries = checked(api.get("/api/v1/enquiries"))
    assert [row["id"] for row in enquiries] == [status["enquiry_id"]]
    assert enquiries[0]["name"] == "Signed lead"


def test_signed_provider_event_and_consent_checked_reminder(api, monkeypatch):
    import asyncio
    import hmac
    import json
    import time
    from pymongo import AsyncMongoClient
    from app import reminders
    from app.worker import process_next

    source_deal = qualified_deal(api, "93")
    monkeypatch.setenv("INTEGRATION_ORGANIZATION", "horizon-motors")
    monkeypatch.setenv("INTEGRATION_BRANCH", "indiranagar")
    monkeypatch.setenv("INTEGRATION_PAYMENT_SECRET", "fixture-adapter-only")
    monkeypatch.setenv("MESSAGING_ENDPOINT", "https://messages.example.com/adapter")
    monkeypatch.setenv("MESSAGING_TOKEN", "test-only")
    message_calls = []

    async def fake_provider(endpoint, token, payload, key):
        message_calls.append((payload, key))

    monkeypatch.setattr(reminders, "send_message", fake_provider)
    url = "/api/v1/integrations/payment/events"
    event = {"id": "adapter-event-88", "occurred_at": datetime.now(ZONE).isoformat(),
             "payload": {"deal_id": source_deal["id"], "reference": "PROVIDER-RECEIPT-88", "amount": "25000.00"}}

    def deliver(payload, bad_signature=False):
        body = json.dumps(payload).encode()
        stamp = str(int(time.time()))
        signature = hmac.digest(b"fixture-adapter-only", stamp.encode() + b"." + body, "sha256").hex()
        return api.post(url, content=body, headers={"X-Event-Timestamp": stamp,
                        "X-Event-Signature": "0" * 64 if bad_signature else signature})

    assert deliver(event, bad_signature=True).status_code == 401
    accepted = checked(deliver(event), 202)
    assert checked(deliver(event), 202)["id"] == accepted["id"]
    changed = {**event, "payload": {**event["payload"], "amount": "100.00"}}
    assert deliver(changed).status_code == 409
    morning = (datetime.now(ZONE) + timedelta(days=2)).replace(hour=11, minute=0, second=0, microsecond=0)
    first = checked(api.post("/api/v1/test-drives", json={
        "enquiry_id": source_deal["enquiry_id"], "advisor": "Maya Rao", "start": morning.isoformat(),
    }), 201)
    consent = {"purpose": "Test-drive reminder", "channel": "Messaging", "source": "Pilot consent record"}
    consent_url = "/api/v1/customers/" + source_deal["customer_id"] + "/consents"
    checked(api.post(consent_url, json={**consent, "decision": "Granted"}), 201)

    async def work():
        async with AsyncMongoClient(os.environ["MONGO_TEST_URI"], tz_aware=True) as client:
            db = client[api.app.state.db.name]
            await db.jobs.update_one({"drive_id": first["id"]}, {"$set": {"available_at": datetime.now(ZONE)}})
            for _ in range(2):
                assert await process_next(db)

    asyncio.run(work())
    status = checked(api.get("/api/v1/integrations/events/" + accepted["id"]))
    assert status["status"] == "Completed"
    ledger = checked(api.get("/api/v1/deals/" + source_deal["id"] + "/receipts"))
    assert ledger["verified_balance"] == "25000.00"
    assert len(ledger["entries"]) == 1
    assert len(message_calls) == 1
    assert message_calls[0][0]["template"] == "test-drive-reminder"

    checked(api.post(consent_url, json={**consent, "decision": "Withdrawn"}), 201)
    moved = checked(api.post("/api/v1/test-drives/" + first["id"] + "/reschedule", json={
        "advisor": "Maya Rao", "start": (morning + timedelta(minutes=30)).isoformat(), "reason": "Another time",
    }, headers=change_headers(first)))

    async def check_no_send():
        async with AsyncMongoClient(os.environ["MONGO_TEST_URI"], tz_aware=True) as client:
            db = client[api.app.state.db.name]
            await db.jobs.update_many({"drive_id": moved["id"], "status": "Queued"},
                                      {"$set": {"available_at": datetime.now(ZONE)}})
            assert await process_next(db)
            assert await db.jobs.count_documents({"drive_id": moved["id"], "status": "Skipped"}) == 1

    asyncio.run(check_no_send())
    assert len(message_calls) == 1


def test_fleet_quote_allocates_and_delivers_each_unit(api):
    first = checked(api.post("/api/v1/enquiries", json={
        "name": "Fleet Contact", "phone": "919000007777", "source": "Showroom", "model": "Vela VX AT",
    }), 201)
    account = checked(api.post("/api/v1/fleet-accounts", json={
        "name": "Fleet pilot", "company_reference": "company-1", "primary_contact_id": first["customer_id"],
    }), 201)
    enquiry = checked(api.post("/api/v1/enquiries", json={
        "name": first["name"], "phone": first["phone"], "source": "Showroom", "model": "Vela VX AT",
        "customer_id": first["customer_id"], "fleet_account_id": account["id"],
    }), 201)
    when = (datetime.now(ZONE) + timedelta(days=2)).replace(hour=15, minute=0, second=0, microsecond=0)
    fleet_drive = checked(api.post("/api/v1/test-drives", json={
        "enquiry_id": enquiry["id"], "advisor": "Maya Rao", "start": when.isoformat(), "attendee_count": 3,
        "additional_advisors": ["Arjun Mehta"], "demonstrator_ids": ["DEMO-V1", "DEMO-E1"],
    }), 201)
    assert len(fleet_drive["demonstrator_ids"]) == 2
    plain = {"enquiry_id": first["id"], "advisor": "Arjun Mehta", "start": when.isoformat()}
    checked(api.post("/api/v1/test-drives", json=plain), 409)
    checked(api.post("/api/v1/test-drives/" + fleet_drive["id"] + "/cancel"))
    checked(api.post("/api/v1/test-drives", json=plain), 201)
    enquiry_url = "/api/v1/enquiries/" + enquiry["id"]
    qualified = checked(api.patch(enquiry_url, json={
        "status": "Qualified", "note": "Two requested models", "revision": 1,
    }))
    result = checked(api.post(enquiry_url + "/convert", json={}, headers=change_headers(qualified, "fleet-convert")))
    deal_url = "/api/v1/deals/" + result["deal_id"]
    deal = checked(api.get(deal_url))
    with_demand = checked(api.put(deal_url + "/fleet-demand", json={"lines": [
        {"model": "Vela VX AT", "quantity": 1}, {"model": "Terra EV Long Range", "quantity": 1},
    ]}, headers=change_headers(deal)))
    quote = checked(api.post(deal_url + "/quote-revisions", json={
        "valid_until": (datetime.now(ZONE).date() + timedelta(days=5)).isoformat(), "insurance": "0.03",
    }, headers=change_headers(with_demand)), 201)
    assert quote["quantity"] == 2
    quote_url = "/api/v1/quotes/" + quote["id"]
    for step in ("issue", "accept"):
        quote = checked(api.post(quote_url + "/" + step, json={"reference": "Fleet document"}, headers=change_headers(quote)))
    first_unit = add_unit(api, "FLEET-STOCK-1")
    second_unit = checked(api.post("/api/v1/stock", json={
        "stock_number": "FLEET-STOCK-2", "model": "Terra EV Long Range", "colour": "Silver",
        "arrival_date": datetime.now(ZONE).date().isoformat(),
    }), 201)
    extra_unit = add_unit(api, "FLEET-EXTRA")
    record_deposit(api, deal, "fleet-full-payment", quote["total"])
    booked = checked(api.post("/api/v1/bookings", json={
        "quote_id": quote["id"], "buyer_name": first["name"], "payment_mode": "Bank transfer",
        "unit_ids": [first_unit["id"], second_unit["id"]],
    }, headers=change_headers(quote, "fleet-confirm")), 201)
    path = "/api/v1/bookings/" + booked["id"]
    checked(api.post(path + "/allocate", json={"unit_id": extra_unit["id"]}, headers=change_headers(booked)), 409)
    for index, unit in enumerate((first_unit, second_unit)):
        query = "?unit_id=" + unit["id"]
        current = checked(api.get(path))
        assert current["status"] == ("Confirmed" if index == 0 else "Partially delivered")
        assert not checked(api.get(path + "/readiness" + query))["ready_to_record_handover"]
        for gate in ("inspection", "registration", "insurance"):
            current = checked(api.put(path + "/checks/" + gate + query,
                                      json={"status": "Complete", "reference": "FLEET-" + gate},
                                      headers=change_headers(current)))
        assert checked(api.get(path + "/readiness" + query))["ready_to_record_handover"]
        payload = {"actual_at": datetime.now(ZONE).isoformat(), "recipient": first["name"], "odometer_km": 20,
                   "acknowledgment_reference": "Handover evidence", "unit_id": unit["id"]}
        header = change_headers(current, "fleet-handover-" + str(index))
        delivered = checked(api.post(path + "/deliveries", json=payload, headers=header), 201)
        assert checked(api.post(path + "/deliveries", json=payload, headers=header), 201)["id"] == delivered["id"]
    assert checked(api.get(path))["status"] == "Delivered"
    rows = checked(api.get(path + "/allocations"))
    assert {row["status"] for row in rows} == {"Delivered"}
    report = checked(api.get("/api/v1/reports/sales"))
    assert report["delivered"]["count"] == 2
    assert report["delivered"]["quote_value"] == quote["total"]
    checked(api.post("/api/v1/deliveries/" + delivered["id"] + "/reverse", json={"reason": "Wrong receipt"},
                     headers={"Idempotency-Key": "fleet-reverse"}))
    assert checked(api.get(path))["status"] == "Partially delivered"
    assert checked(api.get("/api/v1/reports/sales"))["delivered"]["count"] == 1


def test_team_queue_claim_is_atomic(api):
    queued = checked(api.post("/api/v1/enquiries", json={
        "name": "Unassigned pilot", "phone": "919000002334", "source": "Website",
        "model": "Vela VX AT", "owner": None,
    }), 201)
    worklist = checked(api.get("/api/v1/queue/enquiries"))
    assert len(worklist) == 1 and worklist[0]["id"] == queued["id"]
    assert "phone" not in worklist[0]
    path = "/api/v1/enquiries/" + queued["id"] + "/claim"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda owner: api.post(path, json={"owner": owner}, headers=change_headers(queued)),
                                ["Maya Rao", "Arjun Mehta"]))
    assert sorted(result.status_code for result in results) == [200, 409]
    assert checked(api.get("/api/v1/queue/enquiries")) == []


def test_oidc_pkce_callback_with_signed_identity(api, monkeypatch):
    import base64
    import hashlib
    import time
    from urllib.parse import parse_qs, urlsplit
    import httpx
    from joserfc import jwt
    from joserfc.jwk import RSAKey
    from app import access
    from app.main import create_app

    settings = {
        "OIDC_ISSUER": "https://id.example.com", "OIDC_CLIENT_ID": "fieldwork-fixture",
        "OIDC_CLIENT_SECRET": "fixture", "FIELDWORK_WEB_ORIGIN": "https://crm.example.com",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    key = RSAKey.generate_key(auto_kid=True)
    authorization = {}

    async def metadata(config):
        return {"authorization_endpoint": config["issuer"] + "/authorize", "token_endpoint": config["issuer"] + "/token",
                "jwks_uri": config["issuer"] + "/keys"}

    async def exchange(self, url, *, code, code_verifier):
        assert code == "fixture-code"
        calculated = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=").decode()
        assert calculated == authorization["code_challenge"][0]
        stamp = int(time.time())
        claims = {"sub": "oidc-subject", "nonce": authorization["nonce"][0], "iat": stamp, "exp": stamp + 300,
                  "iss": settings["OIDC_ISSUER"], "aud": settings["OIDC_CLIENT_ID"]}
        return {"access_token": "fixture", "id_token": jwt.encode({"alg": "RS256", "kid": key.kid}, claims, key)}

    async def fetch_keys(self, url):
        return httpx.Response(200, request=httpx.Request("GET", url), json={"keys": [key.as_dict()]})

    monkeypatch.setattr(access, "issuer_metadata", metadata)
    monkeypatch.setattr(access.AsyncOAuth2Client, "fetch_token", exchange)
    monkeypatch.setattr(access.httpx.AsyncClient, "get", fetch_keys)
    uri = os.environ["MONGO_TEST_URI"]
    database = api.app.state.db.name
    with MongoClient(uri) as client:
        client[database].memberships.insert_one({
            "issuer": settings["OIDC_ISSUER"], "subject": "oidc-subject", "organization_id": "horizon-motors",
            "branch_id": "indiranagar", "active": True, "permissions": ["sales.read"],
        })
    with TestClient(create_app(uri, database), base_url=settings["FIELDWORK_WEB_ORIGIN"],
                    follow_redirects=False) as client:
        start_login = client.get("/api/v1/access/start")
        assert start_login.status_code == 303
        authorization.update(parse_qs(urlsplit(start_login.headers["location"]).query))
        assert authorization["code_challenge_method"] == ["S256"]
        callback = "/api/v1/access/callback?code=fixture-code&state=" + authorization["state"][0]
        response = client.get(callback)
        assert response.status_code == 303, response.text
        assert "Secure" in response.headers["set-cookie"] and "HttpOnly" in response.headers["set-cookie"]
        assert checked(client.get("/api/v1/access/session"))["scope"] == "horizon-motors/indiranagar"
        assert client.get(callback).status_code == 401


def test_branch_rules_change_quote_deposit_and_assignment(api):
    rules = api.get("/api/v1/branch-rules")
    assert rules.headers["etag"] == '"0"'
    update = {
        "advisor_discount_limit": "1000.00", "minimum_deposit": "100.00", "deposit_waiver_allowed": False,
        "first_contact_minutes": 45, "intake_assignment": "Rotation",
        "rotation_advisors": ["Maya Rao", "Arjun Mehta"], "max_quote_valid_days": 10,
    }
    changed = checked(api.put("/api/v1/branch-rules", json=update, headers={"If-Match": rules.headers["etag"]}))
    assert changed["revision"] == 1
    checked(api.put("/api/v1/branch-rules", json=update, headers={"If-Match": '"0"'}), 412)
    checked(api.put("/api/v1/branch-rules", json={**update, "closes_at": "08:00"},
                    headers=change_headers(changed)), 422)
    deal = qualified_deal(api, "47")
    enquiry = checked(api.post("/api/v1/enquiries", json={
        "name": "Rotation buyer", "phone": "919100002334", "source": "Website", "model": "Vela VX AT",
    }), 201)
    assert deal["owner"] == "Maya Rao"
    assert enquiry["owner"] == "Arjun Mehta"
    assert checked(api.get("/api/v1/reports/sales"))["response_sla"]["target_business_minutes"] == 45
    validity = (datetime.now(ZONE).date() + timedelta(days=5)).isoformat()
    quote = checked(api.post("/api/v1/deals/" + deal["id"] + "/quote-revisions", json={
        "valid_until": validity, "discount": "2000.00",
    }, headers=change_headers(deal)), 201)
    url = "/api/v1/quotes/" + quote["id"]
    checked(api.post(url + "/issue", json={"reference": "Quote"}, headers=change_headers(quote)), 409)
    for action in ("submit", "approve", "issue", "accept"):
        quote = checked(api.post(url + "/" + action, json={"reference": "Recorded approval"},
                                 headers=change_headers(quote)))
    checked(api.post("/api/v1/deposit-waivers", json={"deal_id": deal["id"], "reason": "Requested"},
                     headers={"Idempotency-Key": "rules-waiver"}), 409)
    record_deposit(api, deal, "policy-100", "100")
    booking = checked(api.post("/api/v1/bookings", json={
        "quote_id": quote["id"], "buyer_name": deal["customer_name"], "payment_mode": "Cash",
    }, headers=change_headers(quote, "rules-booking")), 201)
    assert booking["minimum_deposit"] == "100.00"
    assert booking["branch_policy_revision"] == 1


def test_branch_catalogue_variant_flows_through_stock_drive_and_quote(api):
    path = "/api/v1/catalogue"
    variant = {
        "id": "Aster Touring MY27", "brand": "Aster", "model": "Touring", "variant": "Elite",
        "model_year": 2027, "powertrain": "Hybrid", "transmission": "Automatic", "colours": ["Copper"],
    }
    created = checked(api.post(path + "/variants", json=variant), 201)
    checked(api.post(path + "/variants", json=variant), 409)
    assert any(row["id"] == variant["id"] and row["price"] is None for row in checked(api.get(path)))

    intake = {"name": "Touring buyer", "phone": "919100004150", "source": "Showroom", "model": variant["id"]}
    enquiry = checked(api.post("/api/v1/enquiries", json=intake), 201)
    enquiry_path = "/api/v1/enquiries/" + enquiry["id"]
    today = datetime.now(ZONE).date()
    tomorrow = datetime.now(ZONE) + timedelta(days=1)
    stock = {"stock_number": "ASTER-DRIVE-1", "model": variant["id"], "colour": "Copper",
             "arrival_date": today.isoformat(), "purpose": "Demonstrator"}
    checked(api.post("/api/v1/stock", json={**stock, "colour": "Blue"}), 422)
    checked(api.post("/api/v1/stock", json=stock), 201)
    drive = checked(api.post("/api/v1/test-drives", json={
        "enquiry_id": enquiry["id"], "advisor": "Maya Rao",
        "start": tomorrow.replace(hour=10, minute=0, second=0, microsecond=0).isoformat(),
    }), 201)
    assert drive["demonstrator"] == stock["stock_number"]

    qualified = checked(api.patch(enquiry_path, json={"status": "Qualified", "note": "Ready for quote.", "revision": 1}))
    deal = checked(api.post(enquiry_path + "/convert", json={}, headers=change_headers(qualified, "catalogue-convert")))
    offer_path = "/api/v1/deals/" + deal["deal_id"] + "/quote-revisions"
    offer = {"valid_until": (today + timedelta(days=5)).isoformat()}
    checked(api.post(offer_path, json=offer, headers={"If-Match": '"1"'}), 409)
    price = checked(api.post(path + "/prices", json={
        "model": variant["id"], "price": "1620000.00", "effective_from": today.isoformat(), "reference": "Retail 2027",
    }), 201)
    quote = checked(api.post(offer_path, json=offer, headers={"If-Match": '"1"'}), 201)
    assert quote["price_revision"] == price["id"]
    assert quote["specification"]["model_year"] == 2027
    assert quote["specification"]["price"] == "1620000.00"
    checked(api.put(path + "/variants", json={**variant, "active": False}, headers=change_headers(created)))
    checked(api.put(path + "/variants", json=variant, headers=change_headers(created)), 412)
    checked(api.post("/api/v1/enquiries", json={**intake, "phone": "919100004151"}), 422)
    assert checked(api.get("/api/v1/quotes/" + quote["id"]))["specification"] == quote["specification"]


def test_branch_roster_controls_intake_and_scheduling(api):
    path = "/api/v1/branch-rules"
    headers = {"If-Match": '"0"'}
    settings = {
        "advisors": ["Asha Menon", "Ravi Singh"],
        "intake_assignment": "Rotation",
        "rotation_advisors": ["Ravi Singh", "Asha Menon"],
    }
    checked(api.put(path, json={**settings, "advisors": ["Asha Menon", "asha menon"]}, headers=headers), 422)
    checked(api.put(path, json={**settings, "rotation_advisors": ["Maya Rao"]}, headers=headers), 422)
    checked(api.put(path, json=settings, headers=headers))
    assert checked(api.get("/api/v1/workspace/options"))["advisors"] == settings["advisors"]

    intake = {"name": "Roster buyer", "source": "Website", "model": "Vela VX AT"}
    enq_path = "/api/v1/enquiries"
    checked(api.post(enq_path, json={**intake, "phone": "919100004120", "owner": "Maya Rao"}), 422)
    enquiries = [
        checked(api.post(enq_path, json={**intake, "phone": f"91910000412{index}"}), 201)
        for index in (1, 2)
    ]
    assert [entry["owner"] for entry in enquiries] == settings["rotation_advisors"]

    tomorrow = datetime.now(ZONE) + timedelta(days=1)
    drive = {
        "enquiry_id": enquiries[0]["id"], "advisor": "Ravi Singh",
        "start": tomorrow.replace(hour=10, minute=0, second=0, microsecond=0).isoformat(),
    }
    checked(api.post("/api/v1/test-drives", json={**drive, "advisor": "Maya Rao"}), 422)
    scheduled = checked(api.post("/api/v1/test-drives", json=drive), 201)
    assert scheduled["advisor"] == "Ravi Singh"


def test_booking_revalidates_provider_stock_and_rolls_back_on_mismatch(api, monkeypatch):
    import httpx
    from app import stock_validation
    from app.commands import now

    deal = qualified_deal(api, "49")
    quote = accepted_quote(api, deal)
    unit = add_unit(api, "REVALIDATE-ME")
    record_deposit(api, deal, "stock-policy-deposit", "25000")
    with MongoClient(os.environ["MONGO_TEST_URI"]) as client:
        db = client[api.app.state.db.name]
        db.stock.update_one({"id": unit["id"]}, {"$set": {
            "inventory_source": "Dealer-management provider", "synced_at": now(), "source_version": "source-1",
        }})
        data = {"quote_id": quote["id"], "unit_id": unit["id"], "buyer_name": deal["customer_name"], "payment_mode": "Cash"}
        booking_headers = change_headers(quote, "dms-booking")
        monkeypatch.delenv("DMS_VERIFY_ENDPOINT", raising=False)
        monkeypatch.delenv("DMS_VERIFY_TOKEN", raising=False)
        checked(api.post("/api/v1/bookings", json=data, headers=booking_headers), 503)
        monkeypatch.setenv("DMS_VERIFY_ENDPOINT", "https://dms.example.test/check")
        monkeypatch.setenv("DMS_VERIFY_TOKEN", "test-only")
        requests = []
        version = "source-2"

        async def fake_request(self, url, *, json, headers):
            assert json["stock_number"] == unit["stock_number"] and json["source_version"] == "source-1"
            requests.append(json)
            return httpx.Response(200, request=httpx.Request("POST", url), json={
                "available": True, "stock_number": unit["stock_number"], "source_version": version,
                "valid_until": (now() + timedelta(minutes=1)).isoformat(),
            })

        monkeypatch.setattr(stock_validation.httpx.AsyncClient, "post", fake_request)
        checked(api.post("/api/v1/bookings", json=data, headers=booking_headers), 409)
        assert db.allocations.count_documents({}) == 0 and db.bookings.count_documents({}) == 0
        assert db.stock.find_one({"id": unit["id"]})["status"] == "Available"
        version = "source-1"
        booking = checked(api.post("/api/v1/bookings", json=data, headers=booking_headers), 201)
        assert checked(api.post("/api/v1/bookings", json=data, headers=booking_headers), 201)["id"] == booking["id"]
        assert len(requests) == 2
        assert db.allocations.find_one({"booking_id": booking["id"]})["source_version"] == "source-1"


def test_customer_erasure_requires_closed_work_recovery_and_released_hold(api):
    from app.commands import now

    enquiry = checked(api.post("/api/v1/enquiries", json={
        "name": "Privacy fixture", "phone": "919100002335", "email": "privacy@example.test",
        "source": "Website", "model": "Vela VX AT",
    }), 201)
    customer_path = "/api/v1/customers/" + enquiry["customer_id"]
    privacy_path = "/api/v1/privacy/customers/" + enquiry["customer_id"] + "/requests"
    case = checked(api.post(privacy_path, json={"reason": "Approved request for reuse test"}), 201)
    case_path = "/api/v1/privacy/cases/" + case["id"]

    def action(name, row, status=200):
        return checked(api.post(case_path + "/" + name, json={"reason": "Supervisor review"}, headers=change_headers(row)), status)

    action("archive", case, 409)
    checked(api.patch("/api/v1/enquiries/" + enquiry["id"], json={
        "status": "Lost", "revision": 1, "note": "File closed",
    }))
    archived = action("archive", case)
    assert api.get(customer_path).status_code == 404
    action("erase", archived, 409)
    restored = action("restore", archived)
    assert restored["status"] == "Restored"
    assert api.get(customer_path).status_code == 200
    case = checked(api.post(privacy_path, json={"reason": "New approved retirement request"}), 201)
    case_path = "/api/v1/privacy/cases/" + case["id"]
    archived = action("archive", case)
    held = action("hold", archived)
    with MongoClient(os.environ["MONGO_TEST_URI"]) as client:
        db = client[api.app.state.db.name]
        db.privacy_cases.update_one({"id": case["id"]}, {"$set": {"recover_until": now() - timedelta(seconds=5)}})
        action("erase", held, 409)
        ready = action("release-hold", held)
        assert action("erase", ready)["status"] == "Erased"
        customer = db.customers.find_one({"id": enquiry["customer_id"]})
        assert customer["privacy_status"] == "Erased"
        assert "phone" not in customer and "email_key" not in customer
        assert db.enquiries.find_one({"id": enquiry["id"]})["name"] == "[Erased]"
        assert db.audit_events.count_documents({"event": "privacy.erase"}) == 1


def test_evidence_worker_defers_hold_and_purges_after_recovery(api, monkeypatch):
    import asyncio
    from pymongo import AsyncMongoClient
    from app import evidence
    from app.commands import now
    from app.worker import process_next

    removed = []

    class Storage:
        def remove(self, key):
            removed.append(key)

    monkeypatch.setattr(evidence, "evidence_storage", lambda: Storage())
    evidence_id = "privacy-file-test"
    with MongoClient(os.environ["MONGO_TEST_URI"]) as client:
        db_name = api.app.state.db.name
        db = client[db_name]
        db.evidence.insert_one({
            "organization_id": "horizon-motors", "branch_id": "indiranagar", "id": evidence_id,
            "booking_id": "historical-file-owner", "category": "Finance", "object_key": "evidence/fixture.pdf",
            "filename": "fixture.pdf", "sha256": "private",
        })
        path = "/api/v1/privacy/evidence/" + evidence_id
        checked(api.post(path + "/archive", json={"reason": "Retention review"}))
        checked(api.post(path + "/restore", json={"reason": "Requested during grace period"}))
        checked(api.post(path + "/archive", json={"reason": "Retention review"}))
        checked(api.post(path + "/hold", json={"reason": "Administrative hold"}))

        async def process():
            async with AsyncMongoClient(os.environ["MONGO_TEST_URI"], tz_aware=True) as async_client:
                assert await process_next(async_client[db_name])

        db.evidence.update_one({"id": evidence_id}, {"$set": {"recover_until": now() - timedelta(seconds=5)}})
        db.jobs.update_many({"evidence_id": evidence_id}, {"$set": {"available_at": now()}})
        asyncio.run(process())
        assert removed == []
        checked(api.post(path + "/release-hold", json={"reason": "Review ended"}))
        asyncio.run(process())
        assert removed == ["evidence/fixture.pdf"]
        record = db.evidence.find_one({"id": evidence_id})
        assert record["privacy_status"] == "Purged" and "object_key" not in record


def test_enterprise_worklists_paginate_equal_timestamps_and_find_older_records(api):
    from app.commands import now

    stamp = now().replace(microsecond=0)
    scope = {"organization_id": "horizon-motors", "branch_id": "indiranagar"}
    with MongoClient(os.environ["MONGO_TEST_URI"]) as client:
        db = client[api.app.state.db.name]
        db.enquiries.insert_many([
            {**scope, "id": f"legacy-{index:03d}", "status": "New", "created_at": stamp,
             "name": f"Earlier fixture {index}", "phone": "919000000001", "model": "Vela VX AT", "source": "Website"}
            for index in range(61)
        ])
        db.enquiries.insert_one({
            **scope, "branch_id": "outside-workspace", "id": "legacy-999", "status": "New",
            "created_at": stamp, "name": "Earlier fixture 0", "model": "Vela VX AT",
        })
    endpoint = "/api/v1/worklists/enquiries"
    before = checked(api.get(endpoint, params={"q": "Earlier fixture 0"}))
    assert [item["id"] for item in before["items"]] == ["legacy-000"]
    # A stable ID tie-break permits paging across identical BSON timestamps.
    results = []
    cursor = None
    while True:
        params = {"status": "New", "limit": 11}
        if cursor:
            params["cursor"] = cursor
        page = checked(api.get(endpoint, params=params))
        results.extend(row["id"] for row in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            break
        assert api.get(endpoint, params={"cursor": cursor, "status": "Lost"}).status_code == 422
    assert results == [f"legacy-{index:03d}" for index in range(60, -1, -1)]

    created = checked(api.post("/api/v1/enquiries", json={
        "name": "Élodie Martin", "phone": "+91 90001 28939", "source": "Website", "model": "Vela VX AT",
    }), 201)
    assert "search_keys" not in created
    phone = checked(api.get(endpoint, params={"q": "+91 (90001)"}))
    assert [item["id"] for item in phone["items"]] == [created["id"]]
    first_name = checked(api.get(endpoint, headers={"X-Fieldwork-Search": "%C3%89LODIE"}))
    assert [item["id"] for item in first_name["items"]] == [created["id"]]
    assert api.get(endpoint, params={"q": "other"}, headers={"X-Fieldwork-Search": "other"}).status_code == 422
    assert api.get(endpoint, params={"cursor": "invalid"}).status_code == 422
    assert api.get("/api/v1/worklists/stock", params={"status": "Qualified"}).status_code == 422


def test_assigned_worklists_resolve_customer_and_deal_visibility(api, monkeypatch):
    from app.access import SESSION, token_hash
    from app.commands import now

    account = qualified_deal(api, "96")
    quote = accepted_quote(api, account)
    record_deposit(api, account, "worklist-scope", "25000")
    booking = checked(api.post("/api/v1/bookings", json={
        "quote_id": quote["id"], "buyer_name": account["customer_name"], "payment_mode": "Cash",
    }, headers=change_headers(quote, "worklist-booking")), 201)
    other = checked(api.post("/api/v1/enquiries", json={
        "name": "Other assignment", "phone": "919000008765", "owner": "Arjun Mehta",
        "model": "Vela VX AT", "source": "Website",
    }), 201)
    config = {
        "OIDC_ISSUER": "https://id.example.com", "OIDC_CLIENT_ID": "fieldwork-worklist",
        "OIDC_CLIENT_SECRET": "fixture", "FIELDWORK_WEB_ORIGIN": "https://crm.example.com",
        "FIELDWORK_ENV": "production",
    }
    for key, value in config.items():
        monkeypatch.setenv(key, value)
    uri = os.environ["MONGO_TEST_URI"]
    database = api.app.state.db.name
    with MongoClient(uri) as client:
        db = client[database]
        db.memberships.insert_one({
            "issuer": config["OIDC_ISSUER"], "subject": "worklist-actor", "organization_id": "horizon-motors",
            "branch_id": "indiranagar", "active": True, "permissions": ["sales.read"],
            "record_scope": "Assigned", "advisor": "Maya Rao",
        })
        db.web_sessions.insert_one({
            "token": token_hash("worklist-session"), "subject": "worklist-actor",
            "csrf": "worklist-fixture", "expires_at": now() + timedelta(hours=1),
        })
    with TestClient(create_app(uri, database), base_url=config["FIELDWORK_WEB_ORIGIN"]) as protected:
        assert protected.get("/api/v1/health/live").status_code == 200
        assert protected.get("/api/v1/health/ready").status_code == 200
        assert protected.get("/docs").status_code == 404
        assert protected.get("/api/v1/worklists/customers").status_code == 401
        protected.cookies.set(SESSION, "worklist-session")
        customers = checked(protected.get("/api/v1/worklists/customers"))["items"]
        assert [item["id"] for item in customers] == [account["customer_id"]]
        assert other["customer_id"] not in {item["id"] for item in customers}
        assert [item["id"] for item in checked(protected.get("/api/v1/worklists/bookings"))["items"]] == [booking["id"]]
        assert protected.get("/api/v1/worklists/stock").status_code == 403

    with MongoClient(uri) as client:
        client[database].schema_migrations.delete_one({"_id": SCHEMA_VERSION})
    with pytest.raises(RuntimeError, match="Apply the database schema"):
        with TestClient(create_app(uri, database), base_url=config["FIELDWORK_WEB_ORIGIN"]):
            pass
