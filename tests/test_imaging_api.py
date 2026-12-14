"""Phase 2 API tests against the live server (synthetic fixture images only)."""
import io

import requests

from tests.test_imaging import geotiff, png


def files(*items):
    return [("files", (n, io.BytesIO(b), "application/octet-stream")) for n, b in items]


def mk(met):
    r = met.post("/api/sessions", json={"title": "api test"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_requires_login_and_role(anon, mgr, met):
    assert anon.get("/api/sessions").status_code == 401
    assert anon.post("/api/sessions", json={}).status_code == 401
    assert mgr.post("/api/sessions", json={}).status_code == 403       # managers may read, not upload
    assert mgr.get("/api/sessions").status_code == 200
    sid = mk(met)
    assert requests.post(met.base + f"/api/sessions/{sid}/images", files=files(("a.png", png()))).status_code == 401


def test_upload_four_geotiffs_end_to_end(met, mgr):
    sid = mk(met)
    fs = files(*[(f"3DIMG_20NOV2026_{h:02d}00_L1C_IR1.tif", geotiff(seed=h)) for h in (8, 9, 10, 11)])
    r = requests.post(met.base + f"/api/sessions/{sid}/images", headers=met.h, files=fs)
    assert r.status_code == 201, r.text
    d = r.json()
    assert len(d["accepted"]) == 4 and not d["rejected"]
    v = d["session"]["validation"]
    assert v["analysis_allowed"] and v["mode"] == "advanced" and v["data_class"] == "uploaded_user_data"
    iid = d["accepted"][0]
    t = mgr.get(f"/api/sessions/{sid}/images/{iid}/thumbnail")
    assert t.status_code == 200 and t.headers["content-type"] == "image/png" and t.content[:4] == b"\x89PNG"
    assert mgr.get(f"/api/sessions/{sid}/validation").json()["verdict"] == v["verdict"]


def test_mixed_batch_reports_rejections(met):
    sid = mk(met)
    a = png(seed=1)
    r = requests.post(met.base + f"/api/sessions/{sid}/images", headers=met.h,
                      files=files(("a.png", a), ("dup.png", a), ("evil.png", b"<script>alert(1)</script>")))
    d = r.json()
    assert r.status_code == 201 and len(d["accepted"]) == 1 and len(d["rejected"]) == 2


def test_all_rejected_returns_422(met):
    sid = mk(met)
    r = requests.post(met.base + f"/api/sessions/{sid}/images", headers=met.h, files=files(("x.png", b"junk")))
    assert r.status_code == 422 and r.json()["rejected"]


def test_metadata_patch_and_validation_errors(met):
    sid = mk(met)
    r = requests.post(met.base + f"/api/sessions/{sid}/images", headers=met.h,
                      files=files(("a.png", png(seed=1)), ("b.png", png(seed=2)))).json()
    iid = r["accepted"][0]
    assert r["session"]["validation"]["verdict"] == "NEEDS_INPUT"
    p = requests.patch(met.base + f"/api/sessions/{sid}/images/{iid}", headers=met.h, json={"timestamp_utc": "2026-11-20 08:00"})
    assert p.status_code == 400 and "timezone" in p.json()["error"]
    p = requests.patch(met.base + f"/api/sessions/{sid}/images/{iid}", headers=met.h,
                       json={"timestamp_utc": "2026-11-20T08:00:00Z", "channel": "IR1"})
    assert p.status_code == 200 and p.json()["image"]["metadata_sources"]["timestamp_utc"] == "user"


def test_flag_and_delete_flow(met):
    sid = mk(met)
    r = requests.post(met.base + f"/api/sessions/{sid}/images", headers=met.h,
                      files=files(("a.png", png(seed=1)), ("b.png", png(seed=2)))).json()
    p = requests.patch(met.base + f"/api/sessions/{sid}", headers=met.h, json={"assume_same_area": True})
    assert p.status_code == 200 and p.json()["validation"]["flags"]["assume_same_area"] is True
    d = requests.delete(met.base + f"/api/sessions/{sid}/images/{r['accepted'][0]}", headers=met.h)
    assert d.status_code == 200 and met.get(f"/api/sessions/{sid}").json()["images"].__len__() == 1
    assert requests.delete(met.base + f"/api/sessions/{sid}", headers=met.h).status_code == 200
    assert met.get(f"/api/sessions/{sid}").status_code == 404


def test_bad_ids_404_not_500(met):
    assert met.get("/api/sessions/not-a-session").status_code == 404
    assert met.get("/api/sessions/" + "0" * 32).status_code == 404
    sid = mk(met)
    assert met.get(f"/api/sessions/{sid}/images/..%2f..%2fetc/thumbnail").status_code == 404


def test_upload_audited(admin, met):
    sid = mk(met)
    requests.post(met.base + f"/api/sessions/{sid}/images", headers=met.h, files=files(("a.png", png())))
    log = admin.get("/api/admin/audit").json()
    rows = log if isinstance(log, list) else log.get("rows", log)
    assert any("session_upload" in str(r) and sid in str(r) for r in rows)


def test_no_files_field_is_400(met):
    sid = mk(met)
    r = requests.post(met.base + f"/api/sessions/{sid}/images", headers=met.h, data={"x": "1"},
                      files=[("other", ("a.png", io.BytesIO(png()), "image/png"))])
    assert r.status_code == 400
