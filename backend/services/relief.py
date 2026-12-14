"""Relief planning: evacuation priorities, shelter gaps, and LP-based supply allocation.

Population figures are DISTRICT TOTALS (an upper bound), NOT impact estimates.
Evacuation targets / per-person needs come from `planning_assumptions` in Settings - they are
placeholders to be replaced with SDMA/NDMA SOP values. Everything here needs human review.
"""
import math

import numpy as np
from scipy.optimize import linprog

from .. import db

PRIORITY_CLASSES = ("CRITICAL", "VERY HIGH", "HIGH", "MODERATE")


def _allocate(needs, weights, supply):
    """Maximise sum_i w_i * (x_i / need_i)  s.t. 0<=x_i<=need_i, sum x_i <= supply  (linear program)."""
    needs = np.asarray(needs, float)
    if needs.sum() <= 0:
        return np.zeros_like(needs)
    if supply >= needs.sum():
        return needs.copy()
    safe = np.where(needs > 0, needs, 1.0)
    res = linprog(c=-(np.asarray(weights) / safe), A_ub=[np.ones_like(needs)], b_ub=[supply],
                  bounds=[(0, n) for n in needs], method="highs")
    return res.x if res.success else np.zeros_like(needs)


def plan(rows, settings):
    pa = settings["planning_assumptions"]
    res = {r["name"]: r for r in db.q("SELECT * FROM resources")}
    targets = [r for r in rows if r["risk_class"] in PRIORITY_CLASSES and r["probability"] > 0]
    out = []
    for r in targets:
        evac = round(r["population"] * pa["evac_fraction"].get(r["risk_class"], 0))
        gap = max(0, evac - r["shelter_capacity"])
        pd_ = pa["days"]
        out.append({
            "district": r["district"], "state": r["state"], "risk_class": r["risk_class"], "score": r["score"],
            "eta_hours": r["eta_hours"], "population_district_total": r["population"],
            "planning_evacuation_target": evac, "shelters": r["shelters"], "shelter_capacity": r["shelter_capacity"],
            "shelter_data_class": r["shelter_data_class"], "shelter_gap": gap,
            "needs": {"drinking_water": round(evac * pa["water_l_per_person_day"] * pd_),
                      "food": round(evac * pa["food_kg_per_person_day"] * pd_),
                      "rescue_teams": math.ceil(evac / 100000 * pa["rescue_teams_per_100k_evacuees"]) if evac else 0},
            "priority_weight": round(r["score"] / 100 + (0.3 if gap > 0 else 0), 3),
            "evacuation_priority_actions": r["actions"],
        })
    out.sort(key=lambda d: -d["priority_weight"])
    alloc_summary = {}
    for key in ("drinking_water", "food", "rescue_teams"):
        supply = float(res.get(key, {}).get("available", 0))
        needs = [d["needs"][key] for d in out]
        x = _allocate(needs, [d["priority_weight"] for d in out], supply)
        if key == "rescue_teams":
            x = np.floor(x + 1e-9)
        for d, v in zip(out, x):
            d.setdefault("allocation", {})[key] = round(float(v))
        alloc_summary[key] = {"available": supply, "unit": res.get(key, {}).get("unit"), "total_need": sum(needs),
                              "allocated": round(float(np.sum(x)))}
    return {"districts": out, "supply_summary": alloc_summary, "planning_assumptions": pa,
            "method": "Linear program maximising priority-weighted coverage per resource (scipy HiGHS).",
            "data_notes": ["Shelters are DEMO data until you upload the real shelter registry.",
                           "Medical facilities, critical infrastructure and rescue-team rosters: no dataset loaded.",
                           "Set available supplies via POST /api/relief/supplies (Relief page)."],
            "requires_authorised_review": True}


def set_supply(name, available):
    if name not in ("drinking_water", "food", "rescue_teams") or available < 0:
        raise ValueError("invalid resource or amount")
    db.x("UPDATE resources SET available=? WHERE name=?", (float(available), name))


def add_shelter(data):
    cap = int(data["capacity"])
    if cap <= 0 or not data.get("district") or not data.get("name"):
        raise ValueError("district, name and positive capacity required")
    return db.x("INSERT INTO shelters(district,name,capacity,lat,lon,data_class) VALUES(?,?,?,?,?,?)",
                (data["district"], data["name"][:120], cap, data.get("lat"), data.get("lon"), "user_entered"))
