"""Integration tests against a live server (tests/conftest.py starts it)."""
import io

import numpy as np
import requests


def test_health_and_labelled_demo_data(anon):
    assert anon.get("/api/health").json()["status"] == "ok"
    o = anon.get("/api/overview").json()
    assert o["cyclone"]["is_demo"] is True and "SYNTHETIC" in o["cyclone"]["data_label"]
    assert o["current"]["data_class"] == "synthetic_demo" and o["disclaimer"]


def test_forecast_has_uncertainty_and_unsupported_leads(anon):
    c = anon.get("/api/cyclone/DEMO-2026-01").json()
    steps = c["forecast"]["steps"]
    f = c["forecast"]
    assert f["validation"]["evaluated"] is True
    ok = set(anon.get("/api/analytics/backtest").json()["supported_track_leads_h"])
    assert [s["lead_h"] for s in steps] == [h for h in (6, 12, 24, 48, 72) if h in ok]      # only validated leads
    assert all(s["cone_radius_km"] >= 0 and s["wind_p10"] <= s["wind_p90"] for s in steps)
    assert all((s["category"] is None) == (not s["wind_validated"]) for s in steps)           # intensity only if validated
    assert {96, 120} <= set(f["unsupported_leads_h"]) and f["limitations"]
    assert "EXPERIMENTAL" in f["forecast_class"] and f["official_reference"]["track_error_km"]
    assert c["detection"]["official_classification"] is False
    assert c["official_forecast_comparison"]["available"] is False
    assert "ens" not in c


def test_forecast_is_reproducible(anon):
    a = anon.get("/api/cyclone/DEMO-2026-01").json()["forecast"]["steps"]
    b = anon.get("/api/cyclone/DEMO-2026-01").json()["forecast"]["steps"]
    assert a == b


def test_district_risk_transparent(anon):
    rows = anon.get("/api/risk/districts").json()["districts"]
    assert rows == sorted(rows, key=lambda r: (-r["score"], r["district"]))
    classes = {"LOW", "MODERATE", "HIGH", "VERY HIGH", "CRITICAL"}
    for r in rows:
        assert r["risk_class"] in classes and r["current_risk"] in classes
        assert abs(sum(r["breakdown"].values()) - r["score"]) < 0.5
        assert "PROXY" in r["basis"]["rainfall"] and r["critical_infrastructure"] is None
    assert any(r["score"] > 0 for r in rows)


def test_location_risk_manual_and_gps(anon):
    r = anon.post("/api/location/risk", {"district": "Puri"}).json()
    assert r["location"]["district"] == "Puri" and 0 <= r["probability_in_hazard_footprint"] <= 1
    assert "Distance alone" in r["method"]
    g = anon.post("/api/location/risk", {"lat": 20.3, "lon": 85.8}).json()
    assert g["distance_to_centre_km"] > 0
    assert anon.post("/api/location/risk", {"lat": 200, "lon": 0}).status_code == 400
    assert anon.post("/api/location/risk", {"district": "Atlantis"}).status_code == 400


def test_auth_and_roles(anon, admin, server):
    assert requests.post(server + "/api/auth/login", json={"email": "admin@vayudrishti.local", "password": "x"}).status_code == 401
    assert anon.get("/api/auth/me").status_code == 401
    assert admin.get("/api/auth/me").json()["role"] == "admin"
    r = requests.post(server + "/api/auth/register", json={"email": "pub@example.com", "password": "password123", "name": "P"})
    assert r.status_code == 201
    from tests.conftest import Client
    user = Client(server).login("pub@example.com", "password123")
    assert user.get("/api/auth/me").json()["role"] == "user"
    assert user.get("/api/admin/settings").status_code == 403
    assert user.post("/api/alerts/AL-X/approve").status_code == 403
    assert anon.get("/api/admin/audit").status_code == 401
    assert requests.post(server + "/api/auth/register", json={"email": "pub@example.com", "password": "password123"}).status_code == 400


def test_public_cannot_change_thresholds(anon, admin):
    assert anon.put("/api/admin/settings", {"alert_rules": {"watch_hours": 1}}).status_code == 401
    assert admin.put("/api/admin/settings", {"risk_weights": {"wind": 0.9}}).status_code == 400
    ok = admin.put("/api/admin/settings", {"alert_rules": {"expiry_hours": 12}})
    assert ok.status_code == 200 and ok.json()["alert_rules"]["expiry_hours"] == 12


def test_alert_lifecycle_approval_and_notifications(anon, mgr, admin):
    active = anon.get("/api/alerts?status=active").json()
    assert active, "demo storm should raise alerts"
    a = next(x for x in active if x["source"] == "MODEL")
    assert a["status"] == "PENDING_APPROVAL" and "MODEL (unofficial)" in a["payload"]["source"]
    assert a["payload"]["limitations"] and a["payload"]["recommended_actions"]
    # dispatching before approval is refused
    assert mgr.post("/api/notifications/dispatch", {"alert_id": a["id"]}).status_code == 400
    # registration needs consent; district-specific
    bad = anon.post("/api/notifications/register", {"name": "R", "channels": ["in_app"], "language": "en",
                                                    "district": a["district"], "consent": False})
    assert bad.status_code == 400
    ok = anon.post("/api/notifications/register", {"name": "R", "channels": ["in_app", "email"], "email": "r@example.com",
                                                   "language": "hi", "district": a["district"], "consent": True})
    assert ok.status_code == 201
    assert mgr.post(f"/api/alerts/{a['id']}/approve").status_code == 200
    d1 = mgr.post("/api/notifications/dispatch", {"alert_id": a["id"]}).json()
    assert d1["mode"] == "test" and d1["queued"] >= 2
    d2 = mgr.post("/api/notifications/dispatch", {"alert_id": a["id"]}).json()
    assert d2["queued"] == 0 and d2["duplicates_skipped"] >= 2          # no duplicate messages
    log = mgr.get("/api/notifications").json()
    assert all(n["status"] == "TEST_LOGGED" for n in log if n["alert_id"] == a["id"])   # nothing really sent
    assert all("email" not in n and "phone" not in n for n in log)                         # no PII in the log
    detail = anon.get(f"/api/alerts/{a['id']}").json()
    assert [e["event"] for e in detail["events"]][:2] == ["CREATED", "APPROVED"]
    # admin can read registrations (PII); public cannot
    assert admin.get("/api/admin/registrations").status_code == 200
    assert anon.get("/api/admin/registrations").status_code == 401


def test_escalation_when_storm_advances(met, anon):
    r = met.post("/api/demo/step", {"step": 14})
    assert r.status_code == 200
    ch = [c[1] for c in r.json()["alert_changes"]]
    assert ch, "moving the storm must change at least one alert"
    r2 = met.post("/api/demo/step", {"step": 14}).json()
    assert r2["alert_changes"] == [], "re-evaluating unchanged state must not create duplicate alerts"
    met.post("/api/demo/step", {"step": 10})


def test_official_alert_takes_precedence(mgr, anon):
    active = [x for x in anon.get("/api/alerts?status=active").json() if x["source"] == "MODEL"]
    target = active[0]
    r = mgr.post("/api/alerts/official", {"district": target["district"], "state": target["state"],
                                          "level": "EMERGENCY", "text": "IMD bulletin test #1", "hours": 24})
    assert r.status_code == 201
    after = anon.get(f"/api/alerts/{target['id']}").json()
    assert after["status"] == "SUPERSEDED"
    assert mgr.post("/api/alerts/official", {"district": "Puri", "level": "EMERGENCY", "text": ""}).status_code == 400


def test_override_and_cancel(mgr, anon):
    active = [x for x in anon.get("/api/alerts?status=active").json() if x["source"] == "MODEL"]
    a = active[0]
    assert mgr.post(f"/api/alerts/{a['id']}/override", {"level": "WATCH", "reason": "local review"}).status_code == 200
    assert anon.get(f"/api/alerts/{a['id']}").json()["level"] == "WATCH"
    assert mgr.post(f"/api/alerts/{a['id']}/cancel", {"reason": "test"}).status_code == 200
    assert mgr.post(f"/api/alerts/{a['id']}/approve").status_code == 400    # cannot approve a cancelled alert
    assert mgr.post(f"/api/alerts/{a['id']}/override", {"level": "NOPE", "reason": "x"}).status_code == 400


def test_relief_plan_respects_supply(mgr, anon):
    assert anon.get("/api/relief/plan").status_code == 401
    mgr.post("/api/relief/supplies", {"name": "drinking_water", "available": 100000})
    mgr.post("/api/relief/supplies", {"name": "rescue_teams", "available": 5})
    p = mgr.get("/api/relief/plan").json()
    assert p["requires_authorised_review"] is True and p["supply_summary"]["drinking_water"]["allocated"] <= 100000
    assert p["supply_summary"]["rescue_teams"]["allocated"] <= 5
    assert all(d["allocation"]["food"] == 0 for d in p["districts"])         # no food supply set
    assert mgr.post("/api/relief/supplies", {"name": "gold", "available": 1}).status_code == 400
    assert mgr.post("/api/relief/shelters", {"district": "Puri", "name": "Test hall", "capacity": 500}).status_code == 201


def test_dataset_upload_validate_import(met, anon):
    assert anon.post("/api/datasets/upload", files={"file": ("a.csv", b"x")}).status_code == 401
    csv = ("sid,time,lat,lon,wind_kt,pressure_hpa\n" + "\n".join(
        f"UP1,2025-05-0{1 + i // 4}T{(i % 4) * 6:02d}:00:00Z,{12 + i * 0.4},{88 - i * 0.2},{30 + i * 4},{1000 - i * 2}"
        for i in range(8))).encode()
    r = met.post("/api/datasets/upload", files={"file": ("track.csv", csv)})
    assert r.status_code == 201 and r.json()["report"]["status"] == "VALID"
    did = r.json()["dataset_id"]
    rep2 = met.post("/api/datasets/upload", files={"file": ("track.csv", csv)}).json()["report"]
    assert any("duplicate" in w for w in rep2["warnings"])
    bad = met.post("/api/datasets/upload", files={"file": ("bad.csv", b"a,b\n1,2\n")})
    assert bad.status_code == 422
    imp = met.post(f"/api/datasets/{did}/import", {"cyclone_id": "UP-2025", "name": "Uploaded", "data_class": "historical",
                                                      "wind_unit": "kt"}).json()
    assert imp["imported"] == 8
    detail = anon.get("/api/cyclone/UP-2025").json()
    assert detail["cyclone"]["data_class"] == "historical" and "SYNTHETIC" not in detail["cyclone"]["data_label"]
    assert met.post(f"/api/datasets/{did}/import", {"cyclone_id": "X", "wind_unit": "furlongs"}).status_code == 400


def test_cloud_detection_endpoint(met):
    bt = np.full((40, 40), 285.0)
    bt[10:25, 10:25] = 205.0
    buf = io.BytesIO()
    np.save(buf, bt)
    r = met.post("/api/detect/cloud", files={"file": ("bt.npy", buf.getvalue())}).json()
    assert r["detected"] and r["experimental"] and r["area_px"] == 225


def test_templates_backtest_and_sources(anon, admin):
    t = anon.get("/api/messages/templates?district=Puri&hours=18").json()
    assert set(t) == {"en", "hi", "or", "bn", "te", "ta"}
    b = anon.get("/api/analytics/backtest").json()
    assert b["synthetic"] is False and "IBTrACS" in b["training_data"] and len(b["results"]) == 12
    assert b["n_cases"] > 0 and "held out" in b["split"] and b["n_test_storms"] > 0
    assert all(len(r["track_err_km_model_ci95"]) == 2 for r in b["results"])
    names = {s["name"]: s for s in anon.get("/api/sources").json()}
    assert names["imd_feed"]["configured"] is False and names["demo"]["data_class"] == "synthetic_demo"
    assert admin.get("/api/admin/system").json()["counts"]["observations"] > 0
    assert any(e["action"] == "dataset_upload" for e in admin.get("/api/admin/audit").json())


def test_security_headers(anon):
    r = requests.get(anon.base + "/api/health")
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["X-Frame-Options"] == "DENY"
