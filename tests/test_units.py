"""Unit tests for pure logic (no server)."""
import io
import json

import numpy as np
import pytest

from backend import auth, db
from backend.config import DEFAULT_SETTINGS
from backend.services import alerts, datasets, detect_track, geo_risk, notify


@pytest.fixture(scope="module", autouse=True)
def _db():
    db.init_db()


def test_imd_classification_bands():
    c = detect_track.classify
    assert c(10).startswith("Low") and c(17) == "Depression" and c(28) == "Deep Depression"
    assert c(34) == "Cyclonic Storm" and c(48) == "Severe Cyclonic Storm"
    assert c(64) == "Very Severe Cyclonic Storm" and c(90) == "Extremely Severe Cyclonic Storm"
    assert c(120) == "Super Cyclonic Storm" and c(None) is None


def test_bearing_and_compass():
    assert round(detect_track.bearing_deg(0, 0, 1, 0)) == 0
    assert round(detect_track.bearing_deg(0, 0, 0, 1)) == 90
    assert detect_track.compass(315) == "NW"


def test_track_metrics():
    obs = [{"lat": 10 + i * 0.5, "lon": 85, "obs_time": f"t{i}", "wind_kt": 30 + i * 5, "pressure_hpa": 1000 - i}
           for i in range(4)]
    m = detect_track.track_metrics(obs)
    assert m["direction"] == "N" and 8 < m["speed_kmh"] < 10 and m["wind_change_6h_kt"] == 5
    assert m["pressure_change_6h_hpa"] == -1 and m["distance_travelled_km"] > 150


def test_detection_flags_missing_vars_and_is_unofficial():
    d = detect_track.detect_from_observations([{"lat": 1, "lon": 1, "wind_kt": None, "pressure_hpa": None}])
    assert d["official_classification"] is False and "wind_kt" in d["missing_variables"]
    assert detect_track.detect_from_observations([])["detected"] is False


def test_cloud_mass_detection():
    bt = np.full((60, 60), 280.0)
    bt[20:40, 25:45] = 200.0
    out = detect_track.detect_cloud_mass(bt)
    assert out["detected"] and out["area_px"] == 400 and abs(out["centre_px"][0] - 34.5) < 1
    assert out["experimental"] is True
    assert detect_track.detect_cloud_mass(np.full((5, 5), 290.0))["detected"] is False
    with pytest.raises(ValueError):
        detect_track.detect_cloud_mass(np.zeros(5))


def test_risk_class_thresholds():
    th = DEFAULT_SETTINGS["risk_class_thresholds"]
    assert geo_risk.risk_class(80, th) == "CRITICAL" and geo_risk.risk_class(50, th) == "VERY HIGH"
    assert geo_risk.risk_class(36, th) == "HIGH" and geo_risk.risk_class(15, th) == "MODERATE"
    assert geo_risk.risk_class(1, th) == "LOW"


def test_locate_nearest_district_and_out_of_range():
    assert geo_risk.locate(19.8, 85.8)["district"] == "Puri"
    assert geo_risk.locate(0, 0)["district"] is None


def test_alert_level_rules():
    r = DEFAULT_SETTINGS["alert_rules"]
    row = lambda c, eta, p=1.0: {"risk_class": c, "eta_hours": eta, "probability": p}   # noqa: E731
    assert alerts.decide_level(row("CRITICAL", 6), r) == "EMERGENCY"
    assert alerts.decide_level(row("CRITICAL", 20), r) == "SEVERE WARNING"
    assert alerts.decide_level(row("VERY HIGH", 40), r) == "WARNING"
    assert alerts.decide_level(row("HIGH", 30), r) == "WARNING"
    assert alerts.decide_level(row("MODERATE", 40), r) == "WATCH"
    assert alerts.decide_level(row("LOW", 40, 0.5), r) == "INFORMATION"
    assert alerts.decide_level(row("LOW", 40, 0.0), r) is None
    assert alerts.decide_level(row("HIGH", None), r) is None


def test_templates_cover_all_languages():
    for lang in notify.LANGS:
        msg = notify.render(lang, "WARNING", "Cyclone X", "Puri", 24)
        assert "Puri" in msg and "Cyclone X" in msg and "{" not in msg


def test_registration_requires_consent_and_valid_contact():
    base = {"name": "A", "channels": ["sms"], "phone": "+919876543210", "language": "hi", "district": "Puri"}
    with pytest.raises(ValueError):
        notify.register({**base, "consent": False})
    with pytest.raises(ValueError):
        notify.register({**base, "consent": True, "phone": "123"})
    with pytest.raises(ValueError):
        notify.register({**base, "consent": True, "district": "Atlantis"})
    assert notify.register({**base, "consent": True}) > 0


def test_password_hashing_and_tokens():
    h = auth.hash_pw("s3cret-pass")
    assert auth.verify_pw("s3cret-pass", h) and not auth.verify_pw("wrong", h)
    t = auth.make_token(7, "admin")
    assert auth.parse_token(t)["uid"] == 7
    assert auth.parse_token(t[:-3] + "xxx") is None
    assert auth.parse_token(auth.make_token(7, "admin", ttl=-5)) is None


def test_dataset_inspection_flags_problems():
    csv = b"time,lat,lon,wind\n2024-01-01T00:00:00Z,10,85,40\n2024-01-01T00:00:00Z,10,85,40\nbad,95,85,300\n"
    rep = datasets.inspect("x.csv", csv)
    assert rep["status"] == "VALID_WITH_WARNINGS" and rep["invalid_coordinates"] == 1
    assert rep["invalid_timestamps"] == 1 and rep["duplicate_rows"] == 1
    assert datasets.inspect("x.csv", b"a,b\n1,2\n")["status"] == "INVALID"
    assert datasets.inspect("x.exe", b"MZ")["status"] == "INVALID"
    assert datasets.inspect("x.nc", b"CDF")["status"] == "STORED_UNPROCESSED"


def test_settings_validation():
    with pytest.raises(ValueError):
        db.set_settings({"risk_weights": {"wind": 0.9}})
    with pytest.raises(ValueError):
        db.set_settings({"nonsense": 1})


def test_env_parsing_strips_inline_comments():
    from backend.config import parse_env_value as p
    assert p("1                # seed demo") == "1"
    assert p("  abc  ") == "abc"
    assert p('"keep # this"') == "keep # this"
    assert p("pa#ss") == "pa#ss"            # '#' without leading whitespace is part of the value
    assert p("") == ""


def test_shipped_env_example_loads_cleanly():
    from pathlib import Path
    from backend.config import ROOT, parse_env_value
    vals = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            vals[k.strip()] = parse_env_value(v)
    assert vals["VD_DEMO_MODE"] == "1" and vals["VD_SEED_DEMO_USERS"] == "1"
    assert vals["VD_ADMIN_PASSWORD"] == "ChangeMe-Admin-123" and vals["VD_NOTIFY_MODE"] == "test"
    assert all("#" not in v for v in vals.values())
