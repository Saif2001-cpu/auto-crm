from ..commands import render_record


def source_record(record, date_field):
    view = render_record({key: record[key] for key in ("id", "model", "status", "booking_id", "total", date_field) if key in record})
    view["date"] = view.pop(date_field, None)
    return view
