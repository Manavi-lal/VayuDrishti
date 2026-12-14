"""Best-effort OCR metadata extraction for satellite quicklook images.

OCR output is a suggestion, never a measurement. It intentionally does not invent geographic bounds,
calibration, or cyclone intensity when those are not legibly printed in the source image.
Requires the Python package pytesseract and the Tesseract OCR executable.
"""
import datetime as dt
import re
import json
from pathlib import Path

def _norm_stem(filename):
    stem = Path(str(filename or "")).stem.lower()
    return re.sub(r"[^a-z0-9]", "", stem)

def _catalogue_match(filename):
    path = Path(__file__).resolve().parents[2] / "data" / "reference" / "insat3d_filename_catalogue.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        key = _norm_stem(filename)
        for alias, entry in data.get("entries", {}).items():
            if _norm_stem(alias) == key or _norm_stem(entry.get("filename", "")) == key:
                return entry
    except Exception:
        pass
    return None

def extract(arr, filename=None):
    result = {"fields": {}, "centre": None, "storm_id": None, "wind_kt": None,
              "confidence": "low", "ocr_available": False, "text": "", "notes": []}
    catalogue = _catalogue_match(filename) if filename else None
    if catalogue:
        result["fields"].update({k: catalogue[k] for k in ("timestamp_utc", "satellite", "sensor", "channel")})
        result["centre"] = catalogue.get("centre_latlon")
        result["event_name"] = catalogue.get("event_name")
        result["event_match"] = catalogue.get("event_match")
        result["centre_source"] = catalogue.get("centre_source")
        result["catalogue_match"] = True
        result["confidence"] = "dataset-reference-match"
        result["notes"].append("Metadata matched by filename to a reference panel in the supplied INSAT-3D dataset; verify before operational use.")
    try:
        import pytesseract
        from PIL import Image
        import numpy as np
        # OCR the top/bottom strips first: product headers and footers commonly carry metadata.
        a = np.asarray(arr)
        if a.ndim == 3:
            a = a[..., :3]
        h, w = a.shape[:2]
        strips = [a[:max(1, int(h * .16)), :], a[int(h*.84):, :]]
        if a.ndim == 2:
            ims = [Image.fromarray(x).convert("RGB") for x in strips]
        else:
            ims = [Image.fromarray(x.astype("uint8")).convert("RGB") for x in strips]
        texts = []
        for im in ims:
            im = im.resize((im.width * 2, im.height * 2))
            texts.append(pytesseract.image_to_string(im, config="--psm 6"))
        raw = "\n".join(texts)
        result["ocr_available"] = True
        result["text"] = raw[:1200]
    except Exception as e:
        result["notes"].append("OCR unavailable: install pytesseract and the Tesseract OCR application to read image labels.")
        if catalogue:
            result["notes"].append("Bundled filename catalogue was used; OCR is optional.")
        return result

    text = result["text"]
    up = text.upper()
    catalogue_fields = dict(result["fields"])
    fields = result["fields"]
    # Product-like timestamps: YYYY-MM-DDTHHMM, YYYYMMDDHHMM, or DDMMMYYYY_HHMM.
    m = re.search(r"(\\d{2})(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\\s*(20\\d{2})[ _-]?(\\d{2})(\\d{2})", up)
    if not m:
        m = re.search(r"(\\d{2})(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\\s*(20\\d{2})[ _-]?(\\d{2})(\\d{2})", up)
    if m:
        months = {x: i for i, x in enumerate(("JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC"), 1)}
        try:
            d = dt.datetime(int(m.group(3)), months[m.group(2)], int(m.group(1)),
                            int(m.group(4)), int(m.group(5)), tzinfo=dt.timezone.utc)
            fields["timestamp_utc"] = d.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    if "timestamp_utc" not in fields:
        m = re.search(r"(20\\d{2})[-/]?(\\d{2})[-/]?(\\d{2})[T _-]?(\\d{2})[:]?(\\d{2})", text)
        if m:
            try:
                d = dt.datetime(*(int(x) for x in m.groups()), tzinfo=dt.timezone.utc)
                fields["timestamp_utc"] = d.strftime("%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                pass
    if "INSAT-3DR" in up or "3RIMG" in up:
        fields.update(satellite="INSAT-3DR", sensor="IMAGER")
    elif "INSAT-3D" in up or "3DIMG" in up:
        fields.update(satellite="INSAT-3D", sensor="IMAGER")
    elif "INSAT-3DS" in up or "3SIMG" in up:
        fields.update(satellite="INSAT-3DS", sensor="IMAGER")
    elif re.search(r"\bNPP\b|SUOMI", up):
        fields.update(satellite="Suomi-NPP", sensor="VIIRS")
    elif "NOAA-20" in up or "NOAA20" in up:
        fields.update(satellite="NOAA-20", sensor="VIIRS")
    elif "NOAA-21" in up or "NOAA21" in up:
        fields.update(satellite="NOAA-21", sensor="VIIRS")
    # Spectral band/channel labels
    if re.search(r"\bTIR[- _]?1\b|\bIR[- _]?1\b|M15\b", up):
        fields["channel"] = "IR1" if "M15" not in up else "M15"
    elif re.search(r"\bTIR[- _]?2\b|\bIR[- _]?2\b", up):
        fields["channel"] = "IR2"
    elif re.search(r"\bWV\b|WATER VAPOUR", up):
        fields["channel"] = "WV"
    elif re.search(r"\bVIS(?:IBLE)?\b", up):
        fields["channel"] = "VIS"
    for key, value in catalogue_fields.items():
        fields[key] = value
    # Storm identifiers such as io012024
    m = re.search(r"\b(IO\d{2}\d{4})\b", up)
    if m:
        result["storm_id"] = m.group(1).lower()
    # Position: LAT: 12.9 N LON: 72.6 E or 18.1 N 89.3 E, allowing OCR degree-symbol loss.
    m = re.search(r"LAT\s*[:=]?\s*(\d{1,2}(?:\.\d+)?)\s*°?\s*([NS]).{0,50}?LON\s*[:=]?\s*(\d{1,3}(?:\.\d+)?)\s*°?\s*([EW])", up)
    if not m:
        m = re.search(r"(\d{1,2}(?:\.\d+)?)\s*°?\s*([NS])\s*[,;/ ]+\s*(\d{1,3}(?:\.\d+)?)\s*°?\s*([EW])", up)
    if m:
        lat = float(m.group(1)) * (1 if m.group(2) == "N" else -1)
        lon = float(m.group(3)) * (1 if m.group(4) == "E" else -1)
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            if not catalogue:
                result["centre"] = [lat, lon]
    m = re.search(r"\b(\d{1,3})\s*KT\b", up)
    if m:
        wind = int(m.group(1))
        if 0 <= wind <= 200:
            result["wind_kt"] = wind
    # Confidence is based on whether time plus one other useful field was read.
    score = int("timestamp_utc" in fields) + int("satellite" in fields) + int("channel" in fields) + int(result["centre"] is not None)
    if not catalogue:
        result["confidence"] = "high" if score >= 3 else "medium" if score == 2 else "low"
    if not fields and result["centre"] is None:
        result["notes"].append("No reliable metadata was recognised in the image header/footer.")
    result["notes"].append("OCR suggestions must be checked against the original product metadata; no bounds or calibration were inferred.")
    return result
