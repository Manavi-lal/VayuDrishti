"""Authentication (PBKDF2 passwords + HMAC-signed tokens, stdlib only) and role-based access."""
import base64
import hashlib
import hmac
import json
import re
import secrets
import time

from starlette.exceptions import HTTPException

from . import db
from .config import (ADMIN_EMAIL, ADMIN_PASSWORD, DEMO_PASSWORD, ROLES, SECRET_KEY,
                     SEED_DEMO_USERS, TOKEN_TTL_S, log)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_attempts: dict = {}


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000).hex()
    return f"pbkdf2${salt}${h}"


def verify_pw(pw, stored):
    try:
        _, salt, h = stored.split("$")
    except ValueError:
        return False
    return hmac.compare_digest(hash_pw(pw, salt).split("$")[2], h)


def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token(uid, role, ttl=TOKEN_TTL_S):
    body = _b64(json.dumps({"uid": uid, "role": role, "exp": int(time.time()) + ttl}).encode())
    sig = _b64(hmac.new(SECRET_KEY.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def parse_token(tok):
    try:
        body, sig = tok.split(".")
        good = _b64(hmac.new(SECRET_KEY.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        data = json.loads(_unb64(body))
        return data if data["exp"] > time.time() else None
    except Exception:
        return None


def current_user(request):
    h = request.headers.get("authorization", "")
    if not h.lower().startswith("bearer "):
        return None
    data = parse_token(h[7:])
    if not data:
        return None
    u = db.one("SELECT id,email,name,role FROM users WHERE id=?", (data["uid"],))
    return u


def require(request, *roles):
    """Admin always passes. Raises 401/403 otherwise."""
    u = current_user(request)
    if not u:
        raise HTTPException(401, "Authentication required")
    if roles and u["role"] != "admin" and u["role"] not in roles:
        raise HTTPException(403, "Insufficient role")
    return u


def create_user(email, password, name="", role="user"):
    email = email.strip().lower()
    if role not in ROLES:
        raise ValueError("invalid role")
    if not EMAIL_RE.match(email):
        raise ValueError("invalid email")
    if len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    if db.one("SELECT 1 FROM users WHERE email=?", (email,)):
        raise ValueError("email already registered")
    return db.x("INSERT INTO users(email,name,pw_hash,role,created_at) VALUES(?,?,?,?,?)",
                (email, name[:80], hash_pw(password), role, db.now_iso()))


def login(email, password):
    email = email.strip().lower()
    now = time.time()
    recent = [t for t in _attempts.get(email, []) if now - t < 300]
    if len(recent) >= 5:
        raise HTTPException(429, "Too many attempts; try again in a few minutes")
    u = db.one("SELECT * FROM users WHERE email=?", (email,))
    if not u or not verify_pw(password, u["pw_hash"]):
        _attempts[email] = recent + [now]
        raise HTTPException(401, "Invalid credentials")
    _attempts.pop(email, None)
    return {"token": make_token(u["id"], u["role"]),
            "user": {"id": u["id"], "email": u["email"], "name": u["name"], "role": u["role"]}}


def seed_users():
    if not db.one("SELECT 1 FROM users WHERE role='admin'"):
        create_user(ADMIN_EMAIL, ADMIN_PASSWORD, "Administrator", "admin")
        log.warning("Created admin %s - CHANGE THE PASSWORD via VD_ADMIN_PASSWORD before deploying", ADMIN_EMAIL)
    if SEED_DEMO_USERS:
        for email, name, role in (("meteorologist@demo.local", "Demo Meteorologist", "meteorologist"),
                                  ("manager@demo.local", "Demo Disaster Manager", "disaster_manager")):
            if not db.one("SELECT 1 FROM users WHERE email=?", (email,)):
                create_user(email, DEMO_PASSWORD, name, role)
        log.warning("Demo users seeded (password from VD_DEMO_PASSWORD). Set VD_SEED_DEMO_USERS=0 in production.")
