"""Phase 2 tests: multi-image upload, metadata provenance, validation. All images are SYNTHETIC test
fixtures generated here (never presented as real satellite data)."""
import io
import struct

import numpy as np
import pytest
import tifffile
from PIL import Image

from backend.imaging import decode, metadata, session


# ---------------- fixtures -------------------------------------------------------------------------
def png(w=64, h=48, mode="L", seed=0):
    rng = np.random.default_rng(seed)
    a = rng.integers(0, 255, (h, w) if mode == "L" else (h, w, 3), dtype=np.uint8)
    b = io.BytesIO()
    Image.fromarray(a).save(b, "PNG")
    return b.getvalue()


def jpg(w=64, h=48, seed=0):
    rng = np.random.default_rng(seed)
    b = io.BytesIO()
    Image.fromarray(rng.integers(0, 255, (h, w), dtype=np.uint8)).save(b, "JPEG")
    return b.getvalue()


def geotiff(lat_max=25.0, lon_min=80.0, deg=0.5, w=40, h=30, epsg=4326, seed=0, dtype=np.float32, gdal_meta=None):
    rng = np.random.default_rng(seed)
    a = (rng.random((h, w)) * 300).astype(dtype)
    keys = [1, 1, 0, 3, 1024, 0, 1, 2, 1025, 0, 1, 1, 2048 if epsg == 4326 else 3072, 0, 1, epsg]
    extra = [(33550, "d", 3, (deg, deg, 0.0), True), (33922, "d", 6, (0, 0, 0, lon_min, lat_max, 0), True),
             (34735, "H", len(keys), tuple(keys), True)]
    if gdal_meta:
        extra.append((42112, "s", 0, gdal_meta, True))
    b = io.BytesIO()
    tifffile.imwrite(b, a, extratags=extra)
    return b.getvalue()


@pytest.fixture
def sid():
    from backend import db
    db.init_db()
    s = session.create("test", "t@example.org")
    yield s["id"]
    session.delete(s["id"])


# ---------------- decode / safety ------------------------------------------------------------------
def test_sniff_ignores_extension():
    assert decode.sniff(png()) == "png" and decode.sniff(jpg()) == "jpeg"
    assert decode.sniff(geotiff()) == "tiff"
    assert decode.sniff(b"MZ\x90\x00 not an image") == "unknown"


def test_rejects_garbage_empty_and_script():
    for blob in (b"", b"#!/bin/sh\nrm -rf /\n", b"<html><script>alert(1)</script>"):
        with pytest.raises(decode.ImageRejected):
            decode.decode(blob, "x.png")


def test_rejects_truncated_png():
    with pytest.raises(decode.ImageRejected, match="corrupt"):
        decode.decode(png(256, 256, "RGB")[:300], "x.png")


def test_decompression_bomb_guard(monkeypatch):
    monkeypatch.setattr(decode, "MAX_IMAGE_PIXELS", 10_000)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10_000)     # restored automatically after the test
    with pytest.raises(decode.ImageRejected, match="safety limit"):
        decode.decode(png(300, 300), "big.png")


def test_netcdf_hdf5_recognised_but_not_silently_accepted():
    with pytest.raises(decode.ImageRejected, match="cannot parse"):
        decode.decode(b"\x89HDF\r\n\x1a\n" + b"\0" * 100, "x.h5")
    with pytest.raises(decode.ImageRejected, match="cannot parse"):
        decode.decode(b"CDF\x01" + b"\0" * 100, "x.nc")


def test_thumbnail_is_png_and_bounded():
    info, arr, _ = decode.decode(geotiff(w=2000, h=1000), "g.tif")
    t = Image.open(io.BytesIO(decode.make_thumb(arr)))
    assert t.format == "PNG" and max(t.size) <= decode.THUMB_PX


# ---------------- metadata -------------------------------------------------------------------------
def test_insat_filename_parsed_with_source():
    f = metadata.from_filename("3RIMG_20NOV2026_0830_L1C_ASIA_MER_IR1.tif")
    assert f["timestamp_utc"] == "2026-11-20T08:30:00Z" and f["satellite"] == "INSAT-3DR"
    assert f["channel"] == "IR1" and f["sensor"] == "IMAGER"
    assert metadata.from_filename("3DIMG_25XXX2026_0830_IR1.tif").get("timestamp_utc") is None


def test_generic_timestamp_and_channel_from_name():
    f = metadata.from_filename("wv_20261120_0900.png")
    assert f["timestamp_utc"] == "2026-11-20T09:00:00Z" and f["channel"] == "WV"
    assert "timestamp_utc" not in metadata.from_filename("cyclone.png")


def test_geotiff_bounds_and_crs():
    info, _, geo = decode.decode(geotiff(lat_max=25, lon_min=80, deg=0.5, w=40, h=30), "g.tif")
    meta, src, _ = metadata.extract("g.tif", info, geo)
    assert (meta["lon_min"], meta["lon_max"], meta["lat_max"], meta["lat_min"]) == (80.0, 100.0, 25.0, 10.0)
    assert meta["crs"] == "EPSG:4326" and src["lat_min"] == "file"


def test_projected_crs_does_not_invent_bounds():
    info, _, geo = decode.decode(geotiff(epsg=32644), "g.tif")
    meta, _, notes = metadata.extract("g.tif", info, geo)
    assert meta["lat_min"] is None and any("projected CRS" in n for n in notes)


def test_gdal_metadata_requires_explicit_timezone():
    g = '<GDALMetadata><Item name="ACQUISITION_TIME">2026-11-20T08:00:00Z</Item></GDALMetadata>'
    info, _, geo = decode.decode(geotiff(gdal_meta=g), "g.tif")
    assert metadata.extract("g.tif", info, geo)[0]["timestamp_utc"] == "2026-11-20T08:00:00Z"
    g2 = '<GDALMetadata><Item name="ACQUISITION_TIME">2026-11-20 08:00:00</Item></GDALMetadata>'
    info, _, geo = decode.decode(geotiff(gdal_meta=g2), "g.tif")
    meta, _, notes = metadata.extract("g.tif", info, geo)
    assert meta["timestamp_utc"] is None and any("timezone" in n for n in notes)


def test_user_override_validation():
    assert metadata.clean_overrides({"timestamp_utc": "2026-11-20T13:30:00+05:30"})["timestamp_utc"] == "2026-11-20T08:00:00Z"
    for bad in ({"timestamp_utc": "2026-11-20 08:00"}, {"timestamp_utc": "2999-01-01T00:00:00Z"},
                {"lat_min": 95}, {"lat_min": 10, "lat_max": 5, "lon_min": 80, "lon_max": 90}, {"pwned": 1}):
        with pytest.raises(ValueError):
            metadata.clean_overrides(bad)


# ---------------- session + validation -------------------------------------------------------------
def up(sid, *files):
    return session.add_images(sid, list(files))


def test_four_geotiffs_ready(sid):
    files = [(f"3DIMG_20NOV2026_{h:02d}00_L1C_IR1.tif", geotiff(seed=h)) for h in (8, 9, 10, 11)]
    ok, bad = up(sid, *files)
    assert len(ok) == 4 and not bad
    s = session.get(sid)
    v = s["validation"]
    assert v["mode"] == "advanced" and v["verdict"] in ("READY", "READY_WITH_WARNINGS") and v["analysis_allowed"]
    assert all(p["comparable"] for p in v["pairs"]) and len(v["pairs"]) == 6
    ts = [next(i for i in s["images"] if i["id"] == x)["metadata"]["timestamp_utc"] for x in v["chronological_order"]]
    assert ts == sorted(ts)
    assert all(i["data_class"] == "uploaded_user_data" for i in s["images"])


def test_chronological_order_independent_of_upload_order(sid):
    up(sid, ("3DIMG_20NOV2026_1100_IR1.tif", geotiff(seed=1)), ("3DIMG_20NOV2026_0800_IR1.tif", geotiff(seed=2)),
       ("3DIMG_20NOV2026_0930_IR1.tif", geotiff(seed=3)))
    s = session.get(sid)
    names = {i["id"]: i["original_name"] for i in s["images"]}
    assert [names[x][-12:-8] for x in s["validation"]["chronological_order"]] == ["0800", "0930", "1100"]


def test_duplicate_and_garbage_rejected_others_kept(sid):
    a = geotiff(seed=1)
    ok, bad = up(sid, ("a.tif", a), ("b.tif", a), ("c.png", b"not an image"), ("d.tif", geotiff(seed=2)))
    assert len(ok) == 2 and len(bad) == 2
    assert any("duplicate" in b["reason"] for b in bad) and any("unrecognised" in b["reason"] for b in bad)


def test_extension_mismatch_noted_but_content_used(sid):
    ok, _ = up(sid, ("sneaky.tif", png()))
    img = session.get(sid)["images"][0]
    assert img["format"] == "png" and any("extension" in n for n in img["notes"])


def test_filename_traversal_sanitised(sid):
    up(sid, ("../../etc/passwd.png", png()))
    assert session.get(sid)["images"][0]["original_name"] == "passwd.png"
    assert session.safe_name("..\\..\\x\x00y.png") == "xy.png"


def test_session_limit_enforced(sid, monkeypatch):
    monkeypatch.setattr(session, "MAX_SESSION_IMAGES", 2)
    ok, bad = up(sid, ("a.png", png(seed=1)), ("b.png", png(seed=2)), ("c.png", png(seed=3)))
    assert len(ok) == 2 and "maximum" in bad[0]["reason"]


def test_missing_timestamps_need_input_then_user_fixes(sid):
    ok, _ = up(sid, ("a.png", png(seed=1)), ("b.png", png(seed=2)))
    v = session.get(sid)["validation"]
    assert v["verdict"] == "NEEDS_INPUT" and not v["analysis_allowed"]
    assert {i["code"] for i in v["issues"]} >= {"missing_timestamp", "missing_channel", "missing_bounds"}
    for k, (iid, t) in enumerate(zip(ok, ("2026-11-20T08:00:00Z", "2026-11-20T09:00:00Z"))):
        session.update_image(sid, iid, {"timestamp_utc": t, "channel": "IR1", "lat_min": 5, "lat_max": 25,
                                        "lon_min": 80, "lon_max": 100})
    s = session.get(sid)
    assert s["validation"]["verdict"] in ("READY", "READY_WITH_WARNINGS")
    assert s["images"][0]["metadata_sources"]["timestamp_utc"] == "user"


def test_unreferenced_png_never_silently_comparable(sid):
    ok, _ = up(sid, ("ir_20261120_0800.png", png(seed=1)), ("ir_20261120_0900.png", png(seed=2)))
    v = session.get(sid)["validation"]
    assert v["verdict"] == "NEEDS_INPUT"                      # channel + bounds missing, not assumed
    session.set_flags(sid, {"assume_same_area": True})
    pair = session.get(sid)["validation"]["pairs"][0]
    assert pair["level"] in ("user_asserted", "unverified") and any("ASSUMED" in r or "not verified" in r for r in pair["reasons"])


def test_different_channels_not_comparable(sid):
    up(sid, ("3DIMG_20NOV2026_0800_IR1.tif", geotiff(seed=1)), ("3DIMG_20NOV2026_0900_WV.tif", geotiff(seed=2)))
    v = session.get(sid)["validation"]
    assert v["verdict"] == "NOT_COMPARABLE" and not v["analysis_allowed"]
    assert any("different channel types" in r for p in v["pairs"] for r in p["reasons"])


def test_ir1_vs_ir2_warns_but_allowed(sid):
    up(sid, ("3DIMG_20NOV2026_0800_IR1.tif", geotiff(seed=1)), ("3DIMG_20NOV2026_0900_IR2.tif", geotiff(seed=2)))
    v = session.get(sid)["validation"]
    assert v["verdict"] == "READY_WITH_WARNINGS" and v["analysis_allowed"]


def test_non_overlapping_areas_not_comparable(sid):
    up(sid, ("3DIMG_20NOV2026_0800_IR1.tif", geotiff(lon_min=60, seed=1)),
       ("3DIMG_20NOV2026_0900_IR1.tif", geotiff(lon_min=95, seed=2)))
    v = session.get(sid)["validation"]
    assert v["verdict"] == "NOT_COMPARABLE" and any("overlap" in r for p in v["pairs"] for r in p["reasons"])


def test_outside_india_window_flagged(sid):
    up(sid, ("a.tif", geotiff(lat_max=-60, lon_min=-120, seed=1)))
    v = session.get(sid)["validation"]
    assert v["verdict"] == "NOT_USABLE" and any(i["code"] == "outside_scope" for i in v["issues"])


def test_same_time_same_channel_is_error(sid):
    up(sid, ("3DIMG_20NOV2026_0800_IR1.tif", geotiff(seed=1)), ("scan2_3DIMG_20NOV2026_0800_IR1.tif", geotiff(seed=2)))
    v = session.get(sid)["validation"]
    assert any(i["code"] == "duplicate_time" for i in v["issues"]) and not v["analysis_allowed"]


def test_large_gap_and_historic_warning(sid):
    up(sid, ("3DIMG_01NOV2026_0000_IR1.tif", geotiff(seed=1)), ("3DIMG_01NOV2026_1800_IR1.tif", geotiff(seed=2)))
    codes = {i["code"] for i in session.get(sid)["validation"]["issues"]}
    assert {"large_gap", "not_recent"} <= codes


def test_single_image_mode_is_explicit(sid):
    up(sid, ("a.tif", geotiff()))
    v = session.get(sid)["validation"]
    assert v["mode"] == "single_image" and v["verdict"] == "READY_SINGLE" and "no temporal" in v["message"]


def test_remove_image_revalidates(sid):
    ok, _ = up(sid, ("3DIMG_20NOV2026_0800_IR1.tif", geotiff(seed=1)), ("3DIMG_20NOV2026_0900_WV.tif", geotiff(seed=2)))
    assert session.get(sid)["validation"]["verdict"] == "NOT_COMPARABLE"
    session.remove_image(sid, ok[1])
    assert session.get(sid)["validation"]["verdict"] == "READY_SINGLE"


def test_bad_ids_are_not_found_not_path_traversal():
    for bad in ("../x", "zz", "0" * 31):
        with pytest.raises(KeyError):
            session.get(bad)


def test_8bit_quicklook_warned_as_uncalibrated(sid):
    up(sid, ("a.png", png()))
    assert any(i["code"] == "uncalibrated" for i in session.get(sid)["validation"]["issues"])


def test_future_timestamp_from_filename_is_error(sid):
    up(sid, ("3DIMG_01JAN2090_0800_IR1.tif", geotiff()))
    v = session.get(sid)["validation"]
    assert any(i["code"] == "future_time" for i in v["issues"]) and not v["analysis_allowed"]
