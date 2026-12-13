from ..policy import has_permission


def readiness_view(result):
    """Keep financial evidence and amounts within the corresponding field grants."""
    restricted = {
        gate for gate, permission in (("balance", "payments.read"), ("finance", "finance.read"),
                                      ("trade_in", "finance.read"), ("insurance", "finance.read"))
        if not has_permission(permission)
    }
    gates = [
        ({**gate, "reference": None, "status": "Complete" if gate["ready"] else "Pending"}
         if gate["id"] in restricted else gate)
        for gate in result["gates"]
    ]
    for gate in gates:
        target = gate.get("source")
        if target and (gate["id"] in restricted or not has_permission(
            {"stock": "stock.read", "dependencies": "finance.read"}.get(target["type"], "sales.read")
        )):
            gate.pop("source", None)
    view = {**result, "gates": gates}
    if not has_permission("payments.read"):
        view.pop("remaining_balance", None)
    if not has_permission("finance.read"):
        view.pop("trade_in_credit", None)
        view.pop("approved_funding", None)
    return view
