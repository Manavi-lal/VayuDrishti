"""VayuDrishti dashboard.   Run from the project root:   streamlit run app/streamlit_app.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import plotly.graph_objects as go
import streamlit as st

from src.ingest.storms import replay_storm
from src.pipeline import run, train_model
from src.risk.district import DISTRICTS
import pandas as pd

st.set_page_config(page_title="VayuDrishti", layout="wide")
st.title("VayuDrishti - Cyclone Early Warning")


@st.cache_resource
def get_model():
    return train_model()


model, source = get_model()
storm = replay_storm()
st.caption(f"Training data: {source}  |  Replay storm: demo (synthetic) - swap in a real IBTrACS storm")

now = st.sidebar.slider("Replay: current fix (6-hourly)", 3, len(storm) - 9, 10)
res = run(model, storm.iloc[: now + 1])
obs = storm.iloc[: now + 1]
dist = pd.read_csv(DISTRICTS)

fig = go.Figure()
for i in range(res["ens_lat"].shape[0]):  # ensemble spread = uncertainty
    fig.add_trace(go.Scattermapbox(lat=np.r_[obs.lat.iloc[-1], res["ens_lat"][i]],
                                   lon=np.r_[obs.lon.iloc[-1], res["ens_lon"][i]],
                                   mode="lines", line=dict(width=1, color="rgba(255,120,0,0.18)"),
                                   hoverinfo="skip", showlegend=False))
fig.add_trace(go.Scattermapbox(lat=obs.lat, lon=obs.lon, mode="lines+markers",
                               name="Observed", line=dict(width=3, color="royalblue")))
fig.add_trace(go.Scattermapbox(lat=np.r_[obs.lat.iloc[-1], res["median_lat"]],
                               lon=np.r_[obs.lon.iloc[-1], res["median_lon"]],
                               mode="lines+markers", name="Predicted (median)",
                               line=dict(width=3, color="red")))
colors = {"EXTREME": "darkred", "HIGH": "red", "MODERATE": "orange", "LOW": "green"}
r = res["risk"].merge(dist[["district", "lat", "lon"]], on="district")
fig.add_trace(go.Scattermapbox(lat=r.lat, lon=r.lon, mode="markers+text", text=r.district,
                               marker=dict(size=12, color=[colors[l] for l in r.level]),
                               name="Districts", textposition="top right"))
fig.update_layout(mapbox_style="open-street-map", mapbox_zoom=4.5,
                  mapbox_center=dict(lat=obs.lat.iloc[-1] + 3, lon=obs.lon.iloc[-1]),
                  height=620, margin=dict(l=0, r=0, t=0, b=0))

c1, c2 = st.columns([3, 2])
c1.plotly_chart(fig, use_container_width=True)
c1.metric("Forecast + risk runtime", f"{res['runtime_s']:.2f} s")
with c2:
    st.subheader("District risk")
    st.dataframe(r[["district", "level", "impact_score", "probability", "eta_hours", "wind_kt"]],
                 hide_index=True, use_container_width=True)
    top = r[r.impact_score > 0].head(3)
    for _, row in top.iterrows():
        with st.expander(f"{row.district} - {row.level} (ETA {row.eta_hours:.0f} h)", expanded=True):
            for a in row.actions:
                st.write("-", a)
