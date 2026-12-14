"""Analysis sessions: a set of uploaded satellite images of one region at different times.

Responsibilities: safe storage, per-image metadata (with provenance), duplicate detection, and the
cross-image VALIDATION REPORT that decides whether images may be compared at all. Nothing here does
meteorological analysis (that is Phase 3+). Uploaded images are data_class = "uploaded_user_data".
"""
import datetime as dt
import hashlib
import itertools
import json
import re
import shutil
import uuid
from pathlib import Path

from .. import db
from ..config import INDIA_NIO_BOUNDS, MAX_SESSION_IMAGES, UPLOAD_DIR
from . import crop, decode, metadata

DATA_CLASS = "uploaded_user_data"
MAX_GAP_H = 6.0              # larger gap between consecutive images -> temporal-analysis warning
MIN_OVERLAP = 0.5            # below this the images do not cover the same area -> not comparable
GOOD_OVERLAP = 0.9
BOUND_KEYS = ("lat_min", "lat_max", "lon_min", "lon_max")


def _dir(sid):
    d = (UPLOAD_DIR / "sessions" / sid).resolve()
    if UPLOAD_DIR.resolve() not in d.parents:                # defence in depth against traversal
        raise ValueError("invalid session path")
    return d


def safe_name(name):
    n = Path(str(name or "upload").replace("\\", "/")).name
    n = re.sub(r"[\x00-\x1f]", "", n)[:120].strip(". ") or "upload"
    return n


def _sid_ok(sid):
    if not re.fullmatch(r"[0-9a-f]{32}", str(sid)):
        raise KeyError("session not found")


def _iid_ok(iid):
    if not re.fullmatch(r"[0-9a-f]{16}", str(iid)):
        raise KeyError("image not found")


# ---------------- sessions --------------------------------------------------------------------------
def create(title, user_email):
    sid = uuid.uuid4().hex
    now = db.now_iso()
    db.x("INSERT INTO analysis_sessions(id,title,created_by,created_at,updated_at,status,validation) "
         "VALUES(?,?,?,?,?,?,?)",
         (sid, (title or "Untitled analysis")[:120], user_email, now, now, "EMPTY",
          json.dumps({"flags": {"assume_same_area": False}})))
    _dir(sid).mkdir(parents=True, exist_ok=True)
    return get(sid)


def _session_row(sid):
    _sid_ok(sid)
    r = db.one("SELECT * FROM analysis_sessions WHERE id=?", (sid,))
    if not r:
        raise KeyError("session not found")
    return r


def list_sessions():
    rows = db.q("SELECT s.id,s.title,s.created_by,s.created_at,s.updated_at,s.status,"
                "(SELECT COUNT(*) FROM session_images i WHERE i.session_id=s.id) n_images "
                "FROM analysis_sessions s ORDER BY s.created_at DESC LIMIT 200")
    return rows


def _image_view(r):
    d = json.loads(r["issues"] or "{}")
    return {"id": r["id"], "original_name": r["original_name"], "sha256": r["sha256"],
            "size_bytes": r["size_bytes"], "format": r["fmt"], "width": r["width"], "height": r["height"],
            "bands": r["bands"], "dtype": r["dtype"], "uploaded_at": r["uploaded_at"],
            "metadata": json.loads(r["metadata"]), "metadata_sources": json.loads(r["meta_sources"]),
            "user_overrides": json.loads(r["user_overrides"] or "{}"), "notes": d.get("notes", []),
            "data_class": DATA_CLASS, "thumbnail_url": f"/api/sessions/{r['session_id']}/images/{r['id']}/thumbnail"}


def get(sid):
    s = _session_row(sid)
    imgs = [_image_view(r) for r in db.q("SELECT * FROM session_images WHERE session_id=? ORDER BY uploaded_at,id", (sid,))]
    imgs.sort(key=lambda i: (i["metadata"].get("timestamp_utc") is None, i["metadata"].get("timestamp_utc") or "",
                             i["uploaded_at"], i["original_name"]))      # chronological; undated last
    v = json.loads(s["validation"] or "{}")
    return {"id": s["id"], "title": s["title"], "created_by": s["created_by"], "created_at": s["created_at"],
            "updated_at": s["updated_at"], "status": s["status"], "data_class": DATA_CLASS, "images": imgs,
            "validation": v, "limits": {"max_images": MAX_SESSION_IMAGES}}


def delete(sid):
    _session_row(sid)
    db.x("DELETE FROM session_images WHERE session_id=?", (sid,))
    db.x("DELETE FROM analysis_results WHERE session_id=?", (sid,))
    db.x("DELETE FROM analysis_sessions WHERE id=?", (sid,))
    shutil.rmtree(_dir(sid), ignore_errors=True)


def set_flags(sid, patch):
    s = _session_row(sid)
    v = json.loads(s["validation"] or "{}")
    fl = v.get("flags", {})
    if "assume_same_area" in patch:
        fl["assume_same_area"] = bool(patch["assume_same_area"])
    v["flags"] = fl
    db.x("UPDATE analysis_sessions SET validation=? WHERE id=?", (json.dumps(v), sid))
    if "title" in patch:
        db.x("UPDATE analysis_sessions SET title=? WHERE id=?", (str(patch["title"])[:120], sid))
    return revalidate(sid)


# ---------------- images ----------------------------------------------------------------------------
def add_images(sid, files):
    """files: [(filename, bytes)]. Each file is accepted or rejected independently.
    Returns (accepted_ids, rejected[{name, reason}])."""
    _session_row(sid)
    have = db.q("SELECT sha256 FROM session_images WHERE session_id=?", (sid,))
    hashes = {r["sha256"] for r in have}
    n = len(have)
    accepted, rejected = [], []
    for name, content in files:
        name = safe_name(name)
        if n >= MAX_SESSION_IMAGES:
            rejected.append({"name": name, "reason": f"session already holds the maximum of {MAX_SESSION_IMAGES} images"})
            continue
        digest = hashlib.sha256(content).hexdigest()
        if digest in hashes:
            rejected.append({"name": name, "reason": "duplicate: identical file already in this session"})
            continue
        try:
            info, arr, geo = decode.decode(content, name)
        except decode.ImageRejected as e:
            rejected.append({"name": name, "reason": str(e)})
            continue
        ext = {"jpeg": ".jpg", "png": ".png", "tiff": ".tif"}[info["fmt"]]
        notes = []
        if Path(name).suffix.lower() not in decode.EXT_OK.get(info["fmt"], set()):
            notes.append(f"file extension does not match its content ({info['fmt'].upper()}); content was used")
        base, bsrc, mnotes = metadata.extract(name, info, geo)
        notes += mnotes
        meta, src = metadata.apply_overrides(base, bsrc, {})
        iid = uuid.uuid4().hex[:16]
        d = _dir(sid)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{iid}{ext}").write_bytes(content)
        (d / f"{iid}.thumb.png").write_bytes(decode.make_thumb(arr))
        db.x("INSERT INTO session_images(id,session_id,original_name,stored_name,thumb_name,sha256,size_bytes,"
             "fmt,width,height,bands,dtype,status,metadata,meta_sources,user_overrides,issues,uploaded_at) "
             "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (iid, sid, name, f"{iid}{ext}", f"{iid}.thumb.png", digest, len(content), info["fmt"], info["width"],
              info["height"], info["bands"], info["dtype"], "STORED", json.dumps(meta), json.dumps(src), "{}",
              json.dumps({"notes": notes, "base_meta": base, "base_src": bsrc}), db.now_iso()))
        hashes.add(digest)
        n += 1
        accepted.append(iid)
    revalidate(sid)
    return accepted, rejected


def _img_row(sid, iid):
    _sid_ok(sid)
    _iid_ok(iid)
    r = db.one("SELECT * FROM session_images WHERE id=? AND session_id=?", (iid, sid))
    if not r:
        raise KeyError("image not found")
    return r


def update_image(sid, iid, overrides):
    r = _img_row(sid, iid)
    cur = json.loads(r["user_overrides"] or "{}")
    overrides = dict(overrides or {})
    if "crop" in overrides:
        c = overrides["crop"]
        if c in (None, "", []):
            cur.pop("crop", None)                    # clear the crop: analyse the full image again
        else:
            cur["crop"] = crop.clean(c, r["width"], r["height"])
    clean = metadata.clean_overrides(overrides)
    cur.update(clean)
    detail = json.loads(r["issues"])
    meta, src = metadata.apply_overrides(detail["base_meta"], detail["base_src"], cur)
    # Preserve machine-readable OCR / dataset-catalogue annotations when ordinary form fields are edited.
    previous_meta = json.loads(r["metadata"] or "{}")
    for key, value in previous_meta.items():
        if key.startswith(("ocr_", "dataset_")):
            meta[key] = value
    b = [meta.get(k) for k in BOUND_KEYS]
    if all(x is not None for x in b) and (b[0] >= b[1] or b[2] >= b[3]):
        raise ValueError("bounds must satisfy lat_min < lat_max and lon_min < lon_max")
    db.x("UPDATE session_images SET metadata=?,meta_sources=?,user_overrides=? WHERE id=?",
         (json.dumps(meta), json.dumps(src), json.dumps(cur), iid))
    revalidate(sid)
    return _image_view(_img_row(sid, iid))



def auto_metadata(sid, iid):
    """Read visible satellite labels using optional OCR and apply only explicitly recognised fields."""
    from . import auto_metadata as ocr
    row, arr = _array(sid, iid)
    found = ocr.extract(arr, row["original_name"])
    detail = json.loads(row["issues"] or "{}")
    base = detail.get("base_meta", {})
    base_src = detail.get("base_src", {})
    current = json.loads(row["user_overrides"] or "{}")
    changed = []
    for key, value in found.get("fields", {}).items():
        if key in metadata.EDITABLE and value and not current.get(key):
            current[key] = value
            changed.append(key)
    # Keep OCR-derived centre and source annotations in the metadata document, not as georeferenced bounds.
    meta, src = metadata.apply_overrides(base, base_src, current)
    if found.get("centre"):
        meta["ocr_centre_latlon"] = found["centre"]
        meta["ocr_centre_source"] = found.get("centre_source") or "visible image annotation (OCR; unverified)"
    if found.get("event_name"):
        meta["dataset_event_name"] = found["event_name"]
    if found.get("event_match"):
        meta["dataset_event_match"] = found["event_match"]
    if found.get("storm_id"):
        meta["ocr_storm_id"] = found["storm_id"]
    if found.get("wind_kt") is not None:
        meta["ocr_displayed_wind_kt"] = found["wind_kt"]
        meta["ocr_wind_source"] = "visible image annotation (OCR; unverified)"
    for key in changed:
        src[key] = "dataset_reference_catalogue" if found.get("catalogue_match") else "ocr"
    notes = detail.get("notes", [])
    summary = (("Dataset reference matched: " if found.get("catalogue_match") else "OCR recognised: ") +
               (", ".join(changed) if changed else "no new metadata fields") +
               f"; confidence {found.get('confidence', 'low')}.")
    notes = [x for x in notes if not (str(x).startswith("OCR recognised:") or str(x).startswith("Dataset reference matched:"))]
    notes.append(summary)
    notes.extend(x for x in found.get("notes", []) if x not in notes)
    detail["notes"] = notes
    db.x("UPDATE session_images SET metadata=?,meta_sources=?,user_overrides=?,issues=? WHERE id=?",
         (json.dumps(meta), json.dumps(src), json.dumps(current), json.dumps(detail), iid))
    revalidate(sid)
    return {"image": _image_view(_img_row(sid, iid)), "ocr": found, "applied_fields": changed,
            "message": "OCR suggestions applied where fields were empty. Review the extracted values; OCR is not authoritative."}


def remove_image(sid, iid):
    r = _img_row(sid, iid)
    db.x("DELETE FROM session_images WHERE id=?", (iid,))
    for fn in (r["stored_name"], r["thumb_name"]):
        (_dir(sid) / fn).unlink(missing_ok=True)
    revalidate(sid)


def _array(sid, iid):
    r = _img_row(sid, iid)
    info, arr, _ = decode.decode((_dir(sid) / r["stored_name"]).read_bytes(), r["original_name"])
    return r, arr


def suggest_crop(sid, iid):
    r, arr = _array(sid, iid)
    out = crop.suggest(arr)
    out["current"] = json.loads(r["metadata"]).get("crop")
    return out


def crop_preview(sid, iid, box=None):
    """PNG of the original with the crop rectangle applied (box) or, with no box, of the full image downscaled."""
    r, arr = _array(sid, iid)
    if box:
        arr = crop.apply(arr, crop.clean(box, r["width"], r["height"]))
    return decode.make_thumb(arr)


def thumb_path(sid, iid):
    r = _img_row(sid, iid)
    p = _dir(sid) / r["thumb_name"]
    if not p.exists():
        raise KeyError("thumbnail missing")
    return p


# ---------------- validation ------------------------------------------------------------------------
def _issue(level, code, msg, image=None):
    return {"level": level, "code": code, "message": msg, "image_id": image}


def _bounds(m):
    b = [m.get(k) for k in BOUND_KEYS]
    return None if any(x is None for x in b) else tuple(float(x) for x in b)


def _overlap(a, b):
    """Intersection area / smaller area, in degree^2 (adequate for an overlap screen)."""
    la, lb = max(a[0], b[0]), min(a[1], b[1])
    oa, ob = max(a[2], b[2]), min(a[3], b[3])
    if la >= lb or oa >= ob:
        return 0.0
    inter = (lb - la) * (ob - oa)
    return inter / min((a[1] - a[0]) * (a[3] - a[2]), (b[1] - b[0]) * (b[3] - b[2]))


def validate_images(images, flags=None, now=None):
    """Pure function: list of image views (from get()['images']) -> validation report dict."""
    flags = flags or {}
    now = now or dt.datetime.now(dt.timezone.utc)
    issues = []
    n = len(images)
    mode = ("empty" if n == 0 else "single_image" if n == 1 else "comparison" if n == 2
            else "temporal" if n == 3 else "advanced")
    ordered = list(images)
    for im in images:
        m = im["metadata"]
        for note in im["notes"]:
            issues.append(_issue("info", "note", note, im["id"]))
        if im["metadata_sources"].get("timestamp_utc") == "filename":
            issues.append(_issue("info", "time_from_filename",
                                 "timestamp read from the file name (assumed UTC); confirm if unsure", im["id"]))
        if m.get("radiometric_calibration", "").startswith("quicklook"):
            issues.append(_issue("warning", "uncalibrated",
                                 "8-bit quicklook image: pixel values are not calibrated brightness temperature, "
                                 "so physical temperature thresholds cannot be applied", im["id"]))
        if m.get("timestamp_utc") and dt.datetime.strptime(m["timestamp_utc"], "%Y-%m-%dT%H:%M:%SZ") \
                > now.replace(tzinfo=None) + dt.timedelta(minutes=5):
            issues.append(_issue("error", "future_time",
                                 "observation time is in the future: wrong timestamp or timezone", im["id"]))
        if n >= 2 and not m.get("timestamp_utc"):
            issues.append(_issue("needs_input", "missing_timestamp",
                                 "observation time (UTC) is missing; enter it to enable temporal analysis", im["id"]))
        if not m.get("channel"):
            issues.append(_issue("needs_input" if n >= 2 else "warning", "missing_channel",
                                 "spectral channel (VIS / IR1 / IR2 / WV ...) is unknown", im["id"]))
        if _bounds(m) is None:
            issues.append(_issue("warning" if n < 2 else "needs_input", "missing_bounds",
                                 "geographic bounds unknown; supply lat/lon bounds or the image cannot be "
                                 "placed on the map or aligned reliably", im["id"]))
        else:
            lo = _overlap(_bounds(m), (INDIA_NIO_BOUNDS[0], INDIA_NIO_BOUNDS[1], INDIA_NIO_BOUNDS[2], INDIA_NIO_BOUNDS[3]))
            if lo == 0:
                issues.append(_issue("error", "outside_scope",
                                     "image lies outside the North Indian Ocean / India analysis window", im["id"]))
            elif lo < 0.5:
                issues.append(_issue("warning", "mostly_outside_scope",
                                     "image only partly covers the North Indian Ocean / India window", im["id"]))
    # ---- timestamps
    stamped = [im for im in images if im["metadata"].get("timestamp_utc")]
    stamped.sort(key=lambda i: i["metadata"]["timestamp_utc"])
    if n >= 2:
        seen = {}
        for im in stamped:
            k = (im["metadata"]["timestamp_utc"], im["metadata"].get("channel"))
            if k in seen:
                issues.append(_issue("error", "duplicate_time",
                                     f"same timestamp and channel as image {seen[k]['original_name']}: "
                                     "not two different observations", im["id"]))
            seen.setdefault(k, im)
        times = [dt.datetime.strptime(i["metadata"]["timestamp_utc"], "%Y-%m-%dT%H:%M:%SZ") for i in stamped]
        gaps = [(b - a).total_seconds() / 3600 for a, b in zip(times, times[1:])]
        for g, a, b in zip(gaps, stamped, stamped[1:]):
            if g > MAX_GAP_H:
                issues.append(_issue("warning", "large_gap",
                                     f"{g:.1f} h between {a['original_name']} and {b['original_name']}: "
                                     "cloud motion over such a gap is poorly constrained", b["id"]))
        pos = [g for g in gaps if g > 0]
        if len(pos) >= 2 and max(pos) / min(pos) > 2:
            issues.append(_issue("warning", "irregular_interval",
                                 "observation intervals are irregular; the temporal model must use real time deltas"))
        ordered = stamped + [i for i in images if i not in stamped]
        if stamped and (now.replace(tzinfo=None) - times[-1]).total_seconds() > 24 * 3600:
            issues.append(_issue("info", "not_recent",
                                 "latest image is more than 24 h old: this is a historical / retrospective analysis, "
                                 "not a live assessment"))
    # ---- pairwise comparability
    pairs = []
    for a, b in itertools.combinations(ordered, 2):
        ma, mb = a["metadata"], b["metadata"]
        reasons, ok, level = [], True, "ok"
        ca, cb = ma.get("channel_class"), mb.get("channel_class")
        if ca and cb:
            if ca != cb:
                ok = False
                reasons.append(f"different channel types ({ma['channel']} {ca} vs {mb['channel']} {cb}): not directly comparable")
            elif ma.get("channel") != mb.get("channel"):
                level = "warning"
                reasons.append(f"different bands of the same type ({ma['channel']} vs {mb['channel']}): "
                               "brightness differs slightly; compare with care")
        else:
            level = "unverified"
            reasons.append("channel unknown for at least one image: comparability not verified")
        ba, bb = _bounds(ma), _bounds(mb)
        if ba and bb:
            ov = _overlap(ba, bb)
            if ov < MIN_OVERLAP:
                ok = False
                reasons.append(f"coverage overlap only {ov:.0%}: images do not show the same area")
            elif ov < GOOD_OVERLAP:
                level = "warning" if level == "ok" else level
                reasons.append(f"coverage overlap {ov:.0%}: analysis restricted to the common area")
            pa, pb = ma.get("pixel_size_deg"), mb.get("pixel_size_deg")
            if pa and pb and max(pa[0], pb[0]) / min(pa[0], pb[0]) > 2:
                level = "warning" if level == "ok" else level
                reasons.append("resolutions differ by more than 2x; resampling will lose detail")
        else:
            same_dims = a["width"] == b["width"] and a["height"] == b["height"]
            if flags.get("assume_same_area") and same_dims:
                level = "user_asserted" if level in ("ok", "unverified") else level
                reasons.append("same area ASSUMED by user (same pixel dimensions, no georeferencing): unverifiable")
            elif not same_dims:
                ok = False
                reasons.append("no georeferencing and different image sizes: cannot be aligned")
            else:
                level = "unverified"
                reasons.append("no georeferencing: same coverage not verified (supply bounds or confirm same area)")
        pairs.append({"a": a["id"], "b": b["id"], "comparable": ok, "level": level, "reasons": reasons})
    # ---- verdict
    errors = [i for i in issues if i["level"] == "error"]
    needs = [i for i in issues if i["level"] == "needs_input"]
    unverified = any(p["level"] == "unverified" for p in pairs)
    bad_pairs = [p for p in pairs if not p["comparable"]]
    if n == 0:
        verdict, msg = "EMPTY", "No images uploaded."
    elif n == 1:
        verdict = "READY_SINGLE" if not errors else "NOT_USABLE"
        msg = ("Single image: individual analysis only; no temporal or motion estimate is possible."
               if not errors else "Image is outside the analysis scope.")
    elif bad_pairs or errors:
        verdict, msg = "NOT_COMPARABLE", ("Some images cannot be compared reliably; see the reasons below. "
                                           "Remove or fix the listed images.")
    elif needs or unverified:
        verdict, msg = "NEEDS_INPUT", "More information is needed before images can be treated as comparable."
    elif any(i["level"] == "warning" for i in issues) or any(p["level"] in ("warning", "user_asserted") for p in pairs):
        verdict, msg = "READY_WITH_WARNINGS", "Images can be analysed together, with the cautions listed."
    else:
        verdict, msg = "READY", "Images are comparable."
    return {"verdict": verdict, "message": msg, "mode": mode, "n_images": n, "flags": flags,
            "chronological_order": [i["id"] for i in ordered if i["metadata"].get("timestamp_utc")],
            "pairs": pairs, "issues": issues, "data_class": DATA_CLASS,
            "analysis_allowed": verdict in ("READY", "READY_WITH_WARNINGS", "READY_SINGLE"),
            "validated_at": db.now_iso()}


def revalidate(sid):
    s = _session_row(sid)
    old = json.loads(s["validation"] or "{}")
    imgs = [_image_view(r) for r in db.q("SELECT * FROM session_images WHERE session_id=? ORDER BY uploaded_at,id", (sid,))]
    rep = validate_images(imgs, old.get("flags", {}))
    db.x("UPDATE analysis_sessions SET validation=?,status=?,updated_at=? WHERE id=?",
         (json.dumps(rep), rep["verdict"], db.now_iso(), sid))
    return rep
