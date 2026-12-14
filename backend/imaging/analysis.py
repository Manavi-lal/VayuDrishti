"""Phase 3e - temporal image analysis orchestrator.

Input : chronological session images (already validated as comparable).
Output: JSON-safe result dict + PNG artifacts (base / mask / marks / change layers).

EVERYTHING here is feature-based and heuristic: no trained model is involved (Phase 4+). Thresholds below are
documented engineering heuristics, NOT validated on real cyclone cases yet, and results must be read as
"indicators", never as a cyclone detection or forecast. 'Evidence consistency' is the share of indicators that
agree, scaled by image quality; it is not a probability and not a measured accuracy.
"""
import datetime as dt
import math
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from . import features as F
from . import motion as M
from . import prep, segment

STATEMENT = ("Feature-based image analysis only. A cyclone-like cloud appearance is NOT confirmation of a tropical "
             "cyclone, and these indicators do not forecast formation, intensity or landfall. Confirmation needs "
             "wind/pressure observations and the responsible meteorological authority.")
HEUR = {"expand_pct_per_h": 10.0, "organisation_per_h": 0.03, "min_coherence": 0.35, "min_spiral_offset_deg": 8.0,
        "rapid_org_per_h": 0.10, "rapid_area_pct_per_h": 25.0, "elongated_ecc": 0.93, "low_quality": 0.4}


def _f(x, nd=3):
    if x is None:
        return None
    x = float(x)
    return round(x, nd) if math.isfinite(x) else None


def _hours(t0, t1):
    p = lambda s: dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")
    return (p(t1) - p(t0)).total_seconds() / 3600


def trend(values, hours):
    """Least-squares slope per hour with standard error (n>=3) and a significance flag (n>=4, |slope| > 2 SE)."""
    v, t = np.asarray(values, float), np.asarray(hours, float)
    ok = np.isfinite(v)
    v, t = v[ok], t[ok]
    n = len(v)
    if n < 2 or np.ptp(t) == 0:
        return {"n": n, "slope_per_h": None, "rel_pct_per_h": None, "se": None, "significant": False}
    A = np.vstack([t - t.mean(), np.ones(n)]).T
    coef, res, *_ = np.linalg.lstsq(A, v, rcond=None)
    slope = float(coef[0])
    se = None
    if n >= 3:
        resid = v - A @ coef
        se = float(math.sqrt((resid @ resid) / (n - 2) / ((t - t.mean()) ** 2).sum()))
    base = float(np.mean(np.abs(v))) or 1.0
    return {"n": n, "slope_per_h": _f(slope, 4), "rel_pct_per_h": _f(100 * slope / base, 1), "se": _f(se, 4),
            "significant": bool(n >= 4 and se is not None and abs(slope) > 2 * se)}


def _label(rel, thr, up, down, flat):
    if rel is None:
        return "not measurable"
    return up if rel > thr else down if rel < -thr else flat


def _associate(prev_cl, prev_flow_mv, clusters, shape):
    """Pick the cluster in the next frame that best continues the previous primary cluster."""
    if not clusters:
        return None, "no convective cluster found"
    if prev_cl is None:
        return clusters[0], "largest convective cluster"
    px, py = prev_cl["centroid_xy"][0] + prev_flow_mv[0], prev_cl["centroid_xy"][1] + prev_flow_mv[1]
    lim = 0.25 * max(shape)
    best = min(clusters, key=lambda c: math.hypot(c["centroid_xy"][0] - px, c["centroid_xy"][1] - py))
    d = math.hypot(best["centroid_xy"][0] - px, best["centroid_xy"][1] - py)
    if d <= lim:
        return best, "continuity with previous frame"
    return clusters[0], "continuity lost; largest cluster used (association uncertain)"


def run(items, progress=lambda stage, frac: None, out_dir=None):
    """items: chronological [{id, name, path, meta}]. See module docstring."""
    t_start = time.time()
    timings = {}
    n = len(items)
    if n == 0:
        raise ValueError("no images")
    if n >= 2 and not all(it["meta"].get("timestamp_utc") for it in items):
        raise ValueError("every image needs an observation time for temporal analysis")
    progress("preprocessing images", 0.05)
    t0 = time.time()
    frames, grid, thr = prep.build_frames(items)
    timings["preprocess_s"] = round(time.time() - t0, 2)
    hours = [0.0] + [_hours(frames[0].time, f.time) for f in frames[1:]] if n > 1 else [0.0]
    if n > 1 and any(b <= a for a, b in zip(hours, hours[1:])):
        raise ValueError("observation times are not strictly increasing")
    hemi = "N"
    hemi_note = "Northern Hemisphere assumed (no georeferencing)"
    if grid.georeferenced:
        hemi = "N" if (grid.bounds[0] + grid.bounds[1]) / 2 >= 0 else "S"
        hemi_note = f"hemisphere from image latitude ({hemi})"

    progress("segmenting cloud regions", 0.2)
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=min(4, n)) as ex:
        segs = list(ex.map(lambda f: segment.segment(f.c, f.valid, thr, grid), frames))
    qual = [segment.quality(f.c, f.valid, s, grid.calibrated) for f, s in zip(frames, segs)]
    timings["segmentation_s"] = round(time.time() - t0, 2)

    progress("estimating cloud motion", 0.4)
    t0 = time.time()
    flows, fq, gshift = [], [], []
    if n > 1:
        def pair(i):
            fl, q = M.estimate_flow(frames[i].c, frames[i + 1].c, segs[i]["cloud"], segs[i + 1]["cloud"])
            try:
                gs = M.global_shift(frames[i].c, frames[i + 1].c)
            except Exception:
                gs = (float("nan"), float("nan"))
            return fl, q, gs
        with ThreadPoolExecutor(max_workers=min(4, n - 1)) as ex:
            for fl, q, gs in ex.map(pair, range(n - 1)):
                flows.append(fl), fq.append(q), gshift.append(gs)
    timings["motion_s"] = round(time.time() - t0, 2)

    # ---- follow the primary system through the sequence
    primary, assoc = [], []
    prev, mv = None, (0.0, 0.0)
    for i in range(n):
        cl, why = _associate(prev, mv, segs[i]["clusters"], (grid.h, grid.w))
        primary.append(cl), assoc.append(why)
        if cl is not None and i < n - 1:
            m = segs[i]["labels"] == cl["label"]
            mv = (float(np.median(flows[i][..., 0][m])), float(np.median(flows[i][..., 1][m]))) if m.any() else (0.0, 0.0)
        prev = cl

    progress("measuring cloud-pattern organisation", 0.6)
    t0 = time.time()

    def feat(i):
        cl = primary[i]
        if cl is None:
            return None
        cx, cy, info = F.find_centre(frames[i].c, cl, thr["cloud"])
        R = info["analysis_radius_px"]
        circ = F.circulation_features(frames[i].c, cx, cy, R, hemi)
        sym = F.symmetry(frames[i].c, cx, cy, R)
        eye = F.eye_candidate(frames[i].c, cx, cy, R, thr["conv"])
        return {"cx": cx, "cy": cy, "R": R, "info": info, "circ": circ, "sym": sym, "eye": eye}
    with ThreadPoolExecutor(max_workers=min(4, n)) as ex:
        feats = list(ex.map(feat, range(n)))
    timings["features_s"] = round(time.time() - t0, 2)

    # ---- per-image records
    per_image, series = [], {k: [] for k in ("area", "deep", "mean_c", "coh", "sym", "cloud_frac", "conv_frac")}
    area_key = "area_km2" if grid.km_per_px else "area_px"
    deep_key = "deep_area_km2" if grid.km_per_px else "deep_area_px"
    for i, (fr, sg, q, cl, ft) in enumerate(zip(frames, segs, qual, primary, feats)):
        rec = {"image_id": fr.image_id, "name": fr.name, "time_utc": fr.time, "channel": fr.channel,
               "metadata": {k: items[i]["meta"].get(k) for k in ("satellite", "sensor", "channel", "timestamp_utc",
                            "ocr_centre_latlon", "ocr_storm_id", "ocr_displayed_wind_kt",
                            "dataset_event_name", "dataset_event_match",
                            "lat_min", "lat_max", "lon_min", "lon_max", "radiometric_calibration")},
               "hours_from_first": _f(hours[i], 3), "quality": q, "cloud_cover_frac": _f(sg["cloud_frac"]),
               "convective_frac": _f(sg["conv_frac"]), "deep_convective_frac": _f(sg["deep_frac"]),
               "n_convective_clusters": len(sg["clusters"]), "primary_association": assoc[i], "primary": None}
        if cl is not None and ft is not None:
            ll = prep.px_to_latlon(grid, ft["cx"], ft["cy"])
            rec["primary"] = {
                "area_px": cl["area_px"], "area_km2": _f(cl.get("area_km2"), 0), "deep_area_px": cl["deep_area_px"],
                "deep_area_km2": _f(cl.get("deep_area_km2"), 0), "eccentricity": _f(cl["eccentricity"], 2),
                "elongated": bool(cl["eccentricity"] >= HEUR["elongated_ecc"]), "mean_cloudiness": _f(cl["mean_c"]),
                "centre_px": [_f(ft["cx"], 1), _f(ft["cy"], 1)], "centre_latlon": [_f(ll[0], 3), _f(ll[1], 3)] if ll else None,
                "centre_sharpness": _f(ft["info"]["centre_sharpness"], 2),
                "pattern_coherence": _f(ft["circ"]["coherence"], 2), "spiral_offset_deg": _f(ft["circ"]["offset_deg"], 1),
                "spiral_sense": ft["circ"]["spiral_sense"], "symmetry": _f(ft["sym"], 2),
                "eye_like_candidate": ft["eye"],
                "min_bt_k": _f(float(frames[i].bt_k[segs[i]["labels"] == cl["label"]].min()), 1)
                if frames[i].bt_k is not None else None}
            series["area"].append(cl.get(area_key))
            series["deep"].append(cl.get(deep_key))
            series["mean_c"].append(cl["mean_c"])
            series["coh"].append(ft["circ"]["coherence"])
            series["sym"].append(ft["sym"])
        else:
            for k in ("area", "deep", "mean_c", "coh", "sym"):
                series[k].append(float("nan"))
        series["cloud_frac"].append(sg["cloud_frac"])
        series["conv_frac"].append(sg["conv_frac"])
        per_image.append(rec)

    # ---- per-pair motion
    pairs = []
    for i in range(n - 1):
        dt_h = hours[i + 1] - hours[i]
        mask = (segs[i]["labels"] == primary[i]["label"]) if primary[i] else np.zeros_like(segs[i]["cloud"])
        sm = M.system_motion(flows[i], mask, primary[i], primary[i + 1], dt_h, grid)
        circ = F.flow_circulation(flows[i], feats[i]["cx"], feats[i]["cy"], feats[i]["R"], dt_h) if feats[i] else \
            {"tangential_px_per_h": float("nan"), "mean_vorticity_per_h": float("nan")}
        d = frames[i + 1].c - frames[i].c
        gx, gy = gshift[i]
        big = math.hypot(gx, gy) > 0.05 * max(grid.h, grid.w) if math.isfinite(gx) else False
        pr = {"from": per_image[i]["image_id"], "to": per_image[i + 1]["image_id"], "dt_h": _f(dt_h, 3),
              "flow_quality": fq[i], "system_motion": {k: _f(v, 2) for k, v in sm.items()},
              "apparent_circulation": {k: _f(v, 3) for k, v in circ.items()},
              "fraction_brighter": _f(float((d > 0.08).mean()), 3), "fraction_dimmer": _f(float((d < -0.08).mean()), 3),
              "whole_field_shift_px": [_f(gx, 2), _f(gy, 2)], "whole_field_shift_large": bool(big)}
        pairs.append(pr)

    # ---- trends and assessment
    progress("summarising temporal change", 0.8)
    tr = {k: trend(series[k], hours) for k in series}
    n_ok = int(np.isfinite(series["area"]).sum())
    indicators, missing = [], []
    if n >= 2 and n_ok >= 2:
        a, dpt, co, sy = tr["area"], tr["deep"], tr["coh"], tr["sym"]
        a_lab = _label(a["rel_pct_per_h"], HEUR["expand_pct_per_h"], "expanding", "contracting", "little change")
        d_lab = _label(dpt["rel_pct_per_h"], HEUR["expand_pct_per_h"], "intensifying", "weakening", "little change")
        co_lab = _label(co["slope_per_h"], HEUR["organisation_per_h"], "increasing", "decreasing", "little change")
        sy_lab = _label(sy["slope_per_h"], HEUR["organisation_per_h"], "increasing", "decreasing", "little change")
        indicators = [{"name": "convective cloud area", "state": a_lab, "slope": a, "unit": "km2" if grid.km_per_px else "px"},
                      {"name": "deep-convection area", "state": d_lab, "slope": dpt, "unit": "km2" if grid.km_per_px else "px"},
                      {"name": "spiral / curved-band coherence", "state": co_lab, "slope": co, "unit": "index"},
                      {"name": "axisymmetry of the cloud pattern", "state": sy_lab, "slope": sy, "unit": "index"}]
    ups = sum(1 for x in indicators if x["state"] in ("expanding", "intensifying", "increasing"))
    downs = sum(1 for x in indicators if x["state"] in ("contracting", "weakening", "decreasing"))
    # movement
    mv_list = [p["system_motion"] for p in pairs]
    sp_key = "flow_speed_kmh" if grid.km_per_px else "flow_speed_px_per_h"
    speeds = [m[sp_key] for m in mv_list if m.get(sp_key) is not None]
    brgs = [m["flow_bearing_deg"] for m in mv_list if m.get("flow_bearing_deg") is not None]
    movement = None
    if speeds:
        ang = np.deg2rad(brgs)
        mean_b = (math.degrees(math.atan2(np.sin(ang).mean(), np.cos(ang).mean())) + 360) % 360
        spread = float(math.degrees(math.sqrt(max(0, -2 * math.log(max(1e-9, math.hypot(np.sin(ang).mean(), np.cos(ang).mean())))))))
        reliable = [q["reliable"] for q in fq]
        movement = {"mean_speed": _f(np.mean(speeds), 1), "unit": "km/h" if grid.km_per_px else "px/h",
                    "mean_bearing_deg": _f(mean_b, 0), "direction": M.compass16(mean_b), "bearing_spread_deg": _f(spread, 0),
                    "pairs_reliable": f"{sum(reliable)}/{len(reliable)}", "basis": "apparent cloud-system motion (not wind)"}
    # rotation evidence: needs structure + independent flow circulation + persistence
    sign = 1 if hemi == "N" else -1
    struct = [r["primary"] is not None and (r["primary"]["pattern_coherence"] or 0) >= HEUR["min_coherence"]
              and (r["primary"]["spiral_offset_deg"] or 0) * sign >= HEUR["min_spiral_offset_deg"] and not r["primary"]["elongated"]
              for r in per_image]
    circ_ok = [((p["apparent_circulation"]["tangential_px_per_h"] or 0) * sign > 0) and p["flow_quality"]["reliable"] for p in pairs]
    rot = {"spiral_structure_in_images": f"{sum(struct)}/{n}",
           "cyclonic_cloud_motion_in_pairs": f"{sum(circ_ok)}/{len(pairs)}" if pairs else "n/a (single image)",
           "possible_rotating_pattern": bool(n >= 2 and sum(struct) >= max(2, math.ceil(n / 2)) and
                                             sum(circ_ok) >= max(1, math.ceil(len(pairs) / 2)))}
    rot["note"] = ("requires spiral structure of the correct sense in at least half the images AND cyclonic apparent "
                   "cloud motion in at least half the pairs; a round convective blob or a squall line does not qualify")
    # quality / consistency
    qmean = float(np.mean([q["score"] for q in qual]))
    flow_ok = float(np.mean([q["reliable"] for q in fq])) if fq else 1.0
    if n < 2:
        development, consistency = "single image: no temporal assessment possible", None
    elif n_ok < 2:
        development, consistency = "primary system not found in enough images", 0.0
    else:
        net = ups - downs
        if net >= 2:
            development = "predominantly strengthening convection / organisation" + (" (one indicator disagrees)" if downs else "")
        elif net <= -2:
            development = "predominantly weakening / dissipating cloud pattern" + (" (one indicator disagrees)" if ups else "")
        elif ups and downs:
            development = "mixed signals"
        else:
            development = "little change"
        consistency = round(abs(net) / len(indicators) * qmean * (0.5 + 0.5 * flow_ok), 2) if indicators else 0.0
    if n == 2:
        development += " (two images only: a change was observed, a trend is not established)"
    if not grid.calibrated:
        missing.append("calibrated brightness temperature (thresholds are relative)")
    if not grid.georeferenced:
        missing.append("georeferencing (distances, speeds and position reported in pixels only)")
    missing += ["surface wind / pressure observations at the system centre", "numerical-weather-prediction fields (sea "
                "temperature, vertical wind shear, humidity)", "trained cyclone classifier (Phase 4)"]
    rapid = any(abs(x["slope"]["slope_per_h"] or 0) > HEUR["rapid_org_per_h"] for x in indicators if x["name"].startswith("spiral")) or \
        any(abs(x["slope"]["rel_pct_per_h"] or 0) > HEUR["rapid_area_pct_per_h"] for x in indicators if x["unit"] != "index")
    nxt = None
    if n >= 2:
        base = float(np.clip(np.median(np.diff(hours)), 0.5, 3.0))
        if rapid:
            base = max(0.25, base / 2)
        t_last = dt.datetime.strptime(frames[-1].time, "%Y-%m-%dT%H:%M:%SZ") + dt.timedelta(hours=base)
        nxt = {"time_utc": t_last.strftime("%Y-%m-%dT%H:%M:%SZ"), "interval_h": round(base, 2),
               "basis": "median interval between images" + (", halved because change is rapid" if rapid else ""),
               "note": "monitoring heuristic; use your source's actual repeat cycle"}
    warnings = []
    for fr in frames:
        for nt in fr.notes:
            if nt.startswith(("ANNOTATED IMAGE", "PSEUDOCOLOUR IMAGE")):
                warnings.append(f"{fr.name}: {nt}")
    for i, q in enumerate(qual):
        if q["score"] < HEUR["low_quality"]:
            warnings.append(f"{frames[i].name}: low image quality ({'; '.join(q['issues'][:2])}); treat its values with caution")
    for i, (a, q) in enumerate(zip(assoc, fq)):
        if "uncertain" in assoc[i + 1] if i + 1 < n else False:
            warnings.append(f"{frames[i + 1].name}: the primary system could not be followed reliably from the previous image")
        if not q["reliable"]:
            warnings.append(f"motion between {frames[i].name} and {frames[i + 1].name} is unreliable: {q['reason']}")
    for p in pairs:
        if p["whole_field_shift_large"]:
            warnings.append(f"whole image content shifted by {p['whole_field_shift_px']} px between frames: this is either "
                            "real system motion or mis-registration; verify the georeferencing")
    if grid.georeferenced is False:
        warnings.append("images were assumed to cover the same area (not verified)")
    findings = []
    for i, r in enumerate(per_image):
        p = r["primary"]
        if p is None:
            findings.append(f"{r['time_utc']}: no organised convective cluster above the threshold")
            continue
        size = f"{p['area_km2']:,.0f} km2" if p["area_km2"] is not None else f"{p['area_px']} px"
        ch = ""
        if i > 0 and per_image[i - 1]["primary"]:
            a0 = per_image[i - 1]["primary"]["area_px"]
            ch = f" ({100 * (p['area_px'] / a0 - 1):+.0f}% vs previous)"
        shape = "elongated / linear system" if p["elongated"] else "compact system"
        findings.append(f"{r['time_utc']}: primary convective cluster {size}{ch}, {shape}; spiral coherence "
                        f"{p['pattern_coherence']}, {p['spiral_sense']}; symmetry {p['symmetry']}"
                        + ("; eye-like feature candidate" if p["eye_like_candidate"]["candidate"] else ""))
    progress("rendering overlays", 0.9)
    t0 = time.time()
    artifacts = render(out_dir, frames, segs, primary, feats, flows, grid) if out_dir else []
    timings["render_s"] = round(time.time() - t0, 2)
    timings["total_s"] = round(time.time() - t_start, 2)
    progress("done", 1.0)
    invalid = [f"{fr.name}: colour-enhanced (pseudocolour) image - luminance does not represent cloud-top temperature"
               for fr in frames if any(n.startswith("PSEUDOCOLOUR IMAGE") for n in fr.notes)]
    if invalid:                                   # do not present structure indicators that cannot be valid
        development = "not assessed: input is not suitable (see warning at the top)"
        rot = dict(rot, possible_rotating_pattern=False)
        consistency = None
        findings = ["Structure indicators are NOT valid for this input and are withheld from interpretation: " + "; ".join(invalid)]
    return {
        "statement": STATEMENT, "method": "classical image analysis (no trained model)",
        "model_status": {"classifier": "not trained", "temporal_fusion": "not trained",
                         "note": "Phase 4/5 need labelled INSAT imagery; no cyclone category is assigned here."},
        "data_class": "uploaded_user_data", "n_images": n, "mode": {1: "single", 2: "comparison", 3: "temporal"}.get(n, "advanced"),
        "grid": {"width": grid.w, "height": grid.h, "georeferenced": grid.georeferenced,
                 "bounds": list(grid.bounds) if grid.bounds else None,
                 "km_per_px": [_f(v, 2) for v in grid.km_per_px] if grid.km_per_px else None,
                 "calibrated": grid.calibrated, "cloudiness_basis": grid.basis, "notes": grid.notes + [hemi_note]},
        "thresholds": {k: (round(v, 3) if isinstance(v, float) else v) for k, v in thr.items()},
        "per_image": per_image, "pairs": pairs, "series": {k: [_f(v, 4) for v in series[k]] for k in series},
        "hours": [_f(h, 3) for h in hours], "trends": tr, "indicators": indicators, "movement": movement,
        "rotation_evidence": rot, "development": development, "evidence_consistency": consistency,
        "evidence_consistency_note": "share of indicators in agreement x image quality; NOT a probability or a validated accuracy",
        "findings": findings, "input_invalid": invalid, "missing_evidence": missing, "warnings": warnings, "next_observation": nxt,
        "heuristics": HEUR, "timings": timings, "artifacts": artifacts,
        "limitations": ["Thresholds and indicator rules are engineering heuristics not yet validated on real cyclone cases.",
                        "Apparent cloud motion is not wind; spiral/symmetry scores also respond to non-cyclonic round cloud masses.",
                        "Apparent circulation is measured from optical flow, which only sees motion perpendicular to cloud bands "
                        "(aperture problem): its sign and consistency are informative, its magnitude is not quantitative.",
                        "Results depend on the images' calibration, resolution and time spacing."]}


# ----------------------------------------------------------------------------------------------- rendering
def _rgba(shape):
    return np.zeros((*shape, 4), np.uint8)


def _save(path, img):
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("png encode failed")
    Path(path).write_bytes(buf.tobytes())


def render(out_dir, frames, segs, primary, feats, flows, grid):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    names = []
    n = len(frames)
    for i in range(n):
        base = (np.clip(frames[i].c, 0, 1) * 255).astype(np.uint8)
        _save(out / f"base_{i}.png", base)
        names.append(f"base_{i}.png")
        mask = _rgba(base.shape)                              # BGRA
        mask[segs[i]["cloud"]] = (255, 200, 90, 60)
        mask[segs[i]["conv"]] = (40, 140, 255, 110)
        mask[segs[i]["deep"]] = (30, 30, 230, 160)
        if primary[i] is not None:
            m = (segs[i]["labels"] == primary[i]["label"]).astype(np.uint8)
            cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            cv2.drawContours(mask, cnts, -1, (0, 255, 255, 255), 1)
        _save(out / f"mask_{i}.png", mask)
        names.append(f"mask_{i}.png")
        marks = _rgba(base.shape)
        fl = flows[min(i, n - 2)] if n > 1 else None
        if fl is not None:
            for y in range(10, grid.h - 5, 18):
                for x in range(10, grid.w - 5, 18):
                    if segs[min(i, n - 1)]["cloud"][y, x]:
                        dx, dy = fl[y, x]
                        if math.hypot(dx, dy) > 0.6:
                            cv2.arrowedLine(marks, (x, y), (int(round(x + dx * 2)), int(round(y + dy * 2))), (255, 255, 255, 235), 1, tipLength=0.35)
        if feats[i] is not None:
            cx, cy = int(round(feats[i]["cx"])), int(round(feats[i]["cy"]))
            cv2.drawMarker(marks, (cx, cy), (0, 255, 0, 255), cv2.MARKER_CROSS, 14, 2)
            cv2.circle(marks, (cx, cy), int(feats[i]["R"]), (0, 255, 0, 120), 1)
        _save(out / f"marks_{i}.png", marks)
        names.append(f"marks_{i}.png")
        if i > 0:
            d = frames[i].c - frames[i - 1].c
            ch = _rgba(base.shape)
            a = (np.clip((np.abs(d) - 0.05) / 0.25, 0, 1) * 220).astype(np.uint8)
            ch[..., 3] = a
            ch[..., 2] = np.where(d > 0, 255, 40)             # red = brighter / more cloud
            ch[..., 0] = np.where(d > 0, 40, 255)             # blue = dimmer / less cloud
            ch[..., 1] = 40
            _save(out / f"change_{i}.png", ch)
            names.append(f"change_{i}.png")
    return names
