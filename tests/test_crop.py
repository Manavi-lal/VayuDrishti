"""Margin detection and crop (SYNTHETIC quicklook-style images: frame, header strip, legend bar)."""
import hashlib
import io

import numpy as np
import requests
from PIL import Image, ImageDraw

from backend.imaging import crop
from tests import synth_sat as S
from tests.test_analysis_api import new_session, wait
from tests.test_imaging_engine import BOUNDS, seq
from tests.conftest import TMP


def annotated(c, head=24, foot=40, side=3):
    """Cloud picture inside: black side frames, white header strip with text, legend colour bar at the bottom."""
    im = Image.open(io.BytesIO(S.to_png_bytes(c))).convert("RGB")
    w, h = im.size
    can = Image.new("RGB", (w + 2 * side, h + head + foot), "white")
    can.paste(im, (side, head))
    d = ImageDraw.Draw(can)
    d.rectangle([0, 0, side - 1, can.size[1]], fill="black")
    d.rectangle([w + side, 0, can.size[0], can.size[1]], fill="black")
    d.rectangle([0, 0, can.size[0], 1], fill="black")
    d.rectangle([0, head - 2, can.size[0], head - 1], fill="black")
    d.text((8, 6), "io012024 | 52 kt | 20.3N 88.8E", fill="black")
    d.rectangle([0, head + h, can.size[0], head + h + 1], fill="black")
    for x in range(w):
        d.line([(x + side, head + h + 8), (x + side, head + h + 30)], fill=(x % 255, 255 - x % 255, 120))
    return can, (side, head, side + w, head + h)


def test_suggest_finds_frame_header_and_legend():
    can, box = annotated(seq(n=1)[0])
    out = crop.suggest(np.asarray(can))
    x0, y0, x1, y1 = out["crop"]
    assert out["found"] and abs(x0 - box[0]) <= 2 and abs(x1 - box[2]) <= 2 and abs(y0 - box[1]) <= 3 and abs(y1 - box[3]) <= 3
    assert any("NOT removed" in r for r in out["reasons"])               # honest about what a crop cannot do


def test_clean_image_gets_no_crop_and_degenerate_images_do_not_crash():
    c = (np.random.default_rng(1).random((200, 200, 3)) * 200 + 20).astype(np.uint8)
    out = crop.suggest(c)
    assert out["found"] is False and out["crop"] == [0, 0, 200, 200]
    out = crop.suggest(np.full((100, 100, 3), 255, np.uint8))             # all white: refuses to crop away everything
    assert out["found"] is False and out["crop"] == [0, 0, 100, 100]
    assert crop.suggest(np.zeros((50, 50), np.uint16))["crop"] == [0, 0, 50, 50]


def test_clean_validates_user_crop():
    assert crop.clean([1.2, 2, 200, 300], 400, 400) == [1, 2, 200, 300]
    for bad in ([0, 0, 500, 100], [10, 10, 10, 90], [0, 0, 30, 30], [0, 0, 5], ["a", 0, 100, 100], None):
        try:
            crop.clean(bad, 400, 400)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")


def test_crop_api_flow_original_kept_and_warning_resolved(met):
    sid = new_session(met)
    frames = [annotated(c)[0] for c in seq(n=3)]
    fs = []
    for h, im in zip((8, 9, 10), frames):
        b = io.BytesIO(); im.save(b, "PNG")
        fs.append(("files", (f"ir_20261120_{h:02d}00.png", io.BytesIO(b.getvalue()), "image/png")))
    ids = requests.post(met.base + f"/api/sessions/{sid}/images", headers=met.h, files=fs).json()["accepted"]
    folder = TMP / "uploads_srv" / "sessions" / sid
    originals = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.glob("*.png") if ".thumb" not in p.name}
    for iid in ids:
        sg = met.get(f"/api/sessions/{sid}/images/{iid}/suggest-crop").json()
        assert sg["found"] and sg["current"] is None
        bad = requests.patch(met.base + f"/api/sessions/{sid}/images/{iid}", headers=met.h, json={"crop": [0, 0, 99999, 10]})
        assert bad.status_code == 400
        ok = requests.patch(met.base + f"/api/sessions/{sid}/images/{iid}", headers=met.h,
                            json={"crop": sg["crop"], "channel": "IR1", **BOUNDS})
        assert ok.status_code == 200 and ok.json()["image"]["metadata"]["crop"] == sg["crop"]
        pv = met.get(f"/api/sessions/{sid}/images/{iid}/crop-preview", params=dict(zip(("x0", "y0", "x1", "y1"), sg["crop"])))
        assert pv.status_code == 200 and pv.content[:4] == b"\x89PNG"
    rid = met.post(f"/api/sessions/{sid}/analyze").json()["id"]
    d, _ = wait(met, sid, rid)
    assert d["status"] == "DONE"
    assert not any("ANNOTATED" in w for w in d["result"]["warnings"])        # margins/legend gone after cropping
    assert d["result"]["grid"]["height"] <= 512
    now = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.glob("*.png") if ".thumb" not in p.name}
    assert now == originals                                                  # original files untouched
    clr = requests.patch(met.base + f"/api/sessions/{sid}/images/{ids[0]}", headers=met.h, json={"crop": None})
    assert clr.status_code == 200 and "crop" not in {k: v for k, v in clr.json()["image"]["user_overrides"].items()}
    assert met.get(f"/api/sessions/{sid}/images/{'0' * 32}/suggest-crop").status_code == 404


def test_pseudocolour_image_is_flagged_and_not_interpreted(met):
    sid = new_session(met)
    g = seq(n=1)[0]
    rgb = np.zeros(g.shape + (3,), np.uint8)                       # rainbow palette: hue encodes value
    v = np.clip(g / max(float(g.max()), 1e-6), 0, 1)
    rgb[..., 0] = (255 * np.abs(np.sin(v * 9))).astype(np.uint8)
    rgb[..., 1] = (255 * np.abs(np.sin(v * 9 + 2))).astype(np.uint8)
    rgb[..., 2] = (255 * np.abs(np.sin(v * 9 + 4))).astype(np.uint8)
    b = io.BytesIO(); Image.fromarray(rgb).save(b, "PNG")
    r = requests.post(met.base + f"/api/sessions/{sid}/images", headers=met.h,
                      files=[("files", ("ir_20261120_0800.png", io.BytesIO(b.getvalue()), "image/png"))])
    iid = r.json()["accepted"][0]
    requests.patch(met.base + f"/api/sessions/{sid}/images/{iid}", headers=met.h, json={"channel": "IR1", **BOUNDS})
    rid = met.post(f"/api/sessions/{sid}/analyze").json()["id"]
    d, _ = wait(met, sid, rid)
    res = d["result"]
    assert res["input_invalid"] and "pseudocolour" in res["input_invalid"][0]
    assert res["development"].startswith("not assessed") and res["rotation_evidence"]["possible_rotating_pattern"] is False
    assert res["evidence_consistency"] is None and "NOT valid" in res["findings"][0]
    assert any("PSEUDOCOLOUR" in w for w in res["warnings"])
