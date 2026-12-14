"""Phase 3 engine tests against SYNTHETIC fields with known ground truth (never presented as satellite data)."""
import json
import math
import time

import numpy as np
import pytest
import tifffile

from backend.imaging import analysis, features as F, motion as M, prep, segment
from tests import synth_sat as S

BOUNDS = {"lat_min": 5.0, "lat_max": 25.0, "lon_min": 80.0, "lon_max": 100.0}
BG = S.smooth_noise(256, 1)
THR = {"cloud": 0.30, "conv": 0.5, "deep": 0.7}


def make_items(tmp, frames, georef=True, hours=None, channel="IR1", start=8, bounds=None):
    items = []
    for i, c in enumerate(frames):
        p = tmp / f"f{i}.png"
        p.write_bytes(S.to_png_bytes(c))
        h = (hours[i] if hours else start + i)
        meta = {"timestamp_utc": f"2026-11-20T{int(h):02d}:{int(round((h % 1) * 60)):02d}:00Z", "channel": channel,
                "channel_class": "thermal_ir", **((bounds or BOUNDS) if georef else {})}
        items.append({"id": f"{i:016x}", "name": f"f{i}.png", "path": str(p), "meta": meta})
    return items


def seq(n=4, d=(8, -4), amp=(0.18, 0.48), kappa=-1.5, rot=0.0, centre=(110, 130), bg_moves=True, size=256, **kw):
    out = []
    BG = globals()["BG"] if size == 256 else S.smooth_noise(size, 1, sigma=28)
    for i in range(n):
        a = amp[0] + (amp[1] - amp[0]) * i / max(1, n - 1)
        cx, cy = centre[0] + d[0] * i, centre[1] + d[1] * i
        bg = S.translate(BG, d[0] * i, d[1] * i) if bg_moves else BG
        out.append(S.vortex(size=size, centre=(cx, cy), kappa=kappa, arm_amp=a, phase=-rot * i, bg=bg, **kw))   # rot > 0 = pattern turns counter-clockwise (rad/frame)
    return out


def segmented(c):
    grid = prep.Grid(256, 256, False, None, None)
    sg = segment.segment(c, np.ones(c.shape, bool), THR, grid)
    cl = sg["clusters"][0]
    cx, cy, info = F.find_centre(c, cl, THR["cloud"])
    return cl, cx, cy, info


# ---------------------------------------------------------------- centre, handedness, controls
@pytest.mark.parametrize("kappa,sign", [(-1.5, +1), (1.5, -1)])
def test_centre_and_spiral_handedness(kappa, sign):
    c = S.vortex(centre=(140, 110), kappa=kappa, bg=BG)
    cl, cx, cy, info = segmented(c)
    assert math.hypot(cx - 140, cy - 110) < 3
    f = F.circulation_features(c, cx, cy, info["analysis_radius_px"], "N")
    assert f["coherence"] > 0.5 and sign * f["offset_deg"] > 8
    assert ("cyclonic" in f["spiral_sense"] and "anti" not in f["spiral_sense"]) == (sign > 0)


def test_hemisphere_flips_cyclonic_sense():
    c = S.vortex(centre=(128, 128), kappa=1.5, bg=BG)               # clockwise-inward spiral
    cl, cx, cy, info = segmented(c)
    assert "anti-cyclonic" in F.circulation_features(c, cx, cy, info["analysis_radius_px"], "N")["spiral_sense"]
    s = F.circulation_features(c, cx, cy, info["analysis_radius_px"], "S")["spiral_sense"]
    assert "cyclonic" in s and "anti" not in s


def test_ring_like_pattern_is_concentric_not_spiral():
    c = S.vortex(centre=(128, 128), kappa=-9.0, bg=BG)
    cl, cx, cy, info = segmented(c)
    f = F.circulation_features(c, cx, cy, info["analysis_radius_px"])
    assert abs(f["offset_deg"]) < 12 and f["coherence"] > 0.8


def test_squall_line_is_elongated():
    cl, *_ = segmented(S.squall_line(bg=BG))
    assert cl["eccentricity"] >= analysis.HEUR["elongated_ecc"]


def test_symmetry_orders_ring_above_noise():
    ring = S.vortex(centre=(128, 128), kappa=-9.0, bg=0.0, arm_amp=0.0, core_amp=0.7, core_r=35)
    noise = np.clip(S.smooth_noise(256, 3, amp=1.0), 0, 1)
    assert F.symmetry(ring, 128, 128, 60) > 0.9 > F.symmetry(noise, 128, 128, 60)


def test_eye_candidate_only_with_clear_centre_and_closed_ring():
    ys, xs = np.mgrid[0:256, 0:256]
    r = np.hypot(xs - 128, ys - 128)
    eye = np.clip(0.9 * np.exp(-((r - 22) / 10) ** 2) + 0.2, 0, 1).astype(np.float32)        # ring with clear centre
    blob = np.clip(0.9 * np.exp(-(r / 30) ** 2), 0, 1).astype(np.float32)
    assert F.eye_candidate(eye, 128, 128, 100, 0.5)["candidate"] is True
    assert F.eye_candidate(blob, 128, 128, 100, 0.5)["candidate"] is False


# ---------------------------------------------------------------- motion
def test_motion_pixels_when_not_georeferenced(tmp_path):
    r = analysis.run(make_items(tmp_path, seq(d=(6, -3)), georef=False))
    m = r["movement"]
    assert m["unit"] == "px/h" and abs(m["mean_speed"] - math.hypot(6, 3)) / math.hypot(6, 3) < 0.12
    assert abs(((m["mean_bearing_deg"] - math.degrees(math.atan2(6, 3)) + 180) % 360) - 180) < 6
    assert r["grid"]["km_per_px"] is None and any("pixels" in w for w in r["grid"]["notes"])


def test_motion_kmh_when_georeferenced(tmp_path):
    r = analysis.run(make_items(tmp_path, seq(d=(8, -4))))
    kx, ky = r["grid"]["km_per_px"]
    truth = math.hypot(8 * kx, 4 * ky)
    assert r["movement"]["unit"] == "km/h" and abs(r["movement"]["mean_speed"] - truth) / truth < 0.12
    assert r["movement"]["direction"] in ("ENE", "NE")
    assert r["movement"]["bearing_spread_deg"] < 6


def test_speed_scales_with_time_gap(tmp_path):
    a = analysis.run(make_items(tmp_path, seq(n=2, d=(6, 0)), hours=[8, 9]))["movement"]["mean_speed"]
    b = analysis.run(make_items(tmp_path, seq(n=2, d=(6, 0)), hours=[8, 8.5]))["movement"]["mean_speed"]
    assert b == pytest.approx(2 * a, rel=0.05)


def test_unrelated_images_flag_unreliable_motion(tmp_path):
    f = [S.vortex(centre=(80, 80), bg=S.smooth_noise(256, 11)), S.vortex(centre=(190, 190), kappa=1.5, bg=S.smooth_noise(256, 12))]
    r = analysis.run(make_items(tmp_path, f))
    assert r["pairs"][0]["flow_quality"]["reliable"] is False
    assert any("unreliable" in w for w in r["warnings"])


def test_whole_field_shift_diagnostic_flags_large_offsets(tmp_path):
    f = [S.vortex(centre=(100, 128), bg=BG), S.vortex(centre=(150, 128), bg=S.translate(BG, 50, 0))]
    r = analysis.run(make_items(tmp_path, f))
    assert r["pairs"][0]["whole_field_shift_large"] is True and any("mis-registration" in w for w in r["warnings"])


# ---------------------------------------------------------------- trends and assessment
def test_growing_system_is_expanding(tmp_path):
    r = analysis.run(make_items(tmp_path, seq(amp=(0.15, 0.5))))
    ind = {i["name"]: i for i in r["indicators"]}
    assert ind["convective cloud area"]["state"] == "expanding" and ind["convective cloud area"]["slope"]["significant"]
    assert "strengthening" in r["development"]
    assert r["series"]["area"] == sorted(r["series"]["area"])


def test_decaying_system_is_contracting(tmp_path):
    r = analysis.run(make_items(tmp_path, seq(amp=(0.5, 0.15))))
    ind = {i["name"]: i for i in r["indicators"]}
    assert ind["convective cloud area"]["state"] == "contracting"
    assert "weakening" in r["development"]


def test_two_images_never_claim_a_trend(tmp_path):
    r = analysis.run(make_items(tmp_path, seq(n=2)))
    assert "trend is not established" in r["development"] and r["mode"] == "comparison"
    assert all(not i["slope"]["significant"] for i in r["indicators"])


def test_steady_system_shows_little_change(tmp_path):
    r = analysis.run(make_items(tmp_path, seq(amp=(0.4, 0.4))))
    assert r["development"].startswith("little change") or "mixed" in r["development"]
    assert not any(i["state"] in ("expanding", "contracting") for i in r["indicators"] if i["name"] == "convective cloud area")


def test_trend_function_slope_se_and_significance():
    t = [0, 1, 2, 3, 4]
    clean = analysis.trend([10, 20, 30, 40, 50], t)
    assert clean["slope_per_h"] == pytest.approx(10) and clean["significant"] and clean["rel_pct_per_h"] == pytest.approx(33.3, abs=0.1)
    noisy = analysis.trend([10, 40, 5, 45, 12], t)
    assert not noisy["significant"]
    assert analysis.trend([1.0], [0])["slope_per_h"] is None
    assert analysis.trend([1, 2, 3], [0, 1, 2])["significant"] is False        # n < 4 never 'significant'


def test_rotating_pattern_requires_structure_and_cyclonic_motion(tmp_path):
    ccw = analysis.run(make_items(tmp_path, seq(amp=(0.4, 0.4), rot=+0.15, d=(0, 0), bg_moves=False)))["rotation_evidence"]
    cw = analysis.run(make_items(tmp_path, seq(amp=(0.4, 0.4), rot=-0.15, d=(0, 0), bg_moves=False)))["rotation_evidence"]
    still = analysis.run(make_items(tmp_path, seq(amp=(0.4, 0.4), rot=0.0, d=(0, 0), bg_moves=False)))["rotation_evidence"]
    assert ccw["possible_rotating_pattern"] is True
    assert cw["possible_rotating_pattern"] is False                         # spiral present but rotating the wrong way
    assert still["possible_rotating_pattern"] is False                      # spiral present but no rotation


def test_apparent_circulation_sign_and_scaling_follow_the_true_rotation(tmp_path):
    def tang(rot):
        r = analysis.run(make_items(tmp_path, seq(amp=(0.4, 0.4), rot=rot, d=(0, 0), bg_moves=False)))
        return float(np.mean([p["apparent_circulation"]["tangential_px_per_h"] for p in r["pairs"]]))
    a, b, c = tang(+0.15), tang(+0.30), tang(-0.15)
    assert a > 0 > c                                                        # CCW positive, CW negative
    assert b / a == pytest.approx(2.0, rel=0.2) and c == pytest.approx(-a, rel=0.1)
    assert abs(tang(0.0)) < 0.02


def test_false_positive_guards_blob_squall_noise(tmp_path):
    blob = [S.vortex(centre=(110 + 8 * i, 128), kappa=-9, arm_amp=0.0, core_amp=0.6, core_r=35, bg=S.translate(BG, 8 * i, 0)) for i in range(4)]
    squall = [S.squall_line(centre=(110 + 8 * i, 128), bg=S.translate(BG, 8 * i, 0)) for i in range(4)]
    noise = [np.clip(S.smooth_noise(256, 40 + i, amp=1.0), 0, 1) for i in range(4)]
    for frames in (blob, squall, noise):
        r = analysis.run(make_items(tmp_path, frames))
        assert r["rotation_evidence"]["possible_rotating_pattern"] is False
    assert all(p["primary"]["elongated"] for p in analysis.run(make_items(tmp_path, squall))["per_image"] if p["primary"])


def test_next_observation_follows_interval_and_rapid_change(tmp_path):
    r = analysis.run(make_items(tmp_path, seq(amp=(0.4, 0.4)), hours=[8, 9, 10, 11]))
    assert r["next_observation"]["interval_h"] == 1.0 and r["next_observation"]["time_utc"] == "2026-11-20T12:00:00Z"
    rapid = analysis.run(make_items(tmp_path, seq(amp=(0.12, 0.6)), hours=[8, 9, 10, 11]))
    assert rapid["next_observation"]["interval_h"] == 0.5


# ---------------------------------------------------------------- alignment, calibration, inputs
def test_georeferenced_alignment_puts_a_known_marker_on_the_same_pixel(tmp_path):
    def marker_img(b, lat, lon, size=200):
        c = np.zeros((size, size), np.float32)
        col = int((lon - b["lon_min"]) / (b["lon_max"] - b["lon_min"]) * size)
        row = int((b["lat_max"] - lat) / (b["lat_max"] - b["lat_min"]) * size)
        c[row - 3:row + 4, col - 3:col + 4] = 1.0
        return c
    bA = {"lat_min": 5.0, "lat_max": 25.0, "lon_min": 80.0, "lon_max": 100.0}
    bB = {"lat_min": 8.0, "lat_max": 28.0, "lon_min": 84.0, "lon_max": 104.0}
    items = make_items(tmp_path, [marker_img(bA, 15.0, 92.0), marker_img(bB, 15.0, 92.0)], bounds=None)
    items[0]["meta"].update(bA)
    items[1]["meta"].update(bB)
    frames, grid, _ = prep.build_frames(items)
    pos = [np.unravel_index(np.argmax(f.c), f.c.shape) for f in frames]
    assert grid.bounds == (8.0, 25.0, 84.0, 100.0)
    assert abs(pos[0][0] - pos[1][0]) <= 2 and abs(pos[0][1] - pos[1][1]) <= 2
    lat, lon = prep.px_to_latlon(grid, pos[0][1], pos[0][0])
    assert abs(lat - 15.0) < 0.4 and abs(lon - 92.0) < 0.4


def test_inputs_that_cannot_be_aligned_are_rejected(tmp_path):
    a, b = S.vortex(size=256, bg=BG), S.vortex(size=200, bg=S.smooth_noise(200, 2))
    with pytest.raises(ValueError, match="cannot be aligned"):
        prep.build_frames(make_items(tmp_path, [a, b], georef=False))
    items = make_items(tmp_path, [a, a], bounds=None)
    items[0]["meta"].update({"lat_min": 5, "lat_max": 10, "lon_min": 60, "lon_max": 70})
    items[1]["meta"].update({"lat_min": 20, "lat_max": 25, "lon_min": 90, "lon_max": 100})
    with pytest.raises(ValueError, match="common geographic area"):
        prep.build_frames(items)


def test_missing_or_disordered_times_rejected(tmp_path):
    items = make_items(tmp_path, seq(n=2))
    items[1]["meta"]["timestamp_utc"] = None
    with pytest.raises(ValueError, match="observation time"):
        analysis.run(items)
    items = make_items(tmp_path, seq(n=2), hours=[9, 8])
    with pytest.raises(ValueError, match="strictly increasing"):
        analysis.run(items)


def test_calibrated_brightness_temperature_uses_physical_thresholds(tmp_path):
    items = []
    for i in range(3):
        c = S.vortex(centre=(110 + 6 * i, 128), bg=S.translate(BG, 6 * i, 0))
        t = (300.0 - 110.0 * c).astype(np.float32)                              # Kelvin; cold core ~ 200 K
        p = tmp_path / f"bt{i}.tif"
        tifffile.imwrite(p, t)
        items.append({"id": f"{i:016x}", "name": p.name, "path": str(p),
                      "meta": {"timestamp_utc": f"2026-11-20T{8 + i:02d}:00:00Z", "channel": "IR1", "channel_class": "thermal_ir", **BOUNDS}})
    r = analysis.run(items)
    assert r["grid"]["calibrated"] is True and "K" in r["thresholds"]["kind"]
    mins = [p["primary"]["min_bt_k"] for p in r["per_image"]]
    assert all(190 < m < 235 for m in mins)
    assert not any("uncalibrated" in w for w in r["missing_evidence"])


def test_uncalibrated_quicklook_is_labelled(tmp_path):
    r = analysis.run(make_items(tmp_path, seq()))
    assert r["grid"]["calibrated"] is False and "relative" in r["thresholds"]["kind"]
    assert any("calibrated brightness temperature" in m for m in r["missing_evidence"])


def test_single_image_gives_features_but_no_temporal_claims(tmp_path):
    r = analysis.run(make_items(tmp_path, seq(n=1)))
    assert r["mode"] == "single" and r["pairs"] == [] and r["movement"] is None and r["next_observation"] is None
    assert "single image" in r["development"] and r["per_image"][0]["primary"] is not None


def test_noisy_image_gets_low_quality_and_warning(tmp_path):
    clean = S.vortex(centre=(128, 128), bg=BG)
    noisy = np.clip(clean + np.random.default_rng(0).normal(0, 0.35, clean.shape), 0, 1).astype(np.float32)
    r = analysis.run(make_items(tmp_path, [clean, noisy]))
    q = [p["quality"]["score"] for p in r["per_image"]]
    assert q[1] < q[0] and q[1] < analysis.HEUR["low_quality"]
    assert any("low image quality" in w for w in r["warnings"])


def test_no_cloud_image_does_not_crash(tmp_path):
    r = analysis.run(make_items(tmp_path, [np.full((256, 256), 0.05, np.float32), np.full((256, 256), 0.06, np.float32)]))
    assert r["per_image"][0]["primary"] is None and "not found" in r["development"]


# ---------------------------------------------------------------- output integrity
def test_result_is_strict_json_with_honesty_fields(tmp_path):
    r = analysis.run(make_items(tmp_path, seq()), out_dir=tmp_path / "out")
    json.dumps(r, allow_nan=False)                                            # no NaN / Infinity anywhere
    assert "NOT confirmation" in r["statement"] and r["model_status"]["classifier"] == "not trained"
    assert r["data_class"] == "uploaded_user_data" and r["limitations"] and r["missing_evidence"]
    assert 0 <= r["evidence_consistency"] <= 1 and "NOT a probability" in r["evidence_consistency_note"]
    def keys(o):
        if isinstance(o, dict):
            for k, v in o.items():
                yield str(k).lower()
                yield from keys(v)
        elif isinstance(o, list):
            for v in o:
                yield from keys(v)
    assert not {k for k in keys(r) if any(w in k for w in ("category", "landfall", "forecast", "classification", "probability"))}


def test_artifacts_written_with_matching_shapes(tmp_path):
    import cv2
    r = analysis.run(make_items(tmp_path, seq()), out_dir=tmp_path / "out")
    names = set(r["artifacts"])
    assert {f"{k}_{i}.png" for k in ("base", "mask", "marks") for i in range(4)} <= names
    assert {f"change_{i}.png" for i in (1, 2, 3)} <= names and "change_0.png" not in names
    base = cv2.imread(str(tmp_path / "out" / "base_0.png"), cv2.IMREAD_UNCHANGED)
    mask = cv2.imread(str(tmp_path / "out" / "mask_0.png"), cv2.IMREAD_UNCHANGED)
    assert base.shape == (256, 256) and mask.shape == (256, 256, 4) and mask[..., 3].max() > 0


def test_progress_is_monotonic_and_completes(tmp_path):
    log = []
    analysis.run(make_items(tmp_path, seq()), progress=lambda s, f: log.append(f))
    assert log == sorted(log) and log[-1] == 1.0 and len(log) >= 5


def test_four_images_at_512px_are_fast(tmp_path):
    t0 = time.time()
    r = analysis.run(make_items(tmp_path, seq(size=512, centre=(220, 260), d=(14, -8), extent=140, core_r=44)))
    assert time.time() - t0 < 20 and r["timings"]["total_s"] < 20 and r["grid"]["width"] == 512
