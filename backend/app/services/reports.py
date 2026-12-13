from datetime import date, datetime, time, timedelta
from decimal import Decimal

from ..branch_rules import branch_rules, business_minutes
from ..catalogue import branch_variants
from ..commands import now
from ..errors import ApplicationError
from ..models.reporting import SalesFilters
from ..policy import advisor_scope, visible_query
from ..views.reports import source_record
from ..workspace import current_actor, new_record, scoped


async def sales_report(db, filters: SalesFilters):
    start, end, model, advisor, source, customer_type, cutoff = (
        filters.start, filters.end, filters.model, filters.advisor, filters.source, filters.customer_type, filters.cutoff,
    )
    rules, _ = await branch_rules(db)
    local_date = now().astimezone(rules.zone).date()
    end = end or local_date
    start = start or end.replace(day=1)
    if start > end or (end - start).days > 366 or end >= date.max or cutoff == date.max:
        raise ApplicationError(422, "Select a date range of up to one year.")
    bounds = {"$gte": datetime.combine(start, time.min, rules.zone),
              "$lt": datetime.combine(end + timedelta(days=1), time.min, rules.zone)}
    enquiry_filters = {key: value for key, value in {"model": model, "owner": advisor, "source": source}.items() if value}

    if customer_type:
        enquiry_filters["fleet_account_id"] = {"$type": "string"} if customer_type == "Fleet" else None

    booking_model = {"$or": [{"model": model}, {"order_lines.model": model}]} if model else {}
    customer_scope = {key: value for key, value in enquiry_filters.items() if key != "model"}
    async def filter_bookings(records):
        if not customer_scope:
            return records
        deal_ids = {row["id"] async for row in db.deals.find(await visible_query(db.deals), {"id": 1, "enquiry_id": 1})
                    if row["enquiry_id"] in visible_enquiries}
        return [record for record in records if record["deal_id"] in deal_ids]

    visible_enquiries = set()
    if customer_scope:
        visible_enquiries = {row["id"] async for row in db.enquiries.find(await visible_query(db.enquiries, **customer_scope), {"id": 1})}
    bookings = await filter_bookings([row async for row in db.bookings.find(await visible_query(db.bookings, 
        confirmed_at=bounds, **booking_model
    ))])
    delivered = [row async for row in db.deliveries.find(await visible_query(db.deliveries, actual_at=bounds, **({"model": model} if model else {})))]
    if customer_scope:
        matching = await filter_bookings([row async for row in db.bookings.find(await visible_query(db.bookings, id={"$in": [delivery["booking_id"] for delivery in delivered]}))])
        allowed = {row["id"] for row in matching}
        delivered = [row for row in delivered if row["booking_id"] in allowed]
    reversals = {row["delivery_id"] async for row in db.delivery_reversals.find(await visible_query(db.delivery_reversals, 
        delivery_id={"$in": [delivery["id"] for delivery in delivered]},
    ))}
    active_deliveries = [row for row in delivered if row["id"] not in reversals]
    period_enquiries = [row async for row in db.enquiries.find(await visible_query(
        db.enquiries, **enquiry_filters, **{"$or": [
            {"received_at": bounds}, {"received_at": None, "created_at": bounds},
        ]},
    ))]
    cutoff = cutoff or local_date
    if cutoff < end:
        raise ApplicationError(422, "Choose a cohort cutoff on or after the intake period.")
    before_cutoff = datetime.combine(cutoff + timedelta(days=1), time.min, rules.zone)
    enquiry_ids = [row["id"] for row in period_enquiries]
    cohort_deals = [row["id"] async for row in db.deals.find(await visible_query(db.deals, enquiry_id={"$in": enquiry_ids}), {"id": 1})]
    cohort_bookings = [row async for row in db.bookings.find(await visible_query(db.bookings, deal_id={"$in": cohort_deals},
                                                                    confirmed_at={"$lt": before_cutoff}))]
    cohort_booking_ids = [row["id"] for row in cohort_bookings]
    cohort_deliveries = [row async for row in db.deliveries.find(await visible_query(db.deliveries, 
        booking_id={"$in": cohort_booking_ids}, actual_at={"$lt": before_cutoff},
    ))]
    cohort_reversals = {row["delivery_id"] async for row in db.delivery_reversals.find(await visible_query(db.delivery_reversals, 
        delivery_id={"$in": [row["id"] for row in cohort_deliveries]}, created_at={"$lt": before_cutoff},
    ))}
    drive_statuses = ["Completed", "No-show"]
    if rules.late_drive_cancellation_minutes:
        drive_statuses.append("Cancelled")
    drive_filters = {key: value for key, value in {"model": model, "advisor": advisor}.items() if value}
    drives = [row async for row in db.drives.find(await visible_query(db.drives, end=bounds, status={"$in": drive_statuses}, **drive_filters))]
    late_cutoff = timedelta(minutes=rules.late_drive_cancellation_minutes)
    drives = [row for row in drives if row["status"] != "Cancelled"
              or (row.get("cancelled_at") and row["cancelled_at"] >= row["start"] - late_cutoff)]
    if source or customer_type:
        drives = [row for row in drives if row["enquiry_id"] in visible_enquiries]
    stock = [row async for row in db.stock.find(scoped(purpose="Sellable", **({"model": model} if model else {})))]
    items = (model,) if model else sorted(
        {variant["id"] for variant in await branch_variants(db)} | {row["model"] for row in stock}
    )
    demand = [row async for row in db.enquiries.find(await visible_query(db.enquiries, status={"$in": ["New", "Contacted", "Qualified"]}, **enquiry_filters))]
    unallocated = await filter_bookings([row async for row in db.bookings.find(await visible_query(
        db.bookings, status={"$in": ["Confirmed", "Partially delivered"]}, unit_id=None, **booking_model,
    ))])
    fleet_ids = [row["id"] for row in unallocated if row.get("fleet")]
    fleet_counts = {}
    async for row in db.allocations.find(scoped(booking_id={"$in": fleet_ids}, status={"$in": ["Active", "Delivered"]})):
        key = (row["booking_id"], row["model"])
        fleet_counts[key] = fleet_counts.get(key, 0) + 1
    pending = {item: 0 for item in items}
    for row in unallocated:
        if row.get("fleet"):
            for line in row["order_lines"]:
                if line["model"] in pending and fleet_counts.get((row["id"], line["model"]), 0) < line["quantity"]:
                    pending[line["model"]] += 1
        elif row["model"] in pending:
            pending[row["model"]] += 1
    contacted_in_time = [row for row in period_enquiries if row.get("first_contact_at") and
                         business_minutes(row.get("received_at") or row["created_at"], row["first_contact_at"], rules) <= rules.first_contact_minutes]
    historical = sum(bool(row.get("historical_import")) for row in period_enquiries)
    cancelled = [row for row in bookings if row["status"] == "Cancelled"]
    known_value = [row for row in active_deliveries if row.get("total") is not None]
    total = sum((row["total"].to_decimal() for row in known_value), Decimal(0))
    result = {
        "start": start.isoformat(), "end": end.isoformat(), "timezone": rules.timezone, "computed_at": now(), "currency": "INR",
        "enquiries": {"count": len(period_enquiries), "basis": "Enquiry intake date", "ids": [row["id"] for row in period_enquiries]},
        "confirmations": {"count": len(bookings), "basis": "Booking confirmation date", "ids": [row["id"] for row in bookings]},
        "cancellations": {"count": len(cancelled), "basis": "Subsequent cancellation within the confirmation cohort",
                          "ids": [row["id"] for row in cancelled]},
        "response_sla": {"count": len(contacted_in_time), "eligible": len(period_enquiries),
                         "target_business_minutes": rules.first_contact_minutes, "historical_imports": historical,
                         "hours": {"weekdays": sorted(rules.weekdays), "opens_at": rules.opens_at.isoformat(),
                                   "closes_at": rules.closes_at.isoformat(), "timezone": rules.timezone},
                         "ids": [row["id"] for row in contacted_in_time]},
        "active_confirmation_cohort": len(bookings) - len(cancelled),
        "conversion_cohort": {
            "cutoff": cutoff.isoformat(), "enquiries": len(period_enquiries),
            "booked": len({row["deal_id"] for row in cohort_bookings}),
            "delivered": len({row["booking_id"] for row in cohort_deliveries if row["id"] not in cohort_reversals}),
        },
        "activity_ratio": {"confirmations": len(bookings), "enquiries": len(period_enquiries)},
        "drive_attendance": {
            "eligible": len(drives), "completed": sum(row["status"] == "Completed" for row in drives),
            "basis": "Scheduled end date",
            "count": len(drives), "ids": [row["id"] for row in drives],
            "late_cancellations": sum(row["status"] == "Cancelled" for row in drives),
            "late_cancellation_minutes": rules.late_drive_cancellation_minutes,
        },
        "model_demand": [{
            "model": item, "active_enquiries": sum(row["model"] == item for row in demand),
            "available": sum(row["model"] == item and row["status"] == "Available" for row in stock),
            "allocated": sum(row["model"] == item and row["status"] == "Allocated" for row in stock),
            "unallocated_bookings": pending[item],
            "stock_age": stock_age((row for row in stock if row["model"] == item and row["status"] in {"Available", "Held", "Allocated"}), local_date),
        } for item in items],
        "delivered": {"count": len(active_deliveries), "basis": "Actual handover date, excluding reversed deliveries",
                      "ids": [row["id"] for row in active_deliveries], "quote_value": format(total, ".2f"),
                      "unknown_quote_values": len(active_deliveries) - len(known_value)},
    }

    result["data_quality"] = {
        "bookings_without_confirmation_date": await db.bookings.count_documents(await visible_query(
            db.bookings, confirmed_at={"$not": {"$type": "date"}}, **booking_model,
        )),
        "handovers_without_actual_date": await db.deliveries.count_documents(await visible_query(
            db.deliveries, actual_at={"$not": {"$type": "date"}}, **({"model": model} if model else {}),
        )),
        "missing_dates_basis": "Visible branch records with the selected variant, across all dates",
    }

    snapshot = new_record(kind="Sales report", actor=current_actor.get(), advisor_scope=advisor_scope(), report=result,
                          expires_at=now() + timedelta(hours=2))
    await db.report_snapshots.insert_one(snapshot)
    return {**result, "snapshot_id": snapshot["id"]}


def stock_age(units, as_of):
    result = {name: 0 for name in ("under_30", "days_30_to_59", "days_60_plus", "unknown")}
    for unit in units:
        try:
            age = (as_of - date.fromisoformat(unit["arrival_date"])).days
        except (KeyError, TypeError, ValueError):
            result["unknown"] += 1
            continue
        bucket = "unknown" if age < 0 else "under_30" if age < 30 else "days_30_to_59" if age < 60 else "days_60_plus"
        result[bucket] += 1
    return result


REPORT_SOURCES = {
    "enquiries": ("enquiries", "created_at"),
    "response_sla": ("enquiries", "created_at"),
    "confirmations": ("bookings", "confirmed_at"),
    "cancellations": ("bookings", "cancelled_at"),
    "delivered": ("deliveries", "actual_at"),
    "drive_attendance": ("drives", "end"),
}


async def report_records(db, snapshot_id, measure, offset, limit):
    snapshot = await db.report_snapshots.find_one(scoped(
        id=snapshot_id, kind={"$in": [None, "Sales report"]}, actor=current_actor.get(), advisor_scope=advisor_scope(), expires_at={"$gt": now()},
    ))
    if not snapshot:
        raise ApplicationError(404, "This report snapshot is unavailable. Run the report again.")
    record_ids = snapshot["report"].get(measure, {}).get("ids", [])
    selected = record_ids[offset:offset + limit]
    source, date_field = REPORT_SOURCES[measure]
    collection = db[source]
    query = await visible_query(collection, id={"$in": selected})
    fields = {field: 1 for field in ("id", "customer_id", "enquiry_id", "model", "status", date_field)
              + (("received_at",) if source == "enquiries" else ())
              + (("total", "booking_id") if measure == "delivered" else ())}
    found = await collection.find(query, fields).to_list()
    if source == "drives":
        enquiries = await db.enquiries.find(
            scoped(id={"$in": [row["enquiry_id"] for row in found]}), {"id": 1, "customer_id": 1},
        ).to_list()
        customers_by_enquiry = {row["id"]: row.get("customer_id") for row in enquiries}
        for drive in found:
            drive["customer_id"] = customers_by_enquiry.get(drive["enquiry_id"])
    customer_ids = {row["customer_id"] for row in found if row.get("customer_id")}
    restricted = set(await db.customers.distinct("id", scoped(
        id={"$in": list(customer_ids)}, privacy_status={"$in": ["Archived", "Erased"]},
    ))) if customer_ids else set()
    rows = {row["id"]: source_record(row, "received_at" if source == "enquiries" and row.get("received_at") else date_field)
            for row in found if row.get("customer_id") not in restricted}
    return {"items": [rows.get(record_id, {"unavailable": True}) for record_id in selected],
            "next_offset": offset + limit if offset + limit < len(record_ids) else None,
            "count": len(record_ids)}
