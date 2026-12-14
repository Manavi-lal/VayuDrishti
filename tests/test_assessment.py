"""Image analysis -> official record match -> as-of forecast, district risk, alert DRAFTS, PDF (uses the real IBTrACS file)."""
import io

import pytest
import requests

from tests import synth_sat as S
from tests.test_analysis_api import new_session, wait
from tests.test_imaging_engine import BOUNDS, seq

pytestmark = pytest.mark.skipif(not __import__("pathlib").Path("data/raw/ibtracs.NI.list.v04r01.csv").exists(),
                                reason="IBTrACS NI csv not present")


def analysed(met, stamp="20240526_0744"):
    sid = new_session(met)
    c = seq(n=1)[0]
    r = requests.post(met.base + f"/api/sessions/{sid}/images", headers=met.h,
                      files=[("files", (f"ir_{stamp}.png", io.BytesIO(S.to_png_bytes(c)), "image/png"))])
    iid = r.json()["accepted"][0]
    requests.patch(met.base + f"/api/sessions/{sid}/images/{iid}", headers=met.h, json={"channel": "IR1", **BOUNDS})
    rid = met.post(f"/api/sessions/{sid}/analyze").json()["id"]
    d, _ = wait(met, sid, rid)
    assert d["status"] == "DONE"
    return sid, rid


def test_match_by_typed_centre_finds_remal_and_rejects_far_positions(met):
    sid, rid = analysed(met)
    m = met.get(f"/api/sessions/{sid}/analyses/{rid}/matches", params={"lat": 20.3, "lon": 88.8}).json()
    assert m["candidates"] and m["candidates"][0]["name"] == "REMAL" and m["centre_source"] == "typed by user"
    far = met.get(f"/api/sessions/{sid}/analyses/{rid}/matches", params={"lat": 5, "lon": 60}).json()
    assert far["candidates"] == []                                         # no match is a valid answer, not an error


def test_assessment_uses_only_data_up_to_the_image_time(met):
    sid, rid = analysed(met)
    sid_storm = met.get(f"/api/sessions/{sid}/analyses/{rid}/matches", params={"lat": 20.3, "lon": 88.8}).json()["candidates"][0]["sid"]
    a = met.post("/api/assessments", json={"storm_id": sid_storm, "session_id": sid, "analysis_id": rid,
                                           "source_reference": {"wind_kt": 52, "lat": 20.3, "lon": 88.8}})
    assert a.status_code == 200, a.text
    a = a.json()
    assert a["as_of"] <= "2024-05-26T07:44:59Z" and a["forecast"]["basis_obs_time"] <= "2024-05-26T07:44:00Z"
    assert [s["lead_h"] for s in a["forecast"]["steps"]] == [6, 12, 24, 48, 72]
    assert a["forecast"]["forecast_class"].startswith("EXPERIMENTAL")
    assert a["official_record"]["wind_kt"] == 50 and a["official_record"]["category_by_wind"].startswith("Severe")
    assert "NOT live" in a["data_class"] and a["image"]["source_reference"]["wind_kt"] == 52
    assert all(t["time"] > a["official_record"]["time"] for t in a["later_best_track"])    # shown for evaluation only
    assert "DRAFTS ONLY" in a["alert_policy"] and a["alert_drafts"]
    assert all(d["level"] in ("INFORMATION", "WATCH", "WARNING", "SEVERE WARNING", "EMERGENCY") for d in a["alert_drafts"])
    assert any(d["actions"] for d in a["alert_drafts"])
    stored = met.get("/api/alerts", params={"cyclone_id": sid_storm}).json()
    assert (stored if isinstance(stored, list) else stored.get("alerts", [])) == []        # drafts are never stored or sent


def test_assessment_pdf_and_errors(met, anon, mgr):
    sid, rid = analysed(met)
    storm = met.get(f"/api/sessions/{sid}/analyses/{rid}/matches", params={"lat": 20.3, "lon": 88.8}).json()["candidates"][0]["sid"]
    pdf = mgr.post("/api/assessments/pdf", json={"storm_id": storm, "session_id": sid, "analysis_id": rid})
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF" and len(pdf.content) > 3000
    assert anon.post("/api/assessments", json={"storm_id": storm, "as_of": "2024-05-26T07:44:00Z"}).status_code == 401
    assert met.post("/api/assessments", json={"storm_id": "nope", "as_of": "2024-05-26T07:44:00Z"}).status_code == 400
    assert met.post("/api/assessments", json={"storm_id": storm}).status_code == 400               # as_of required
    early = met.post("/api/assessments", json={"storm_id": storm, "as_of": "2024-05-23T00:00:00Z"}).json()
    assert "error" in early                                                                      # too little history is stated, not faked
