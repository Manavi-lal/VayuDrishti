"""Rule-based, time-phased action plan. Rules are transparent and easy to defend
to judges / authorities. Tune thresholds with an NDMA SOP (look up the real ones)."""

PLAYBOOK = [
    # (max_hours_to_impact, min_level, actions)
    (48, "MODERATE", ["Issue cyclone watch to district control rooms",
                      "Advise fishermen to return to harbour; suspend sea operations",
                      "Pre-position NDRF/SDRF teams and check shelter readiness"]),
    (36, "HIGH", ["Start public alerts (SMS/radio/sirens) in low-lying blocks",
                  "Stock food, drinking water, medicines at cyclone shelters",
                  "Secure power and telecom restoration crews"]),
    (24, "HIGH", ["Begin evacuation of vulnerable coastal and low-lying areas",
                  "Open cyclone shelters; move hospitals' critical patients inland",
                  "Close schools/ports; halt rail and road movement in the path"]),
    (12, "MODERATE", ["Complete evacuation; people stay indoors",
                      "Shut down power in flood-prone zones as a safety measure",
                      "Keep search-and-rescue teams on standby at the district HQ"]),
]
ORDER = {"LOW": 0, "MODERATE": 1, "HIGH": 2, "EXTREME": 3}


def action_plan(eta_hours, risk_level):
    """Return the actions that apply now for a district."""
    if eta_hours is None or risk_level == "LOW":
        return ["Monitor forecast updates"]
    out = None
    for max_h, min_level, acts in PLAYBOOK:  # PLAYBOOK is ordered 48h -> 12h
        if eta_hours <= max_h and ORDER[risk_level] >= ORDER[min_level]:
            out = acts  # keep the most urgent phase that applies right now
    return out or ["Monitor forecast updates"]
