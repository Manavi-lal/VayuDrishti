"""Alert engine: rule-based generation, escalation, de-duplication, expiry, history, approval,
official-alert precedence.

Model alerts are created as PENDING_APPROVAL: a human must approve before anything is sent.
OFFICIAL alerts (entered by an authorised user from IMD/SDMA bulletins) are APPROVED immediately and
always take precedence: a model alert at the same or a lower level for that district is SUPERSEDED.
"""
import datetime as dt
import json
import uuid

from .. import db
from ..config import ALERT_LEVELS

RANK = {l: i + 1 for i, l in enumerate(ALERT_LEVELS)}
SEV = {"LOW": 0, "MODERATE": 1, "HIGH": 2, "VERY HIGH": 3, "CRITICAL": 4}
ACTIVE = ("PENDING_APPROVAL", "APPROVED")


def decide_level(row, rules):
    eta, prob, sev = row["eta_hours"], row["probability"], SEV[row["risk_class"]]
    if prob <= 0 or eta is None:
        return None
    if sev >= 4 and eta <= rules["emergency_hours"]:
        return "EMERGENCY"
    if sev >= 3 and eta <= rules["severe_hours"]:
        return "SEVERE WARNING"
    if sev >= 3 or (sev == 2 and eta <= rules["warning_hours"]):
        return "WARNING"
    if sev >= 1 and eta <= rules["watch_hours"]:
        return "WATCH"
    return "INFORMATION" if prob >= 0.2 else None


def _iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _event(alert_id, ts, event, level, actor, detail=""):
    db.x("INSERT INTO alert_events(alert_id,ts,event,level,actor,detail) VALUES(?,?,?,?,?,?)",
         (alert_id, ts, event, level, actor, detail))


def build_payload(row, level, cyc, ctx, exceeds_official=False):
    hazards = []
    if row["wind_exposure_kt"]:
        hazards.append(f"Damaging winds (forecast ~{row['wind_exposure_kt']} kt near the track)")
    if row["rainfall_index"] >= 0.3:
        hazards.append("Heavy rainfall possible (modelled proxy)")
    if row["surge_index"] >= 0.2:
        hazards.append("Coastal inundation / storm surge potential (modelled proxy)")
    return {
        "region": {"district": row["district"], "state": row["state"]},
        "cyclone": {"id": cyc["id"], "name": cyc["name"], "current": ctx["current"],
                    "movement": ctx["movement"]},
        "expected_hazards": hazards, "risk_level": row["risk_class"], "risk_score": row["score"],
        "impact_window_h": row["impact_window_h"], "eta_hours": row["eta_hours"],
        "recommended_actions": row["actions"], "source": "MODEL (unofficial) - " + ctx["data_label"],
        "confidence": {"footprint_probability": row["probability"], "detection_confidence": ctx["detection_confidence"]},
        "limitations": ["Model-based and not an official warning.", "Track/intensity uncertainty applies.",
                        "Official IMD / SDMA instructions take precedence."],
        "exceeds_official": exceeds_official,
    }


def evaluate(cyc, rows, now, ctx, settings, actor="system"):
    """Create / update / escalate / cancel MODEL alerts for the current risk rows."""
    rules = settings["alert_rules"]
    ts = _iso(now)
    expiry = _iso(now + dt.timedelta(hours=rules["expiry_hours"]))
    ex = {a["district"]: a for a in db.q(
        "SELECT * FROM alerts WHERE cyclone_id=? AND source='MODEL' AND status IN ('PENDING_APPROVAL','APPROVED')",
        (cyc["id"],))}
    off = {a["district"]: a for a in db.q(
        "SELECT * FROM alerts WHERE cyclone_id=? AND source='OFFICIAL' AND status='APPROVED'", (cyc["id"],))}
    changes = []
    for row in rows:
        d = row["district"]
        level, e, o = decide_level(row, rules), ex.get(d), off.get(d)
        locked = e and json.loads(e["payload"]).get("locked")
        if o and (level is None or RANK[o["level"]] >= RANK[level]):
            if e and not locked:
                db.x("UPDATE alerts SET status='SUPERSEDED',updated_at=? WHERE id=?", (ts, e["id"]))
                _event(e["id"], ts, "SUPERSEDED", e["level"], actor, f"official {o['level']} alert {o['id']}")
                changes.append((e["id"], "SUPERSEDED"))
            continue
        if locked:
            continue
        if level is None:
            if e:
                db.x("UPDATE alerts SET status='EXPIRED',updated_at=? WHERE id=?", (ts, e["id"]))
                _event(e["id"], ts, "EXPIRED", e["level"], actor, "risk cleared")
                changes.append((e["id"], "EXPIRED"))
            continue
        payload = json.dumps(build_payload(row, level, cyc, ctx, bool(o) and RANK[level] > RANK[o["level"]]))
        if e is None:
            aid = "AL-" + uuid.uuid4().hex[:8].upper()
            db.x("INSERT INTO alerts(id,cyclone_id,district,state,level,source,status,version,issue_time,"
                 "expiry_time,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (aid, cyc["id"], d, row["state"], level, "MODEL", "PENDING_APPROVAL", 1, ts, expiry, payload, ts, ts))
            _event(aid, ts, "CREATED", level, actor, f"score {row['score']}")
            changes.append((aid, "CREATED"))
        elif e["level"] != level:
            kind = "ESCALATED" if RANK[level] > RANK[e["level"]] else "DE-ESCALATED"
            db.x("UPDATE alerts SET level=?,version=version+1,status='PENDING_APPROVAL',expiry_time=?,payload=?,"
                 "updated_at=? WHERE id=?", (level, expiry, payload, ts, e["id"]))
            _event(e["id"], ts, kind, level, actor, f"{e['level']} -> {level}")
            changes.append((e["id"], kind))
        else:   # same level: refresh content only; no new version, so no duplicate notifications
            db.x("UPDATE alerts SET expiry_time=?,payload=?,updated_at=? WHERE id=?", (expiry, payload, ts, e["id"]))
    expire_outdated(ts)
    return changes


def expire_outdated(ts):
    for a in db.q("SELECT id,level FROM alerts WHERE status IN ('PENDING_APPROVAL','APPROVED') AND expiry_time<?", (ts,)):
        db.x("UPDATE alerts SET status='EXPIRED',updated_at=? WHERE id=?", (ts, a["id"]))
        _event(a["id"], ts, "EXPIRED", a["level"], "system", "validity ended")


def _get(alert_id):
    a = db.one("SELECT * FROM alerts WHERE id=?", (alert_id,))
    if not a:
        raise KeyError("alert not found")
    return a


def approve(alert_id, actor):
    a = _get(alert_id)
    if a["status"] != "PENDING_APPROVAL":
        raise ValueError(f"cannot approve an alert in status {a['status']}")
    db.x("UPDATE alerts SET status='APPROVED',updated_at=? WHERE id=?", (db.now_iso(), alert_id))
    _event(alert_id, db.now_iso(), "APPROVED", a["level"], actor)


def cancel(alert_id, actor, reason=""):
    a = _get(alert_id)
    if a["status"] not in ACTIVE:
        raise ValueError(f"cannot cancel an alert in status {a['status']}")
    db.x("UPDATE alerts SET status='CANCELLED',updated_at=? WHERE id=?", (db.now_iso(), alert_id))
    _event(alert_id, db.now_iso(), "CANCELLED", a["level"], actor, reason)


def override(alert_id, actor, level, reason):
    if level not in RANK:
        raise ValueError("invalid level")
    a = _get(alert_id)
    if a["status"] not in ACTIVE:
        raise ValueError(f"cannot override an alert in status {a['status']}")
    p = json.loads(a["payload"])
    p["locked"], p["override_reason"] = True, reason
    db.x("UPDATE alerts SET level=?,version=version+1,status='APPROVED',payload=?,updated_at=? WHERE id=?",
         (level, json.dumps(p), db.now_iso(), alert_id))
    _event(alert_id, db.now_iso(), "OVERRIDDEN", level, actor, f"{a['level']} -> {level}: {reason}")


def create_official(cyclone_id, district, state, level, text, actor, hours=24):
    """Record an OFFICIAL bulletin entered by an authorised user (source must be cited in text)."""
    if level not in RANK:
        raise ValueError("invalid level")
    if not text or len(text) < 5:
        raise ValueError("cite the official source/bulletin in 'text'")
    now = dt.datetime.now(dt.timezone.utc)
    aid = "OF-" + uuid.uuid4().hex[:8].upper()
    ts = _iso(now)
    payload = {"region": {"district": district, "state": state}, "source": "OFFICIAL", "official_text": text,
               "recommended_actions": ["Follow official instructions"], "risk_level": level}
    db.x("INSERT INTO alerts(id,cyclone_id,district,state,level,source,status,version,issue_time,expiry_time,"
         "payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
         (aid, cyclone_id, district, state, level, "OFFICIAL", "APPROVED", 1, ts,
          _iso(now + dt.timedelta(hours=hours)), json.dumps(payload), ts, ts))
    _event(aid, ts, "CREATED", level, actor, "official bulletin recorded")
    return aid


def list_alerts(status=None, cyclone_id=None, limit=200):
    sql, args = "SELECT * FROM alerts WHERE 1=1", []
    if status == "active":
        sql += " AND status IN ('PENDING_APPROVAL','APPROVED')"
    elif status:
        sql += " AND status=?"
        args.append(status)
    if cyclone_id:
        sql += " AND cyclone_id=?"
        args.append(cyclone_id)
    rows = db.q(sql + " ORDER BY updated_at DESC LIMIT ?", (*args, limit))
    for r in rows:
        r["payload"] = json.loads(r["payload"])
    return rows


def events(alert_id):
    return db.q("SELECT * FROM alert_events WHERE alert_id=? ORDER BY id", (alert_id,))
