"""Consent-based, multilingual, audited notifications.

SAFETY DEFAULTS
  * NOTIFY_MODE=test: nothing leaves the system; every message is logged as TEST_LOGGED.
  * Real sending needs ALL of: VD_NOTIFY_MODE=live, admin enables notify_live_enabled, provider
    credentials in the environment, an APPROVED alert, and a registration with recorded consent.
  * Duplicates are blocked by a UNIQUE(alert, version, recipient, channel) constraint.
  * Translations are machine-drafted starting points - have native speakers and your SDMA review
    them before any real use.
"""
import json
import re
import smtplib
from email.message import EmailMessage

import requests

from .. import db
from ..config import NOTIFY_MODE, env, log
from . import geo_risk

CHANNELS = ("sms", "whatsapp", "email", "in_app", "browser")
LANGS = ("en", "hi", "or", "bn", "te", "ta")
TEMPLATES = {
    "en": "CYCLONE {level}: {cyclone} may affect {district} in about {hours} hours. Expect dangerous winds and heavy rain. "
          "Follow official instructions and move to the designated cyclone shelter if told by local authorities. {source}",
    "hi": "चक्रवात {level}: {cyclone} के लगभग {hours} घंटे में {district} को प्रभावित करने की संभावना है। तेज़ हवाएँ और भारी बारिश संभव हैं। "
          "स्थानीय प्रशासन के निर्देशों का पालन करें और कहा जाए तो निकटतम चक्रवात आश्रय में जाएँ। {source}",
    "or": "ବାତ୍ୟା {level}: ପ୍ରାୟ {hours} ଘଣ୍ଟା ମଧ୍ୟରେ {cyclone} {district}କୁ ପ୍ରଭାବିତ କରିପାରେ। ପ୍ରବଳ ପବନ ଓ ଭାରି ବର୍ଷା ହୋଇପାରେ। "
          "ସ୍ଥାନୀୟ କର୍ତ୍ତୃପକ୍ଷଙ୍କ ନିର୍ଦ୍ଦେଶ ମାନନ୍ତୁ ଏବଂ କୁହାଗଲେ ନିକଟତମ ବାତ୍ୟା ଆଶ୍ରୟସ୍ଥଳକୁ ଯାଆନ୍ତୁ। {source}",
    "bn": "ঘূর্ণিঝড় {level}: প্রায় {hours} ঘণ্টার মধ্যে {cyclone} {district}-কে প্রভাবিত করতে পারে। প্রবল বাতাস ও ভারী বৃষ্টির আশঙ্কা। "
          "স্থানীয় প্রশাসনের নির্দেশ মেনে চলুন এবং বলা হলে নিকটতম ঘূর্ণিঝড় আশ্রয়কেন্দ্রে যান। {source}",
    "te": "తుఫాను {level}: సుమారు {hours} గంటల్లో {cyclone} వల్ల {district} ప్రభావితం కావచ్చు. ప్రమాదకర గాలులు, భారీ వర్షం ఉండవచ్చు. "
          "స్థానిక అధికారుల సూచనలు పాటించండి; చెప్పినప్పుడు సమీప తుఫాను ఆశ్రయానికి వెళ్లండి. {source}",
    "ta": "புயல் {level}: சுமார் {hours} மணி நேரத்தில் {cyclone} {district} மாவட்டத்தைப் பாதிக்கலாம். ஆபத்தான காற்றும் கனமழையும் இருக்கலாம். "
          "உள்ளூர் அதிகாரிகளின் அறிவுறுத்தல்களைப் பின்பற்றுங்கள்; கூறப்பட்டால் அருகிலுள்ள புயல் தங்குமிடத்திற்குச் செல்லுங்கள். {source}",
}
SOURCE_NOTE = {"MODEL": {"en": "(Model-based, unofficial - check IMD.)", "hi": "(मॉडल-आधारित, अनौपचारिक - IMD देखें।)"},
               "OFFICIAL": {"en": "(Official advisory.)", "hi": "(आधिकारिक सूचना।)"}}
PHONE_RE = re.compile(r"^\+?[0-9]{10,15}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
CONSENT_TEXT = ("I consent to receive cyclone warnings for my selected district on the chosen channels. "
                "I can unsubscribe at any time. My exact location is not stored.")


def render(lang, level, cyclone, district, hours, source="MODEL"):
    lang = lang if lang in TEMPLATES else "en"
    note = SOURCE_NOTE.get(source, {}).get(lang, SOURCE_NOTE.get(source, {}).get("en", ""))
    h = "?" if hours is None else int(round(hours))
    return TEMPLATES[lang].format(level=level, cyclone=cyclone, district=district, hours=h, source=note).strip()


def register(data):
    name = (data.get("name") or "").strip()[:80]
    chans = [c for c in data.get("channels", []) if c in CHANNELS]
    lang = data.get("language", "en")
    if data.get("consent") is not True:
        raise ValueError("explicit consent is required")
    if not chans:
        raise ValueError("choose at least one channel")
    if lang not in LANGS:
        raise ValueError("unsupported language")
    email, phone = (data.get("email") or "").strip(), (data.get("phone") or "").strip()
    if ("email" in chans) and not EMAIL_RE.match(email):
        raise ValueError("valid email required for the email channel")
    if ({"sms", "whatsapp"} & set(chans)) and not PHONE_RE.match(phone):
        raise ValueError("valid phone (E.164, e.g. +919876543210) required for SMS/WhatsApp")
    dist = geo_risk.districts()
    m = dist[dist["district"].str.lower() == str(data.get("district", "")).lower()]
    if m.empty:
        raise ValueError("unknown district")
    return db.x("INSERT INTO registrations(name,email,phone,channels,language,district,state,consent_at,"
                "consent_text,active) VALUES(?,?,?,?,?,?,?,?,?,1)",
                (name, email, phone, json.dumps(chans), lang, m["district"].iloc[0], m["state"].iloc[0],
                 db.now_iso(), CONSENT_TEXT))


def unsubscribe(contact):
    c = contact.strip()
    return db.x("UPDATE registrations SET active=0 WHERE active=1 AND (email=? OR phone=?)", (c, c))


# ---- providers -----------------------------------------------------------
class ProviderNotConfigured(Exception):
    pass


def _twilio(to, body, whatsapp):
    sid, tok = env("TWILIO_ACCOUNT_SID"), env("TWILIO_AUTH_TOKEN")
    frm = env("TWILIO_WHATSAPP_FROM") if whatsapp else env("TWILIO_SMS_FROM")
    if not (sid and tok and frm):
        raise ProviderNotConfigured("Twilio credentials / sender not configured")
    r = requests.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json", auth=(sid, tok), timeout=20,
                      data={"From": frm, "To": ("whatsapp:" if whatsapp else "") + to, "Body": body})
    r.raise_for_status()
    return "twilio"


def _smtp(to, subject, body):
    host = env("SMTP_HOST")
    if not host:
        raise ProviderNotConfigured("SMTP_HOST not configured")
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = env("SMTP_FROM", "alerts@vayudrishti.local"), to, subject
    m.set_content(body)
    with smtplib.SMTP(host, int(env("SMTP_PORT", "587")), timeout=20) as s:
        s.starttls()
        if env("SMTP_USER"):
            s.login(env("SMTP_USER"), env("SMTP_PASSWORD", ""))
        s.send_message(m)
    return "smtp"


def _send(channel, contact, body, live, subject="VayuDrishti cyclone alert"):
    """Returns (status, provider, detail). Never raises."""
    if not live:
        return "TEST_LOGGED", "test-sandbox", "test mode: message NOT sent"
    try:
        if channel in ("in_app", "browser"):
            return "DELIVERED", channel, "shown in the app / via browser notification"
        if channel == "sms":
            return "SENT", _twilio(contact["phone"], body, False), ""
        if channel == "whatsapp":
            return "SENT", _twilio(contact["phone"], body, True), ""
        if channel == "email":
            return "SENT", _smtp(contact["email"], subject, body), ""
    except ProviderNotConfigured as e:
        return "FAILED", channel, f"not configured: {e}"
    except Exception as e:
        log.warning("send failed: %s", e)
        return "FAILED", channel, str(e)[:300]
    return "FAILED", channel, "unknown channel"


def _live(settings, key="notify_live_enabled"):
    return NOTIFY_MODE == "live" and bool(settings.get(key))


def dispatch(alert_id, actor, settings):
    a = db.one("SELECT * FROM alerts WHERE id=?", (alert_id,))
    if not a:
        raise KeyError("alert not found")
    if a["status"] != "APPROVED":
        raise ValueError("only APPROVED alerts can be dispatched")
    p = json.loads(a["payload"])
    live = _live(settings)
    cyc = p.get("cyclone", {}).get("name", "cyclone")
    hrs = p.get("eta_hours")
    counts = {"queued": 0, "duplicates_skipped": 0, "mode": "live" if live else "test"}
    for reg in db.q("SELECT * FROM registrations WHERE active=1 AND district=?", (a["district"],)):
        body = render(reg["language"], a["level"], cyc, a["district"], hrs, a["source"])
        for ch in json.loads(reg["channels"]):
            now = db.now_iso()
            nid = db.x("INSERT OR IGNORE INTO notifications(alert_id,alert_version,recipient_type,recipient_id,channel,"
                       "language,body,status,attempts,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (alert_id, a["version"], "user", reg["id"], ch, reg["language"], body, "PENDING", 0, now, now))
            if not nid:
                counts["duplicates_skipped"] += 1
                continue
            st, prov, det = _send(ch, reg, body, live)
            db.x("UPDATE notifications SET status=?,provider=?,detail=?,attempts=1,updated_at=? WHERE id=?",
                 (st, prov, det, db.now_iso(), nid))
            counts["queued"] += 1
    db.audit(actor, "dispatch_public", f"{alert_id} v{a['version']} {counts}")
    return counts


def retry_failed(settings, actor="system"):
    live, mx, n = _live(settings), settings["retry_max_attempts"], 0
    for nt in db.q("SELECT * FROM notifications WHERE status='FAILED' AND attempts<?", (mx,)):
        reg = db.one("SELECT * FROM registrations WHERE id=? AND active=1", (nt["recipient_id"],)) \
            if nt["recipient_type"] == "user" else db.one("SELECT * FROM authorities WHERE id=? AND active=1", (nt["recipient_id"],))
        if not reg:
            continue
        st, prov, det = _send(nt["channel"], reg, nt["body"], live)
        db.x("UPDATE notifications SET status=?,provider=?,detail=?,attempts=attempts+1,updated_at=? WHERE id=?",
             (st, prov, det, db.now_iso(), nt["id"]))
        n += 1
    db.audit(actor, "retry_failed", f"{n} retried")
    return n


# ---- authorities (government / disaster-management recipients) -----------------------------------
def add_authority(data, actor):
    if not data.get("name") or not EMAIL_RE.match(data.get("email", "")):
        raise ValueError("name and valid email required")
    return db.x("INSERT INTO authorities(name,level,district,email,phone,authorized,verified_by,active) VALUES(?,?,?,?,?,?,?,1)",
                (data["name"][:120], data.get("level", "district"), data.get("district"), data["email"],
                 data.get("phone", ""), 1 if data.get("authorized") else 0, actor))


def dispatch_authorities(alert_id, actor, settings):
    a = db.one("SELECT * FROM alerts WHERE id=?", (alert_id,))
    if not a or a["status"] != "APPROVED":
        raise ValueError("alert must exist and be APPROVED")
    live = _live(settings, "authority_send_enabled")
    p = json.loads(a["payload"])
    body = (f"[VayuDrishti {a['source']} alert {a['id']}] {a['level']} - {a['district']}, {a['state']}. "
            f"Cyclone {p.get('cyclone', {}).get('name', '')}. ETA ~{p.get('eta_hours')} h. "
            f"Source: {p.get('source')}. Limitations: model-based, requires official verification.")
    sent = 0
    for au in db.q("SELECT * FROM authorities WHERE active=1 AND authorized=1 AND (district IS NULL OR district='' OR district=?)",
                   (a["district"],)):
        now = db.now_iso()
        nid = db.x("INSERT OR IGNORE INTO notifications(alert_id,alert_version,recipient_type,recipient_id,channel,language,"
                   "body,status,attempts,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (alert_id, a["version"], "authority", au["id"], "email", "en", body, "PENDING", 0, now, now))
        if nid:
            st, prov, det = _send("email", au, body, live, f"VayuDrishti alert {a['id']}")
            db.x("UPDATE notifications SET status=?,provider=?,detail=?,attempts=1,updated_at=? WHERE id=?",
                 (st, prov, det, db.now_iso(), nid))
            sent += 1
    db.audit(actor, "dispatch_authorities", f"{alert_id} -> {sent} recipients ({'live' if live else 'test'})")
    return {"recipients": sent, "mode": "live" if live else "test"}
