"""Central configuration. Secrets come from environment variables / .env (never commit .env)."""
import logging
import os
import re
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
logging.basicConfig(level=os.environ.get("VD_LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("vayudrishti")


def parse_env_value(v):
    """'value   # comment' -> 'value';  '"quoted # kept"' -> 'quoted # kept'."""
    v = v.strip()
    if v[:1] in ("'", '"') and v.count(v[0]) >= 2:
        return v[1:v.index(v[0], 1)]
    return re.split(r"\s+#", v, maxsplit=1)[0].strip()


def _load_env():
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), parse_env_value(v))


_load_env()


def env(key, default=None):
    return os.environ.get(key, default)


DB_PATH = Path(env("VD_DB_PATH") or ROOT / "data" / "vayudrishti.db")
UPLOAD_DIR = Path(env("VD_UPLOAD_DIR") or ROOT / "data" / "uploads")
def _persisted_secret():
    """No VD_SECRET_KEY set: generate once and keep it next to the database, so sign-ins survive a server restart
    (a new random key on every restart silently invalidated everyone's session). Set VD_SECRET_KEY in production."""
    f = DB_PATH.parent / ".secret_key"
    try:
        if f.exists() and len(f.read_text().strip()) >= 32:
            return f.read_text().strip()
        k = secrets.token_hex(32)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(k)
        try:
            os.chmod(f, 0o600)
        except OSError:
            pass
        return k
    except OSError:
        return secrets.token_hex(32)


SECRET_KEY = env("VD_SECRET_KEY") or _persisted_secret()
SECRET_KEY_EPHEMERAL = not env("VD_SECRET_KEY")
TOKEN_TTL_S = int(env("VD_TOKEN_TTL_S", "28800"))
DEMO_MODE = env("VD_DEMO_MODE", "1") == "1"
SEED_DEMO_USERS = env("VD_SEED_DEMO_USERS", "1") == "1"
ADMIN_EMAIL = env("VD_ADMIN_EMAIL", "admin@vayudrishti.local")
ADMIN_PASSWORD = env("VD_ADMIN_PASSWORD", "ChangeMe-Admin-123")
DEMO_PASSWORD = env("VD_DEMO_PASSWORD", "Demo@12345")
NOTIFY_MODE = env("VD_NOTIFY_MODE", "test")          # test | live
MAX_UPLOAD_MB = int(env("VD_MAX_UPLOAD_MB", "25"))
REFRESH_SECONDS = int(env("VD_REFRESH_SECONDS", "900"))
# ---- multi-satellite image sessions (India / North Indian Ocean scope)
MAX_SESSION_IMAGES = int(env("VD_MAX_SESSION_IMAGES", "8"))
MAX_IMAGE_MB = int(env("VD_MAX_IMAGE_MB", "60"))
MAX_IMAGE_PIXELS = int(env("VD_MAX_IMAGE_PIXELS", str(60_000_000)))   # decompression-bomb guard
# North Indian Ocean analysis window (Bay of Bengal + Arabian Sea + Indian land): lat_min, lat_max, lon_min, lon_max
INDIA_NIO_BOUNDS = (-5.0, 40.0, 40.0, 110.0)

ROLES = ("admin", "meteorologist", "disaster_manager", "user")
RISK_CLASSES = ("LOW", "MODERATE", "HIGH", "VERY HIGH", "CRITICAL")
ALERT_LEVELS = ("INFORMATION", "WATCH", "WARNING", "SEVERE WARNING", "EMERGENCY")

# Everything below is editable at runtime by an admin (Administration page).
DEFAULT_SETTINGS = {
    "risk_weights": {"wind": 0.40, "rain": 0.20, "surge": 0.20, "population": 0.20},
    "risk_class_thresholds": {"CRITICAL": 70, "VERY HIGH": 50, "HIGH": 35, "MODERATE": 15},
    "alert_rules": {"emergency_hours": 12, "severe_hours": 24, "warning_hours": 36,
                    "watch_hours": 48, "expiry_hours": 12},
    "notify_live_enabled": False,        # real public messaging stays OFF until an admin enables it
    "authority_send_enabled": False,     # sending to authorities stays OFF until enabled
    "retry_max_attempts": 3,
    "demo_step": 10,                     # replay position of the demo storm
    # PLANNING ASSUMPTIONS - placeholders to be replaced with SDMA/NDMA SOP values.
    "planning_assumptions": {
        "evac_fraction": {"CRITICAL": 0.30, "VERY HIGH": 0.20, "HIGH": 0.10, "MODERATE": 0.0, "LOW": 0.0},
        "water_l_per_person_day": 3.0, "food_kg_per_person_day": 0.5,
        "rescue_teams_per_100k_evacuees": 2.0, "days": 3,
    },
}
