"""PDF export of a cyclone assessment (reportlab). Mirrors the on-screen report, with the same labelling."""
import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

SS = getSampleStyleSheet()
SMALL = SS["BodyText"].clone("small", fontSize=8, leading=10)


def _tbl(rows, widths=None, head=True):
    t = Table([[Paragraph(str(c), SMALL) for c in r] for r in rows], colWidths=widths, repeatRows=1 if head else 0)
    st = [("GRID", (0, 0), (-1, -1), 0.25, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP")]
    if head:
        st.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e6edf3")))
    t.setStyle(TableStyle(st))
    return t


def _f(v, nd=1, unit=""):
    return "n/a" if v is None else f"{v:.{nd}f}{unit}" if isinstance(v, (int, float)) else str(v)


def build(a):
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
                            title=f"VayuDrishti assessment - {a['name']}")
    h2, body = SS["Heading2"], SS["BodyText"]
    o, f, im = a["official_record"], a["forecast"], a.get("image") or {}
    el = [Paragraph(f"VayuDrishti - Cyclone Assessment: {a['name']}", SS["Title"]),
          Paragraph("<b>Decision support only. NOT an official warning.</b> Official IMD / RSMC New Delhi and State/District "
                    "Disaster Management Authority instructions always take precedence. Data class: " + a["data_class"], body),
          Paragraph(f"As of: {a['as_of']} (UTC). Forecast issued from data available at that time only.", body)]
    el += [Paragraph("A. Overview and official record", h2),
           _tbl([["Item", "Value", "Source"],
                 ["Storm", f"{a['name']} ({a['storm_id']})", "IBTrACS"],
                 ["Official position / time", f"{o['lat']}N {o['lon']}E at {o['time']}", o["source"]],
                 ["Official wind", _f(o["wind_kt"], 0, " kt"), o["source"]],
                 ["Category by wind (IMD scale)", o["category_by_wind"] or "n/a", "derived from the official wind"],
                 ["Movement", f"{a['tracking'].get('direction')} at {_f(a['tracking'].get('speed_kmh'), 0, ' km/h')}", "from the track history"],
                 ["Trend", a["detection"].get("trend", "n/a"), "rule-based on the track history"]],
                [45 * mm, 80 * mm, 55 * mm])]
    if im:
        el += [Paragraph("B. Satellite image analysis (uploaded image)", h2),
               _tbl([["Item", "Value"],
                     ["Image time", im.get("time_utc") or "unknown"], ["Pattern centre (lat, lon)", str(im.get("centre_latlon") or "n/a")],
                     ["Image quality", im.get("quality")], ["Input suitable for structure analysis", "NO - " + "; ".join(im["input_invalid"]) if im.get("input_invalid") else "yes"],
                     ["Source-provided reference (typed by user)", str(im.get("source_reference") or "none")]],
                    [60 * mm, 120 * mm]),
               Paragraph("Image-derived structure indicators are heuristic and unvalidated; they do not set the intensity above.", SMALL)]
    el += [Paragraph("C. Forecast (EXPERIMENTAL statistical model)", h2), Paragraph(f["forecast_class"] + ". Model: " + f["model"], SMALL),
           _tbl([["Lead", "Position", "Wind kt (p10-p90)", "Cone radius", "Category"]] +
                [[f"+{s['lead_h']} h", f"{s['lat']:.2f}N {s['lon']:.2f}E", f"{s['wind_kt']} ({s['wind_p10']}-{s['wind_p90']})",
                  f"{s['cone_radius_km']} km", s["category"] or "not validated at this lead"] for s in f["steps"]],
                [20 * mm, 40 * mm, 40 * mm, 30 * mm, 50 * mm])]
    lf = a["landfall"]
    el += [Paragraph("D. Landfall (proxy estimate)", h2),
           Paragraph(f"Probability of an ensemble member within 100 km of a coastal district within 48 h: {_f(lf.get('p_landfall_within_48h'), 2)}. "
                     f"Region: {lf.get('region', 'n/a')}, {lf.get('state', '')}. Window (h): {lf.get('window_h', 'n/a')}. {lf.get('method', '')} "
                     "This is not a landfall forecast.", body),
           Paragraph("E. District risk", h2),
           _tbl([["District", "State", "Risk", "Score", "ETA h", "Footprint prob.", "Why"]] +
                [[d["district"], d["state"], d["risk_class"], d["score"], d["eta_hours"], d["probability"],
                  "; ".join(f"{k} {v}" for k, v in (d.get("breakdown") or {}).items())[:90]] for d in a["districts"][:12]],
                [28 * mm, 24 * mm, 18 * mm, 13 * mm, 13 * mm, 20 * mm, 64 * mm]),
           Paragraph("F. Alert drafts (NOT sent, NOT stored)", h2), Paragraph(a["alert_policy"], SMALL)]
    if a["alert_drafts"]:
        el.append(_tbl([["District", "Draft level", "ETA h", "Population (total)", "Suggested preparedness actions"]] +
                       [[d["district"], d["level"], d["eta_hours"], f"{d['population']:,}", "; ".join(d["actions"][:2])] for d in a["alert_drafts"][:10]],
                       [30 * mm, 28 * mm, 14 * mm, 28 * mm, 80 * mm]))
    else:
        el.append(Paragraph("No district meets the alert rules at this time.", body))
    el += [Paragraph("G. Limitations", h2)] + [Paragraph("- " + x, SMALL) for x in a["limitations"]]
    doc.build(el)
    return buf.getvalue()
