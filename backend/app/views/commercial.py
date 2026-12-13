from html import escape
from zoneinfo import ZoneInfo

from ..commands import now, render_record


def quote_view(quote):
    view = render_record(quote)
    local_day = now().astimezone(ZoneInfo(quote.get("quote_timezone", "Asia/Kolkata"))).date()
    if view["status"] in {"Draft", "Pending approval", "Approved", "Issued", "Accepted"} and view["valid_until"] < local_day.isoformat():
        view["status"] = "Expired"
    return view


def quotation_html(view, customer):
    lines = "".join(
        "<tr><th scope='row'>" + escape(line["description"]) + (" (estimate)" if line["estimated"] else "") +
        "</th><td>" + escape(line["amount"]) + "</td></tr>" for line in view["lines"]
    )
    html = (
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Fieldwork quotation</title><style>"
        "body{font:16px system-ui;max-width:700px;margin:40px auto;padding:0 20px;color:#172235}"
        "table{width:100%;border-collapse:collapse}th,td{border-bottom:1px solid #ccd3df;padding:10px;text-align:left}"
        "td{text-align:right}caption{text-align:left;font-weight:bold;padding:10px 0}</style>"
        "<h1>Vehicle quotation</h1><p>Customer " + escape(customer["name"]) + "</p><p>" +
        escape(view["model"]) + " · Revision " + str(view["number"]) + " · " + escape(view["status"]) +
        "</p><p>Valid through " + escape(view["valid_until"]) + " " + escape(view.get("quote_timezone", "Asia/Kolkata")) + "</p><table><caption>Amounts in " +
        escape(view["currency"]) + "</caption><tbody>" + lines + "</tbody><tfoot><tr><th scope='row'>Payable total</th><td>" +
        escape(view["total"]) + "</td></tr></tfoot></table></html>"
    )
    return html
