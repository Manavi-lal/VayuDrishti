"""Background execution of image analyses (Phase 3). The web request returns immediately with a job id; the page
polls progress. Two workers max. A server restart marks unfinished jobs FAILED (error recovery) instead of leaving
them 'running' forever."""
import json
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import db
from .config import UPLOAD_DIR, log
from .imaging import analysis
from .imaging import session as imsession

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="vd-analysis")
ART_RE = re.compile(r"^(base|mask|marks|change)_\d{1,2}\.png$")


class NotAllowed(Exception):
    def __init__(self, report):
        super().__init__("images are not ready for analysis")
        self.report = report


def recover():
    n = db.x("UPDATE analysis_results SET status='FAILED', error='server restarted before the analysis finished', "
             "finished_at=? WHERE status IN ('QUEUED','RUNNING')", (db.now_iso(),))
    return n


def _row(sid, rid):
    imsession._sid_ok(sid)
    if not re.fullmatch(r"[0-9a-f]{32}", str(rid)):
        raise KeyError("analysis not found")
    r = db.one("SELECT * FROM analysis_results WHERE id=? AND session_id=?", (rid, sid))
    if not r:
        raise KeyError("analysis not found")
    return r


def _view(r, with_result=True):
    d = {"id": r["id"], "session_id": r["session_id"], "status": r["status"], "stage": r["stage"],
         "progress": r["progress"], "created_at": r["created_at"], "finished_at": r["finished_at"],
         "processing_s": r["processing_s"], "error": r["error"], "data_class": "uploaded_user_data"}
    if with_result and r["result"]:
        d["result"] = json.loads(r["result"])
    return d


def out_dir(sid, rid):
    return imsession._dir(sid) / "results" / rid


def submit(sid, user_email):
    s = imsession.get(sid)
    v = s["validation"]
    if not v.get("analysis_allowed"):
        raise NotAllowed(v)
    active = db.one("SELECT id FROM analysis_results WHERE session_id=? AND status IN ('QUEUED','RUNNING')", (sid,))
    if active:
        return _view(_row(sid, active["id"]), False)
    rid = uuid.uuid4().hex
    db.x("INSERT INTO analysis_results(id,session_id,created_by,created_at,status,stage,progress) VALUES(?,?,?,?,?,?,?)",
         (rid, sid, user_email, db.now_iso(), "QUEUED", "queued", 0.0))
    _pool.submit(_run, rid, sid)
    return _view(_row(sid, rid), False)


def _run(rid, sid):
    t0 = time.time()
    try:
        db.x("UPDATE analysis_results SET status='RUNNING', stage='starting' WHERE id=?", (rid,))
        s = imsession.get(sid)
        by_id = {i["id"]: i for i in s["images"]}
        order = s["validation"].get("chronological_order") or [i["id"] for i in s["images"]]
        items = [{"id": iid, "name": by_id[iid]["original_name"], "meta": by_id[iid]["metadata"],
                  "path": imsession._dir(sid) / next(r["stored_name"] for r in db.q(
                      "SELECT stored_name FROM session_images WHERE id=?", (iid,)))} for iid in order if iid in by_id]
        if len(s["images"]) == 1:
            items = items[:1] or [{"id": s["images"][0]["id"], "name": s["images"][0]["original_name"],
                                   "meta": s["images"][0]["metadata"],
                                   "path": imsession._dir(sid) / db.one("SELECT stored_name FROM session_images WHERE id=?",
                                                                       (s["images"][0]["id"],))["stored_name"]}]

        def prog(stage, frac):
            db.x("UPDATE analysis_results SET stage=?, progress=? WHERE id=?", (stage, round(frac, 2), rid))
        result = analysis.run(items, progress=prog, out_dir=out_dir(sid, rid))
        result["session_validation"] = {"verdict": s["validation"]["verdict"], "mode": s["validation"]["mode"]}
        db.x("UPDATE analysis_results SET status='DONE', stage='done', progress=1, result=?, finished_at=?, processing_s=? "
             "WHERE id=?", (json.dumps(result), db.now_iso(), round(time.time() - t0, 2), rid))
    except ValueError as e:                                   # expected, user-explainable problems
        db.x("UPDATE analysis_results SET status='FAILED', error=?, finished_at=?, processing_s=? WHERE id=?",
             (str(e)[:300], db.now_iso(), round(time.time() - t0, 2), rid))
    except Exception:
        log.exception("analysis %s failed", rid)
        db.x("UPDATE analysis_results SET status='FAILED', error=?, finished_at=?, processing_s=? WHERE id=?",
             ("internal error while analysing the images (details are in the server log)", db.now_iso(),
              round(time.time() - t0, 2), rid))


def get(sid, rid):
    return _view(_row(sid, rid))


def listing(sid):
    imsession._sid_ok(sid)
    return [_view(r, False) for r in db.q("SELECT * FROM analysis_results WHERE session_id=? ORDER BY created_at DESC", (sid,))]


def artifact_path(sid, rid, name):
    _row(sid, rid)
    if not ART_RE.match(name):
        raise KeyError("artifact not found")
    p = out_dir(sid, rid) / name
    if not p.exists():
        raise KeyError("artifact not found")
    return p
