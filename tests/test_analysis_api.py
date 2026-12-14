"""Phase 3 background-analysis API tests (live server, SYNTHETIC images)."""
import io
import time

import requests

from backend import db, jobs
from tests.conftest import TMP
from tests.test_imaging_engine import BOUNDS, seq
from tests import synth_sat as S


def new_session(met):
    return met.post("/api/sessions", json={"title": "analysis api"}).json()["id"]


def upload(met, sid, frames, hours=(8, 9, 10, 11), meta=True):
    fs = [("files", (f"ir_202611{20:02d}_{h:02d}00.png", io.BytesIO(S.to_png_bytes(c)), "image/png")) for h, c in zip(hours, frames)]
    r = requests.post(met.base + f"/api/sessions/{sid}/images", headers=met.h, files=fs)
    assert r.status_code == 201, r.text
    if meta:
        for iid in r.json()["accepted"]:
            p = requests.patch(met.base + f"/api/sessions/{sid}/images/{iid}", headers=met.h, json={"channel": "IR1", **BOUNDS})
            assert p.status_code == 200, p.text
    return r.json()["accepted"]


def wait(met, sid, rid, timeout=60):
    seen = []
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = met.get(f"/api/sessions/{sid}/analyses/{rid}").json()
        seen.append(d["progress"])
        if d["status"] in ("DONE", "FAILED"):
            return d, seen
        time.sleep(0.15)
    raise AssertionError("analysis did not finish")


def test_full_background_analysis_flow(anon, met, mgr):
    sid = new_session(met)
    upload(met, sid, seq())
    assert anon.post(f"/api/sessions/{sid}/analyze").status_code == 401
    assert mgr.post(f"/api/sessions/{sid}/analyze").status_code == 403           # managers read, not run
    r = met.post(f"/api/sessions/{sid}/analyze")
    assert r.status_code == 202 and r.json()["status"] in ("QUEUED", "RUNNING")  # returns immediately
    rid = r.json()["id"]
    d, progress = wait(met, sid, rid)
    assert d["status"] == "DONE" and d["processing_s"] > 0 and progress == sorted(progress)
    res = d["result"]
    assert res["n_images"] == 4 and res["mode"] == "advanced" and res["grid"]["georeferenced"] is True
    assert "NOT confirmation" in res["statement"] and res["session_validation"]["mode"] == "advanced"
    assert [p["time_utc"] for p in res["per_image"]] == sorted(p["time_utc"] for p in res["per_image"])
    assert res["timings"]["total_s"] < 20 and res["movement"]["unit"] == "km/h"
    a = mgr.get(f"/api/sessions/{sid}/analyses/{rid}")                            # read-only role can read
    assert a.status_code == 200 and mgr.get(f"/api/sessions/{sid}/analyses").json()[0]["id"] == rid
    for name in ("base_0.png", "mask_2.png", "marks_3.png", "change_1.png"):
        art = mgr.get(f"/api/sessions/{sid}/analyses/{rid}/artifact/{name}")
        assert art.status_code == 200 and art.content[:4] == b"\x89PNG"
    assert mgr.get(f"/api/sessions/{sid}/analyses/{rid}/artifact/change_0.png").status_code == 404


def test_not_ready_images_are_refused_with_report(met):
    sid = new_session(met)
    upload(met, sid, seq(n=2), hours=(8, 9), meta=False)                          # no channel/bounds -> NEEDS_INPUT
    r = met.post(f"/api/sessions/{sid}/analyze")
    assert r.status_code == 409 and r.json()["validation"]["verdict"] == "NEEDS_INPUT"
    assert met.get(f"/api/sessions/{sid}/analyses").json() == []


def test_single_image_analysis(met):
    sid = new_session(met)
    upload(met, sid, seq(n=1), hours=(8,))
    rid = met.post(f"/api/sessions/{sid}/analyze").json()["id"]
    d, _ = wait(met, sid, rid)
    assert d["status"] == "DONE" and d["result"]["mode"] == "single" and d["result"]["pairs"] == []


def test_ids_and_artifact_names_are_validated(met):
    sid = new_session(met)
    upload(met, sid, seq(n=1), hours=(8,))
    rid = met.post(f"/api/sessions/{sid}/analyze").json()["id"]
    wait(met, sid, rid)
    assert met.get(f"/api/sessions/{sid}/analyses/{'0' * 32}").status_code == 404
    assert met.get(f"/api/sessions/{sid}/analyses/not-an-id").status_code == 404
    for bad in ("..%2f..%2fsession.db", "base_0.png.exe", "result.json", "base_999.png", "base_.png"):
        assert met.get(f"/api/sessions/{sid}/analyses/{rid}/artifact/{bad}").status_code == 404
    other = new_session(met)
    assert met.get(f"/api/sessions/{other}/analyses/{rid}").status_code == 404     # not readable via another session


def test_failure_is_reported_safely_not_leaked(met):
    sid = new_session(met)
    upload(met, sid, seq(n=2), hours=(8, 9))
    for p in (TMP / "uploads_srv" / "sessions" / sid).glob("*.png"):
        if ".thumb" not in p.name:
            p.unlink()                                                              # simulate lost/corrupt storage
    rid = met.post(f"/api/sessions/{sid}/analyze").json()["id"]
    d, _ = wait(met, sid, rid)
    assert d["status"] == "FAILED" and d["error"] and "result" not in d
    assert "/" not in d["error"] and "Traceback" not in d["error"] and str(TMP) not in d["error"]


def test_restart_recovery_marks_unfinished_jobs_failed():
    db.init_db()
    for rid, st in (("a" * 32, "RUNNING"), ("b" * 32, "QUEUED"), ("c" * 32, "DONE")):
        db.x("INSERT OR REPLACE INTO analysis_results(id,session_id,created_by,created_at,status,stage,progress) VALUES(?,?,?,?,?,?,?)",
             (rid, "d" * 32, "t", db.now_iso(), st, "x", 0.5))
    jobs.recover()
    st = {r["id"]: (r["status"], r["error"]) for r in db.q("SELECT id,status,error FROM analysis_results WHERE session_id=?", ("d" * 32,))}
    assert st["a" * 32][0] == "FAILED" and "restarted" in st["a" * 32][1]
    assert st["b" * 32][0] == "FAILED" and st["c" * 32][0] == "DONE"
    db.x("DELETE FROM analysis_results WHERE session_id=?", ("d" * 32,))


def test_deleting_session_removes_analyses_and_files(met):
    sid = new_session(met)
    upload(met, sid, seq(n=1), hours=(8,))
    rid = met.post(f"/api/sessions/{sid}/analyze").json()["id"]
    wait(met, sid, rid)
    folder = TMP / "uploads_srv" / "sessions" / sid
    assert (folder / "results" / rid / "base_0.png").exists()
    assert requests.delete(met.base + f"/api/sessions/{sid}", headers=met.h).status_code == 200
    assert not folder.exists() and met.get(f"/api/sessions/{sid}/analyses").status_code == 404
