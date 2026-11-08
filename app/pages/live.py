import math
import time

import plotly.graph_objects as go
import streamlit as st
from common import COLORS, STATUS, ApiError, S, api_get, cached_get, fmt_age, plot_layout, rgba, show_api_error, to_df

from eg4mon import runtime
from eg4mon.model.lfp_soc_model import ModelParams
from eg4mon.runtime import RuntimeConfig

st.title(S.station_name)


DASH = S.dashboard()
ICON = DASH.get("battery_icon") or {}
RT = DASH.get("critical_runtime") or {}
RT_CFG = RuntimeConfig.from_dict(RT)
PLOT = DASH.get("power_plot") or {}
STALE_AFTER_S = float(DASH.get("stale_after_s", 600))


def battery_icon(soc_pct: float, sub: str = "") -> str:
    """Battery outline with a continuous fill, colored by the configured breakpoints."""
    pct = min(max(soc_pct, 0.0), 100.0)
    if pct < float(ICON.get("red_below", 25)):
        color, state = STATUS["critical"], "low"
    elif pct < float(ICON.get("yellow_below", 50)):
        color, state = STATUS["warning"], "medium"
    else:
        color, state = STATUS["good"], "good"
    # Plain divs, not SVG: st.html sanitizes with DOMPurify's html-only profile, which drops <svg>.
    outline = "rgba(128,128,128,0.75)"
    return f"""
<div style="display:flex;align-items:center;gap:18px;padding:8px 0">
  <div role="img" aria-label="Battery {pct:.0f}%, {state}" style="display:flex;align-items:center">
    <div style="width:170px;height:80px;box-sizing:border-box;border:5px solid {outline};
                border-radius:14px;padding:5px">
      <div style="width:{pct:.1f}%;height:100%;background:{color};border-radius:7px"></div>
    </div>
    <div style="width:9px;height:32px;background:{outline};border-radius:0 4px 4px 0"></div>
  </div>
  <div>
    <div style="font-size:3.2rem;font-weight:600;line-height:1">{pct:.0f}%</div>
    <div style="opacity:0.7;font-size:0.9rem;margin-top:4px">Model SOC{" · " + sub if sub else ""}</div>
  </div>
</div>"""


def runtime_section(col, soc: float):
    now = time.time()
    t1 = int(now // 300) * 300  # stable cache key for 5 min
    try:
        params = ModelParams.from_dict(cached_get("/model/params")["params"])
        rows = cached_get("/range", **{"from": t1 - int(RT.get("window_days", 7)) * 86400, "to": t1,
                                       "bucket": int(RT.get("bucket_s", 300))})["rows"]
    except ApiError as e:
        col.caption(f"Run time unavailable: {e}")
        return
    est = runtime.estimate(soc, rows, params, RT_CFG)
    reserve = f"{RT_CFG.reserve_soc * 100:.0f}%"
    col.metric(f"Battery time remaining (to {reserve})", runtime.fmt_hhmm(est.hours),
               help="Planning estimate: no sun, no grid, typical house load.")
    if est.hours is None:
        col.caption(f"Collecting load history ({est.samples}/{RT_CFG.min_samples})")


def tile(col, label, value, unit="", fmt="{:.0f}", help=None):
    col.metric(label, "-" if value is None else (fmt.format(value) + (f" {unit}" if unit else "")), help=help)


def flow(value: float | None, pos: str, neg: str, idle: float, idle_word: str = "idle") -> tuple[str, float | None]:
    """Direction word for the label, magnitude for the value (no signs on the dashboard)."""
    if value is None:
        return "", None
    if abs(value) < idle:
        return (f" ({idle_word})" if idle_word else ""), abs(value)
    return (f" ({pos})" if value > 0 else f" ({neg})"), abs(value)


def kw(w: float | None) -> float | None:
    return None if w is None else w / 1000


@st.fragment(run_every=int(S.dashboard_refresh_seconds))
def live():
    try:
        j = api_get("/latest")
    except ApiError as e:
        show_api_error(e)
        return
    r = j.get("reading")
    if not r:
        st.info("No readings yet. Is the collector running?")
        return

    age = j.get("age_s")
    col = j.get("collector") or {}
    stale = age is not None and age > STALE_AFTER_S
    hdr = st.columns([3, 2])
    hdr[0].caption(
        f"Last sample {fmt_age(age)} ago · source **{col.get('source', '?')}** · "
        f"refreshed {time.strftime('%H:%M:%S')}")
    if col.get("last_error"):
        hdr[1].warning(f"Source error: {col['last_error']}", icon=":material/error:")
    elif stale:
        hdr[1].warning("Data is stale", icon=":material/schedule:")

    bcol, rcol = st.columns(2, vertical_alignment="center")
    bcol.html(battery_icon(r["soc_model"] * 100, "DEGRADED (see Model diagnostics)" if j.get("degraded") else ""))
    runtime_section(rcol, r["soc_model"])

    now = time.time()
    try:
        rng = api_get("/range", **{"from": now - 6 * 3600, "to": now, "bucket": 60})
    except ApiError as e:
        show_api_error(e)
    else:
        df = to_df(rng["rows"])
        if not df.empty:
            st.plotly_chart(power_soc_figure(df), width="stretch", key="pw6h")

    tiles(r)


def tiles(r: dict):
    # Stored signs: battery + = charging, grid + = import. Shown as words, not signs.
    i_dir, i_abs = flow(r.get("i"), "charging", "discharging", idle=0.5)
    p_dir, p_abs = flow(kw(r.get("p")), "charging", "discharging", idle=0.05)
    g_dir, g_abs = flow(kw(r.get("grid_w")), "import", "export", idle=0.05, idle_word="")
    pv = r.get("pv_w")
    if pv is None:
        pv = sum(r.get(k) or 0 for k in ("pv1_w", "pv2_w", "pv3_w"))
    c = st.columns(4)
    tile(c[0], "Battery voltage", r["v"], "V", "{:.2f}")
    tile(c[1], "Battery current" + i_dir, i_abs, "A", "{:.1f}")
    tile(c[2], "Battery power" + p_dir, p_abs, "kW", "{:.1f}")
    c[3].metric("Status", r.get("status") or "-")
    c = st.columns(4)
    tile(c[0], "Solar", kw(pv), "kW", "{:.1f}")
    tile(c[1], "House loads", kw(r.get("load_w")), "kW", "{:.1f}")
    tile(c[2], "Grid" + g_dir, g_abs, "kW", "{:.1f}")


def power_axis_range(series: list) -> list[float]:
    """Configured [min_kw, max_kw], widened in step_kw increments to fit the data."""
    lo, hi, step = float(PLOT.get("min_kw", -10)), float(PLOT.get("max_kw", 10)), float(PLOT.get("step_kw", 2))
    vals = [v for y in series for v in (y.min(), y.max()) if not math.isnan(v)]
    if vals:
        hi = max(hi, math.ceil(max(vals) / step) * step)
        lo = min(lo, math.floor(min(vals) / step) * step)
    return [lo, hi]


def power_soc_figure(df) -> go.Figure:
    """Power flows (kW, left axis) with model SOC (%, right axis).

    Display signs: battery + = discharging (the stored `p` is + = charging, so it is negated
    here only); grid + = import.
    """
    alpha = float(PLOT.get("fill_alpha", 0.08))
    fig = go.Figure()
    shown = []
    for y, name, color in (
        (df["pv_w"] / 1000, "Solar", COLORS["pv"]),
        (df["load_w"] / 1000, "House loads", COLORS["load"]),
        (-df["p"] / 1000, "Battery (+ discharge)", COLORS["battery"]),
        (df["grid_w"] / 1000, "Grid (+ import)", COLORS["grid"]),
    ):
        if y.notna().any():
            shown.append(y)
            fig.add_scatter(x=df["time"], y=y, name=name, line=dict(color=color, width=2),
                            fill="tozeroy" if alpha > 0 else None, fillcolor=rgba(color, alpha),
                            hovertemplate="%{y:.2f} kW")
    soc_alpha = float(PLOT.get("soc_fill_alpha", 0.08))
    fig.add_scatter(x=df["time"], y=df["soc_model"] * 100, name="SOC", yaxis="y2",
                    line=dict(color=COLORS["soc"], width=2), hovertemplate="%{y:.1f}%",
                    fill="tozeroy" if soc_alpha > 0 else None, fillcolor=rgba(COLORS["soc"], soc_alpha))
    plot_layout(fig, 420, "Power (kW)")
    fig.update_layout(
        yaxis=dict(range=power_axis_range(shown), dtick=float(PLOT.get("grid_kw", 2)),
                   zeroline=True, zerolinecolor="#9a9893", fixedrange=True),
        yaxis2=dict(title="SOC (%)", overlaying="y", side="right", range=[0, 100],
                    dtick=float(PLOT.get("soc_tick_pct", 10)), showgrid=False, ticksuffix="%",
                    fixedrange=True))
    return fig


live()
