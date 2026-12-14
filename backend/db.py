"""SQLite persistence (stdlib only). One short-lived connection per call."""
import copy
import csv
import datetime as dt
import json
import sqlite3

from .config import DB_PATH, DEFAULT_SETTINGS, ROOT, log

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT,
  pw_hash TEXT NOT NULL, role TEXT NOT NULL, created_at TEXT);
CREATE TABLE IF NOT EXISTS cyclones(id TEXT PRIMARY KEY, name TEXT, basin TEXT, data_class TEXT,
  status TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS observations(id INTEGER PRIMARY KEY, cyclone_id TEXT, source TEXT,
  data_class TEXT, obs_time TEXT, retrieved_at TEXT, lat REAL, lon REAL, wind_kt REAL,
  pressure_hpa REAL, gust_kt REAL, quality TEXT, variables TEXT,
  UNIQUE(cyclone_id, source, obs_time));
CREATE TABLE IF NOT EXISTS forecasts(id INTEGER PRIMARY KEY, cyclone_id TEXT, issued_at TEXT,
  basis_obs_time TEXT, model TEXT, data_class TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS risk_assessments(id INTEGER PRIMARY KEY, cyclone_id TEXT,
  computed_at TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS alerts(id TEXT PRIMARY KEY, cyclone_id TEXT, district TEXT, state TEXT,
  level TEXT, source TEXT, status TEXT, version INTEGER, issue_time TEXT, expiry_time TEXT,
  payload TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS alert_events(id INTEGER PRIMARY KEY, alert_id TEXT, ts TEXT, event TEXT,
  level TEXT, actor TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS registrations(id INTEGER PRIMARY KEY, name TEXT, email TEXT, phone TEXT,
  channels TEXT, language TEXT, district TEXT, state TEXT, consent_at TEXT, consent_text TEXT,
  active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS authorities(id INTEGER PRIMARY KEY, name TEXT, level TEXT, district TEXT,
  email TEXT, phone TEXT, authorized INTEGER DEFAULT 0, verified_by TEXT, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY, alert_id TEXT, alert_version INTEGER,
  recipient_type TEXT, recipient_id INTEGER, channel TEXT, language TEXT, body TEXT, status TEXT,
  attempts INTEGER DEFAULT 0, provider TEXT, detail TEXT, created_at TEXT, updated_at TEXT,
  UNIQUE(alert_id, alert_version, recipient_type, recipient_id, channel));
CREATE TABLE IF NOT EXISTS shelters(id INTEGER PRIMARY KEY, district TEXT, name TEXT, capacity INTEGER,
  lat REAL, lon REAL, data_class TEXT);
CREATE TABLE IF NOT EXISTS resources(id INTEGER PRIMARY KEY, name TEXT UNIQUE, unit TEXT, available REAL);
CREATE TABLE IF NOT EXISTS datasets(id INTEGER PRIMARY KEY, filename TEXT, sha256 TEXT, uploaded_by TEXT,
  uploaded_at TEXT, kind TEXT, status TEXT, report TEXT, path TEXT);
CREATE TABLE IF NOT EXISTS audit_log(id INTEGER PRIMARY KEY, ts TEXT, actor TEXT, action TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS analysis_sessions(id TEXT PRIMARY KEY, title TEXT, created_by TEXT,
  created_at TEXT, updated_at TEXT, status TEXT, validation TEXT);
CREATE TABLE IF NOT EXISTS session_images(id TEXT PRIMARY KEY, session_id TEXT, original_name TEXT,
  stored_name TEXT, thumb_name TEXT, sha256 TEXT, size_bytes INTEGER, fmt TEXT, width INTEGER,
  height INTEGER, bands INTEGER, dtype TEXT, status TEXT, metadata TEXT, meta_sources TEXT,
  user_overrides TEXT, issues TEXT, uploaded_at TEXT);
CREATE TABLE IF NOT EXISTS model_versions(id INTEGER PRIMARY KEY, name TEXT, version TEXT UNIQUE, created_at TEXT,
  artifact_sha256 TEXT, training_data TEXT, metrics TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS analysis_results(id TEXT PRIMARY KEY, session_id TEXT, created_by TEXT, created_at TEXT,
  finished_at TEXT, status TEXT, stage TEXT, progress REAL, result TEXT, error TEXT, processing_s REAL);
CREATE INDEX IF NOT EXISTS idx_analysis_sid ON analysis_results(session_id);
CREATE INDEX IF NOT EXISTS idx_session_images_sid ON session_images(session_id);
"""


def now_iso():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def q(sql, args=()):
    c = conn()
    try:
        return [dict(r) for r in c.execute(sql, args).fetchall()]
    finally:
        c.close()


def one(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def x(sql, args=()):
    """Execute a write; returns lastrowid. INSERT OR IGNORE returns 0 when ignored."""
    c = conn()
    try:
        cur = c.execute(sql, args)
        c.commit()
        return cur.lastrowid if cur.rowcount else 0
    finally:
        c.close()


def xmany(sql, rows):
    c = conn()
    try:
        c.executemany(sql, rows)
        c.commit()
    finally:
        c.close()


def init_db():
    c = conn()
    try:
        c.executescript(SCHEMA)
        c.commit()
    finally:
        c.close()
    seed_demo_shelters()


def audit(actor, action, detail=""):
    x("INSERT INTO audit_log(ts,actor,action,detail) VALUES(?,?,?,?)",
      (now_iso(), actor or "system", action, str(detail)[:2000]))


# ---- settings -----------------------------------------------------------
def get_settings():
    s = copy.deepcopy(DEFAULT_SETTINGS)
    for r in q("SELECT key,value FROM settings"):
        if r["key"] in s:
            v = json.loads(r["value"])
            s[r["key"]] = {**s[r["key"]], **v} if isinstance(s[r["key"]], dict) and isinstance(v, dict) else v
    return s


def set_settings(patch):
    bad = [k for k in patch if k not in DEFAULT_SETTINGS]
    if bad:
        raise ValueError(f"unknown settings: {bad}")
    if "risk_weights" in patch:
        merged_w = {**get_settings()["risk_weights"], **patch["risk_weights"]}
        if abs(sum(merged_w.values()) - 1.0) > 1e-6 or any(v < 0 for v in merged_w.values()):
            raise ValueError("risk_weights must be non-negative and sum to 1.0")
    for k, v in patch.items():
        cur = get_settings()[k]
        merged = {**cur, **v} if isinstance(cur, dict) and isinstance(v, dict) else v
        x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
          (k, json.dumps(merged)))
    return get_settings()


# ---- demo shelters (clearly labelled DEMO - replace with the real shelter registry) ----------
def seed_demo_shelters():
    if q("SELECT 1 FROM shelters LIMIT 1"):
        return
    path = ROOT / "data" / "districts_sample.csv"
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            cap = int(float(r["population"]) * 0.004)
            for i, name in enumerate(("DEMO Cyclone Shelter A", "DEMO Cyclone Shelter B")):
                rows.append((r["district"], name, cap // 2, float(r["lat"]) + 0.03 * (i + 1),
                             float(r["lon"]) - 0.03 * (i + 1), "demo"))
    xmany("INSERT INTO shelters(district,name,capacity,lat,lon,data_class) VALUES(?,?,?,?,?,?)", rows)
    xmany("INSERT OR IGNORE INTO resources(name,unit,available) VALUES(?,?,?)",
          [("drinking_water", "litres", 0), ("food", "kg", 0), ("rescue_teams", "teams", 0)])
    log.info("seeded %d DEMO shelters", len(rows))
