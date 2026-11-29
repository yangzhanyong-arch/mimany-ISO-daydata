#!/usr/bin/env python3
"""
Institutional-grade US ISO monthly market analysis, charts, and Markdown report.

Reads historical daily CSVs under --data (default: data/) and optional free public feeds:
  - Open-Meteo Archive API (HDD/CDD vs 1-year-ago baseline, no API key required)
  - US NRC Daily Nuclear Reactor Status (fleet availability %, no API key required)
  - EIA API v2 Weekly Lower 48 Gas Storage (optional, requires EIA_API_KEY)

Outputs under --out (default: reports/monthly/<YYYY-MM>):
  monthly_summary.json
  monthly_report.md
  charts/overview_monthly_blocks.png
  charts/overview_pdc.png
  charts/overview_dart_heatmap.png
  charts/overview_capture_bess.png
  charts/overview_basis_box.png
  charts/overview_mix_mom.png
  charts/<ISO>_monthly.png
"""
from __future__ import annotations

import argparse
import calendar
import io
import json
import os
import re
from datetime import datetime, timedelta, timezone

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import requests  # noqa: E402
from matplotlib import font_manager  # noqa: E402

ISO_ORDER = ["CAISO", "ERCOT", "PJM", "MISO", "NYISO", "ISONE", "SPP"]

ISO_INFO = {
    "CAISO": {"label": "CAISO", "cn": "加州独立系统运营商", "city": "Los Angeles", "lat": 34.05, "lon": -118.24},
    "ERCOT": {"label": "ERCOT", "cn": "德州电力可靠性委员会", "city": "Houston", "lat": 29.76, "lon": -95.37},
    "PJM": {"label": "PJM", "cn": "PJM 互联", "city": "Philadelphia", "lat": 39.95, "lon": -75.17},
    "MISO": {"label": "MISO", "cn": "中部大陆独立系统运营商", "city": "Chicago", "lat": 41.88, "lon": -87.63},
    "NYISO": {"label": "NYISO", "cn": "纽约独立系统运营商", "city": "New York", "lat": 40.71, "lon": -74.01},
    "ISONE": {"label": "ISO-NE", "cn": "新英格兰独立系统运营商", "city": "Boston", "lat": 42.36, "lon": -71.06},
    "SPP": {"label": "SPP", "cn": "西南电力联营", "city": "Oklahoma City", "lat": 35.47, "lon": -97.52},
}

HUBS = {
    "CAISO": ["TH_SP15_GEN-APND", "TH_NP15_GEN-APND", "TH_ZP26_GEN-APND"],
    "ERCOT": ["HB_NORTH", "HB_HOUSTON", "HB_SOUTH", "HB_WEST", "HB_HUBAVG"],
    "PJM": ["WESTERN HUB", "AEP-DAYTON HUB", "N ILLINOIS HUB", "EASTERN HUB", "DOMINION HUB"],
    "MISO": ["INDIANA.HUB", "ILLINOIS.HUB", "MICHIGAN.HUB", "MINN.HUB", "LOUISIANA.HUB"],
    "NYISO": ["N.Y.C.", "HUD VL", "CAPITL", "WEST", "LONGIL"],
    "ISONE": [".H.INTERNAL_HUB", ".Z.NEMASSBOST", ".Z.CONNECTICUT", ".Z.MAINE"],
    "SPP": ["SPPNORTH_HUB", "SPPSOUTH_HUB"],
}

HUB_LABELS = {
    "TH_SP15_GEN-APND": "SP15", "TH_NP15_GEN-APND": "NP15", "TH_ZP26_GEN-APND": "ZP26",
    "HB_NORTH": "North", "HB_HOUSTON": "Houston", "HB_SOUTH": "South",
    "HB_WEST": "West", "HB_HUBAVG": "Hub Avg",
    "WESTERN HUB": "Western", "AEP-DAYTON HUB": "AEP-Dayton",
    "N ILLINOIS HUB": "N. Illinois", "EASTERN HUB": "Eastern", "DOMINION HUB": "Dominion",
    "INDIANA.HUB": "Indiana", "ILLINOIS.HUB": "Illinois", "MICHIGAN.HUB": "Michigan",
    "MINN.HUB": "Minnesota", "LOUISIANA.HUB": "Louisiana",
    "N.Y.C.": "Zone J(NYC)", "HUD VL": "Zone G", "CAPITL": "Zone F",
    "WEST": "Zone A(West)", "LONGIL": "Zone K",
    ".H.INTERNAL_HUB": "Mass Hub", ".Z.NEMASSBOST": "NEMA/Boston",
    ".Z.CONNECTICUT": "Connecticut", ".Z.MAINE": "Maine",
    "SPPNORTH_HUB": "North", "SPPSOUTH_HUB": "South",
}

BASIS_PAIRS = {
    "CAISO": ("TH_SP15_GEN-APND", "TH_NP15_GEN-APND", "SP15 - NP15"),
    "ERCOT": ("HB_HOUSTON", "HB_WEST", "Houston - West"),
    "PJM": ("DOMINION HUB", "WESTERN HUB", "Dominion - Western"),
    "MISO": ("LOUISIANA.HUB", "MINN.HUB", "Louisiana - Minn."),
    "NYISO": ("N.Y.C.", "WEST", "NYC(J) - West(A)"),
    "ISONE": (".Z.NEMASSBOST", ".Z.MAINE", "Boston - Maine"),
    "SPP": ("SPPSOUTH_HUB", "SPPNORTH_HUB", "South - North"),
}

FUEL_GROUPS = [
    (r"solar|photovoltaic", "光伏"),
    (r"wind", "风电"),
    (r"nuclear", "核电"),
    (r"natural gas|gas\b|dual fuel", "天然气"),
    (r"coal|lignite", "燃煤"),
    (r"hydro", "水电"),
    (r"batter|storage", "储能"),
    (r"import", "净进口"),
]
FUEL_ORDER = ["核电", "燃煤", "水电", "天然气", "风电", "光伏", "储能", "净进口", "其他"]
FUEL_COLORS = {
    "核电": "#7a68c9", "燃煤": "#6e6b65", "天然气": "#eda100",
    "水电": "#2a78d6", "风电": "#1baf7a", "光伏": "#f2c94c",
    "储能": "#e87ba4", "净进口": "#999999", "其他": "#c9c8c2",
}

AS_LABELS = [
    (r"mileage", None, 99),
    (r"10 ?min.*non|tmnsr|non ?spin|non ?synchron|nspin|^nr$", "非旋转备用", 7),
    (r"reg(ulation)? ?up|regup|^ru$", "上调频", 1),
    (r"reg(ulation)? ?(dn|down)|regdn|regdown|^rd$", "下调频", 2),
    (r"^reg(ulation)?( capacity)?$|^reg\b", "调频", 3),
    (r"responsive|rrs", "响应备用(RRS)", 4),
    (r"ercot contingency|ecrs", "紧急备用(ECRS)", 5),
    (r"10 ?min.*spin|tmsr|spin|synchroni[sz]ed|^sr$", "旋转/同步备用", 6),
    (r"^tmr\b|^ten ?min(ute)? reserve", "10分钟备用(TMR)", 8),
    (r"30 ?min|thirty|tmor", "30分钟备用", 9),
    (r"^str\b|\bstr\b|short ?term", "短时备用(STR)", 11),
]

PALETTE = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
INK, INK2, MUTED, GRID = "#1b1b1a", "#52514e", "#8a8984", "#e6e5e0"
BESS_RTE = 0.85


def setup_fonts():
    candidates = ["Noto Sans SC", "Noto Sans CJK SC", "Microsoft YaHei", "PingFang SC",
                  "SimHei", "Source Han Sans SC", "WenQuanYi Micro Hei", "Arial Unicode MS"]
    installed = {f.name for f in font_manager.fontManager.ttflist}
    family = next((c for c in candidates if c in installed), "DejaVu Sans")
    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": [family, "DejaVu Sans"],
        "axes.unicode_minus": False,
        "font.size": 8,
        "axes.titlesize": 9,
        "axes.titleweight": "bold",
        "axes.titlecolor": INK,
        "axes.labelsize": 8,
        "axes.labelcolor": INK2,
        "axes.edgecolor": GRID,
        "axes.linewidth": 0.8,
        "xtick.color": INK2,
        "ytick.color": INK2,
        "xtick.labelsize": 7.5,
        "ytick.labelsize": 7.5,
        "axes.grid": True,
        "grid.color": GRID,
        "grid.linewidth": 0.6,
        "legend.fontsize": 7.2,
        "legend.frameon": False,
        "figure.dpi": 200,
        "savefig.dpi": 200,
        "savefig.facecolor": "white",
    })
    return family


def fuel_group(fuel: str) -> str:
    f = str(fuel).strip().lower()
    for pat, label in FUEL_GROUPS:
        if re.search(pat, f, re.I):
            return label
    return "其他"


def as_label(product: str):
    n = re.sub(r"[_\-]+", " ", str(product).strip().lower())
    n = re.sub(r"\b(clearing price|price|mcpc|mcp)\b", "", n)
    n = re.sub(r"mcp$", "", n).strip()
    for pat, label, order in AS_LABELS:
        if re.search(pat, n, re.I):
            return label, order
    return str(product).strip(), 50


def r(x, nd=2):
    if x is None:
        return None
    try:
        if isinstance(x, (float, np.floating)) and (np.isnan(x) or np.isinf(x)):
            return None
        return round(float(x), nd)
    except (TypeError, ValueError):
        return None


def pct(cur, prev):
    if cur is None or prev is None or prev == 0:
        return None
    return r((cur - prev) / abs(prev) * 100, 1)


def fmt(v, nd=1, plus=False, suffix=""):
    if v is None:
        return "—"
    s = f"{v:+.{nd}f}" if plus else f"{v:.{nd}f}"
    return s + suffix


def month_bounds(month_str: str) -> tuple[str, str, str, str]:
    y, m = map(int, month_str.split("-"))
    last_d = calendar.monthrange(y, m)[1]
    cur_start = f"{y:04d}-{m:02d}-01"
    cur_end = f"{y:04d}-{m:02d}-{last_d:02d}"
    py, pm = (y - 1, 12) if m == 1 else (y, m - 1)
    p_last = calendar.monthrange(py, pm)[1]
    prev_start = f"{py:04d}-{pm:02d}-01"
    prev_end = f"{py:04d}-{pm:02d}-{p_last:02d}"
    return cur_start, cur_end, prev_start, prev_end


def load_all_months(data_root: str, prev_start: str, name: str, keys: list[str], has_he: bool = True) -> pd.DataFrame:
    """Scan all data/YYYY-MM-DD folders >= prev_start; newest folder wins deduplication."""
    if not os.path.isdir(data_root):
        return pd.DataFrame(columns=keys + ["value", "day"])
    dirs = sorted(
        [d for d in os.listdir(data_root) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) and d >= prev_start],
        reverse=True,
    )
    frames = []
    for age, d in enumerate(dirs):
        p = os.path.join(data_root, d, name)
        if os.path.exists(p) and os.path.getsize(p) > 0:
            try:
                df = pd.read_csv(p, dtype={"day": str})
                if len(df):
                    df["_age"] = age
                    frames.append(df)
            except Exception:  # noqa: BLE001
                continue
    if not frames:
        cols = keys + ["value", "day"] + (["he"] if has_he else [])
        return pd.DataFrame(columns=cols)
    df = pd.concat(frames, ignore_index=True).sort_values("_age")
    df = df.drop_duplicates(subset=keys, keep="first").drop(columns="_age")
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    if has_he and "he" in df.columns:
        df["he"] = pd.to_numeric(df["he"], errors="coerce").fillna(0).astype(int)
    if "day" in df.columns:
        df["dt_day"] = pd.to_datetime(df["day"], errors="coerce")
        df["dow"] = df["dt_day"].dt.dayofweek  # 0=Mon..6=Sun
    if "interval_start_utc" in df.columns:
        df["ts"] = pd.to_datetime(df["interval_start_utc"], utc=True, errors="coerce")
    return df


# --------------------------------------------------------------------------
# external macro feeds (free, optional, fault-tolerant)
# --------------------------------------------------------------------------
def fetch_weather_hdd_cdd(cur_start: str, cur_end: str, prev_start: str, prev_end: str) -> dict:
    """Fetch daily mean temperature (F) via Open-Meteo Archive API (no API key needed)."""
    today_cap = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%d")
    ce = min(cur_end, today_cap)
    pe = min(prev_end, today_cap)
    yoy_start = f"{int(cur_start[:4]) - 1}{cur_start[4:]}"
    yoy_end = f"{int(ce[:4]) - 1}{ce[4:]}"

    def _pull_span(lat, lon, s, e):
        if s > e:
            return None
        resp = requests.get(
            "https://archive-api.open-meteo.com/v1/archive",
            params={
                "latitude": lat, "longitude": lon,
                "start_date": s, "end_date": e,
                "daily": "temperature_2m_mean",
                "temperature_unit": "fahrenheit",
                "timezone": "auto",
            },
            timeout=15,
        )
        resp.raise_for_status()
        vals = resp.json().get("daily", {}).get("temperature_2m_mean", [])
        vals = [v for v in vals if v is not None]
        if not vals:
            return None
        hdd = sum(max(0.0, 65.0 - v) for v in vals)
        cdd = sum(max(0.0, v - 65.0) for v in vals)
        return {"days": len(vals), "avg_f": r(np.mean(vals), 1), "hdd": r(hdd, 0), "cdd": r(cdd, 0)}

    out = {}
    for iso in ISO_ORDER:
        info = ISO_INFO[iso]
        try:
            c = _pull_span(info["lat"], info["lon"], cur_start, ce)
            p = _pull_span(info["lat"], info["lon"], prev_start, pe)
            y = _pull_span(info["lat"], info["lon"], yoy_start, yoy_end)
            if c:
                out[iso] = {"city": info["city"], "cur": c, "prev": p, "yoy": y}
        except Exception:  # noqa: BLE001
            continue
    return out


def fetch_nrc_nuclear(cur_start: str, cur_end: str, prev_start: str, prev_end: str) -> dict | None:
    """Fetch US nuclear fleet average power % from NRC public 365-day report."""
    urls = [
        "https://www.nrc.gov/reading-rm/doc-collections/event-status/reactor-status/PowerReactorStatusForLast365Days.txt",
        "https://www.nrc.gov/documents-reports/document-collections/events-reports-associated-with/power-reactor-status-reports/PowerReactorStatusForLast365Days.txt",
    ]
    text = None
    for u in urls:
        try:
            resp = requests.get(u, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
            if resp.status_code == 200 and "|" in resp.text:
                text = resp.text
                break
        except Exception:  # noqa: BLE001
            continue
    if not text:
        return None
    try:
        df = pd.read_csv(io.StringIO(text), sep="|")
        df.columns = [str(c).strip() for c in df.columns]
        dt_col = next(c for c in df.columns if "report" in c.lower() or "date" in c.lower())
        pw_col = next(c for c in df.columns if "power" in c.lower())
        df["d"] = pd.to_datetime(df[dt_col], errors="coerce").dt.strftime("%Y-%m-%d")
        df["pw"] = pd.to_numeric(df[pw_col].astype(str).str.replace("%", ""), errors="coerce")
        df = df.dropna(subset=["d", "pw"])
        cur = df[(df.d >= cur_start) & (df.d <= cur_end)]
        prv = df[(df.d >= prev_start) & (df.d <= prev_end)]
        yoy_s = f"{int(cur_start[:4]) - 1}{cur_start[4:]}"
        yoy_e = f"{int(cur_end[:4]) - 1}{cur_end[4:]}"
        yoy = df[(df.d >= yoy_s) & (df.d <= yoy_e)]
        if cur.empty:
            return None
        return {
            "cur_pct": r(cur["pw"].mean(), 1),
            "prev_pct": r(prv["pw"].mean(), 1) if len(prv) else None,
            "yoy_pct": r(yoy["pw"].mean(), 1) if len(yoy) else None,
            "units_tracked": int(cur.iloc[:, 1].nunique()),
        }
    except Exception:  # noqa: BLE001
        return None


def fetch_eia_storage(cur_start: str, cur_end: str) -> dict | None:
    """Optional Lower 48 weekly working gas in storage (Bcf) if EIA_API_KEY is set."""
    key = os.getenv("EIA_API_KEY", "").strip()
    if not key:
        return None
    try:
        start_q = (pd.Timestamp(cur_start) - timedelta(days=45)).strftime("%Y-%m-%d")
        resp = requests.get(
            "https://api.eia.gov/v2/natural-gas/stor/wkly/data/",
            params={
                "api_key": key,
                "frequency": "weekly",
                "data[0]": "value",
                "facets[series][]": "NW2_EPG0_SWO_R48_BCF",
                "start": start_q,
                "end": cur_end,
                "sort[0][column]": "period",
                "sort[0][direction]": "desc",
                "length": 12,
            },
            timeout=20,
        )
        resp.raise_for_status()
        rows = resp.json().get("response", {}).get("data", [])
        in_m = [row for row in rows if cur_start <= str(row.get("period", ""))[:10] <= cur_end]
        use = in_m if in_m else rows
        if not use:
            return None
        latest = use[0]
        earliest = use[-1]
        v_end = float(latest["value"])
        v_beg = float(earliest["value"])
        return {
            "latest_period": str(latest["period"])[:10],
            "latest_bcf": r(v_end, 0),
            "net_change_bcf": r(v_end - v_beg, 0) if len(use) > 1 else None,
        }
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------
# core calculations
# --------------------------------------------------------------------------
def block_stats(df: pd.DataFrame, market: str, hub: str, s_day: str, e_day: str) -> dict | None:
    sub = df[(df.market == market) & (df.location == hub) & (df.day >= s_day) & (df.day <= e_day)].dropna(subset=["value"])
    if sub.empty:
        return None
    v = sub["value"]
    b5x16 = sub[(sub.dow < 5) & (sub.he >= 8) & (sub.he <= 23)]["value"]
    b2x16 = sub[(sub.dow >= 5) & (sub.he >= 8) & (sub.he <= 23)]["value"]
    b7x8 = sub[(sub.he < 8) | (sub.he > 23)]["value"]
    return {
        "atc": r(v.mean()),
        "b5x16": r(b5x16.mean()) if len(b5x16) else None,
        "b2x16": r(b2x16.mean()) if len(b2x16) else None,
        "b7x8": r(b7x8.mean()) if len(b7x8) else None,
        "p99": r(np.percentile(v, 99)),
        "p95": r(np.percentile(v, 95)),
        "p50": r(np.percentile(v, 50)),
        "p5": r(np.percentile(v, 5)),
        "max": r(v.max()),
        "min": r(v.min()),
        "std": r(v.std()) if len(v) > 1 else None,
        "neg_hours": int((v < 0).sum()),
        "neg_pct": r((v < 0).mean() * 100, 1),
        "spike_100_hours": int((v >= 100).sum()),
        "days": int(sub["day"].nunique()),
        "hours": int(len(v)),
    }


def bess_tb_arbitrage(rt_sub: pd.DataFrame, k: int, rte: float = BESS_RTE) -> tuple[float | None, float | None, int]:
    """Compute monthly theoretical TBk energy arbitrage ($/kW-month & 30d-normalized) at given RTE."""
    if rt_sub.empty:
        return None, None, 0
    daily_vals = []
    for _, grp in rt_sub.groupby("day"):
        vals = np.sort(grp["value"].dropna().values)
        if len(vals) < max(20, 2 * k):
            continue
        top_avg = vals[-k:].mean()
        bot_avg = vals[:k].mean()
        net_mw_day = max(0.0, rte * top_avg - bot_avg) * k  # $/MW-day for k-hour battery
        daily_vals.append(net_mw_day)
    if not daily_vals:
        return None, None, 0
    total_kw_m = sum(daily_vals) / 1000.0
    norm_30d = (np.mean(daily_vals) * 30.0) / 1000.0
    return r(total_kw_m, 2), r(norm_30d, 2), len(daily_vals)


def capture_metrics(rt_sub: pd.DataFrame, fm_iso: pd.DataFrame, group_name: str, atc: float | None) -> dict | None:
    if rt_sub.empty or fm_iso.empty or atc is None:
        return None
    g = fm_iso[fm_iso.group == group_name].groupby("ts")["value"].sum()
    p = rt_sub.groupby("ts")["value"].mean()
    m = pd.concat([p, g], axis=1, keys=["rt", "gen"]).dropna()
    m = m[m["gen"] > 0]
    if m.empty or m["gen"].sum() == 0:
        return None
    cap = float((m["rt"] * m["gen"]).sum() / m["gen"].sum())
    return {
        "capture_price": r(cap, 2),
        "capture_ratio_pct": r(cap / atc * 100, 1) if atc != 0 else None,
        "avg_mw": r(m["gen"].mean(), 0),
    }


# --------------------------------------------------------------------------
# charts
# --------------------------------------------------------------------------
def _finish(fig, path):
    fig.savefig(path, bbox_inches="tight", pad_inches=0.05)
    plt.close(fig)


def chart_monthly_blocks(rows, month_str, path):
    valid = [x for x in rows if x.get("rt_atc") is not None]
    fig, ax = plt.subplots(figsize=(7.2, 2.7), layout="constrained")
    ax.set_title(f"{month_str} 各ISO主力枢纽分块电价结构（RT，$/MWh）", loc="left")
    if not valid:
        ax.text(0.5, 0.5, "数据暂缺", ha="center", va="center", transform=ax.transAxes)
        _finish(fig, path)
        return
    x = np.arange(len(valid))
    w = 0.25
    b1 = ax.bar(x - w - 0.01, [d.get("rt_b5x16") or 0 for d in valid], w, color=PALETTE[1], label="5×16 工作日峰时")
    b2 = ax.bar(x, [d["rt_atc"] for d in valid], w, color=PALETTE[0], label="ATC 全天均价")
    b3 = ax.bar(x + w + 0.01, [d.get("rt_b7x8") or 0 for d in valid], w, color="#8c8b85", label="7×8 谷时(Wrap)")
    for rect, v in zip(b2, [d["rt_atc"] for d in valid]):
        ax.text(rect.get_x() + rect.get_width() / 2, rect.get_height(), f"{v:.1f}",
                ha="center", va="bottom", fontsize=6.6, color=INK)
    ax.set_xticks(x)
    ax.set_xticklabels([f"{d['label']}\n{d['main_hub']}" for d in valid], fontsize=7)
    ax.grid(axis="x", visible=False)
    ax.axhline(0, color=INK2, linewidth=0.7)
    ax.margins(y=0.14)
    fig.legend(handles=[b1, b2, b3], loc="outside lower center", ncol=3)
    _finish(fig, path)


def chart_pdc(pdc_series: dict, month_str, path):
    fig, ax = plt.subplots(figsize=(7.2, 2.6), layout="constrained")
    ax.set_title(f"{month_str} 各ISO实时电价持续曲线（Price Duration Curve，对数-线性轴）", loc="left")
    hs, labels = [], []
    for i, iso in enumerate(ISO_ORDER):
        vals = pdc_series.get(iso)
        if vals is None or len(vals) == 0:
            continue
        s = np.sort(vals)[::-1]
        xp = np.linspace(0, 100, len(s))
        hs.append(ax.plot(xp, s, color=PALETTE[i], linewidth=1.4)[0])
        labels.append(ISO_INFO[iso]["label"])
    if not hs:
        ax.text(0.5, 0.5, "数据暂缺", ha="center", va="center", transform=ax.transAxes)
        _finish(fig, path)
        return
    ax.set_yscale("symlog", linthresh=50)
    ax.axhline(0, color=INK2, linewidth=0.8)
    ax.set_xlim(0, 100)
    ax.set_xlabel("月内时间百分比（% of Hours，左侧为尖峰尾部，右侧为负电价尾部）")
    ax.set_ylabel("RT 电价 ($/MWh)")
    fig.legend(hs, labels, loc="outside lower center", ncol=4)
    _finish(fig, path)


def chart_dart_heatmap(mat: pd.DataFrame, month_str, path):
    fig, ax = plt.subplots(figsize=(7.4, 2.8), layout="constrained")
    ax.set_title(f"{month_str} 24小时 × 7ISO DART 系统性偏差热力图（DA - RT，$/MWh）", loc="left")
    if mat.empty or mat.isna().all().all():
        ax.text(0.5, 0.5, "DART 数据暂缺", ha="center", va="center", transform=ax.transAxes)
        _finish(fig, path)
        return
    vals = mat.values.astype(float)
    finite = np.abs(vals[np.isfinite(vals)])
    vlim = float(max(10.0, min(60.0, np.percentile(finite, 95)))) if len(finite) else 20.0
    im = ax.imshow(vals, cmap="RdBu", vmin=-vlim, vmax=vlim, aspect="auto")
    ax.set_yticks(np.arange(len(mat.index)))
    ax.set_yticklabels([ISO_INFO[i]["label"] for i in mat.index])
    ax.set_xticks(np.arange(len(mat.columns)))
    ax.set_xticklabels([str(c) for c in mat.columns], fontsize=6.5)
    ax.set_xlabel("当地时间 Hour Ending (HE1–HE24) | 蓝色=DA偏高(利于卖空/多头偏弱)，红色=RT超预期飙升")
    ax.grid(False)
    for yi in range(vals.shape[0]):
        for xi in range(vals.shape[1]):
            v = vals[yi, xi]
            if np.isfinite(v):
                txt_col = "white" if abs(v) > vlim * 0.58 else INK
                ax.text(xi, yi, f"{v:+.0f}", ha="center", va="center", fontsize=5.3, color=txt_col)
    cbar = fig.colorbar(im, ax=ax, shrink=0.88, pad=0.02)
    cbar.set_label("DA - RT ($/MWh)", fontsize=7)
    _finish(fig, path)


def chart_capture_bess(rows, month_str, path):
    fig, axes = plt.subplots(1, 2, figsize=(7.2, 2.55), layout="constrained")
    # Left: Capture Ratio
    ax = axes[0]
    ax.set_title(f"{month_str} 风光捕获率 (Capture/ATC, %)", loc="left")
    v_cap = [x for x in rows if x.get("wind_cap_pct") is not None or x.get("solar_cap_pct") is not None]
    if not v_cap:
        ax.text(0.5, 0.5, "需累计Fuel Mix数据", ha="center", va="center", color=MUTED, transform=ax.transAxes)
    else:
        x = np.arange(len(v_cap))
        w = 0.35
        ax.bar(x - w / 2, [d.get("wind_cap_pct") or 0 for d in v_cap], w, color=PALETTE[2], label="风电捕获率")
        ax.bar(x + w / 2, [d.get("solar_cap_pct") or 0 for d in v_cap], w, color=PALETTE[3], label="光伏捕获率")
        ax.axhline(100, color=INK2, linestyle="--", linewidth=0.8)
        ax.set_xticks(x)
        ax.set_xticklabels([d["label"] for d in v_cap], fontsize=6.8)
        ax.set_ylabel("%")
        ax.legend(loc="best", fontsize=6.8)

    # Right: BESS TB2 / TB4
    ax2 = axes[1]
    ax2.set_title(f"{month_str} 储能理论能量套利 ($/kW·30天, 85% RTE)", loc="left")
    v_b = [x for x in rows if x.get("tb4_30d") is not None]
    if not v_b:
        ax2.text(0.5, 0.5, "数据暂缺", ha="center", va="center", color=MUTED, transform=ax2.transAxes)
    else:
        x = np.arange(len(v_b))
        w = 0.35
        ax2.bar(x - w / 2, [d.get("tb2_30d") or 0 for d in v_b], w, color=PALETTE[0], label="TB2 (2h系统)")
        ax2.bar(x + w / 2, [d.get("tb4_30d") or 0 for d in v_b], w, color=PALETTE[4], label="TB4 (4h系统)")
        ax2.set_xticks(x)
        ax2.set_xticklabels([d["label"] for d in v_b], fontsize=6.8)
        ax2.set_ylabel("$/kW-30d")
        ax2.legend(loc="best", fontsize=6.8)
    _finish(fig, path)


def chart_basis_box(basis_series: dict, month_str, path):
    fig, ax = plt.subplots(figsize=(7.2, 2.4), layout="constrained")
    ax.set_title(f"{month_str} 各ISO核心区域实时阻塞基差分布（$/MWh）", loc="left")
    items = [(k, v) for k, v in basis_series.items() if len(v)]
    if not items:
        ax.text(0.5, 0.5, "数据暂缺", ha="center", va="center", transform=ax.transAxes)
        _finish(fig, path)
        return
    ax.boxplot([v for _, v in items], tick_labels=[k for k, _ in items], showfliers=False, patch_artist=True,
               boxprops={"facecolor": "#d7e6f9", "color": PALETTE[0]},
               medianprops={"color": PALETTE[1], "linewidth": 1.4})
    ax.axhline(0, color=INK2, linewidth=0.7)
    ax.tick_params(axis="x", labelsize=6.8)
    ax.set_ylabel("RT 基差 ($/MWh)")
    _finish(fig, path)


def chart_mix_mom(mix_rows, month_str, path):
    valid = [m for m in mix_rows if m.get("share_pct")]
    fig, ax = plt.subplots(figsize=(7.2, 2.5), layout="constrained")
    ax.set_title(f"{month_str} 各ISO月度发电能源结构占比（%）", loc="left")
    if not valid:
        ax.text(0.5, 0.5, "电源结构数据暂缺", ha="center", va="center", color=MUTED, transform=ax.transAxes)
        _finish(fig, path)
        return
    y = np.arange(len(valid))
    left = np.zeros(len(valid))
    present = [g for g in FUEL_ORDER if any(m["share_pct"].get(g, 0) > 0 for m in valid)]
    for g in present:
        vals = np.array([max(m["share_pct"].get(g, 0.0), 0.0) for m in valid])
        ax.barh(y, vals, left=left, height=0.55, color=FUEL_COLORS.get(g, "#ccc"), label=g)
        left += vals
    ax.set_yticks(y)
    ax.set_yticklabels([m["label"] for m in valid])
    ax.set_xlim(0, 100)
    ax.invert_yaxis()
    ax.grid(axis="y", visible=False)
    fig.legend(loc="outside lower center", ncol=min(len(present), 5))
    _finish(fig, path)


def chart_iso_monthly(iso, pr_sub, fm_sub, ld_sub, hub, month_str, path):
    fig, axes = plt.subplots(2, 1, figsize=(7.2, 3.8), layout="constrained")
    label = ISO_INFO[iso]["label"]
    hub_lb = HUB_LABELS.get(hub, hub)

    ax = axes[0]
    ax.set_title(f"{label} ({hub_lb}) — {month_str} 逐日均价与日内波动带（$/MWh）", loc="left")
    da = pr_sub[(pr_sub.market == "DA") & (pr_sub.location == hub)].groupby("dt_day")["value"].mean()
    rt_g = pr_sub[(pr_sub.market == "RT") & (pr_sub.location == hub)].groupby("dt_day")["value"]
    rt_m, rt_lo, rt_hi = rt_g.mean(), rt_g.quantile(0.1), rt_g.quantile(0.9)
    if da.empty and rt_m.empty:
        ax.text(0.5, 0.5, "电价数据暂缺", ha="center", va="center", color=MUTED, transform=ax.transAxes)
    else:
        if not rt_m.empty:
            ax.fill_between(rt_m.index, rt_lo, rt_hi, color=PALETTE[0], alpha=0.16, label="RT P10–P90 区间")
            ax.plot(rt_m.index, rt_m.values, color=PALETTE[0], linewidth=1.5, marker="o", markersize=2.5, label="RT 日均")
        if not da.empty:
            ax.plot(da.index, da.values, color=PALETTE[1], linewidth=1.2, linestyle="--", label="DA 日均")
        ax.axhline(0, color=INK2, linewidth=0.6)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
        ax.set_ylabel("$/MWh")
        ax.legend(loc="upper right", ncol=3, fontsize=6.6)

    ax2 = axes[1]
    ax2.set_title(f"{label} — {month_str} 日度电源结构与日均负荷（MW）", loc="left")
    if fm_sub.empty and ld_sub.empty:
        ax2.text(0.5, 0.5, "电源结构与负荷数据暂缺", ha="center", va="center", color=MUTED, transform=ax2.transAxes)
    else:
        if not fm_sub.empty:
            piv = fm_sub.pivot_table(index="dt_day", columns="group", values="value", aggfunc="mean").sort_index().fillna(0)
            cols = [c for c in FUEL_ORDER if c in piv.columns and (piv[c] >= 0).all() and piv[c].sum() > 0]
            if cols:
                ax2.stackplot(piv.index, [piv[c].values for c in cols], labels=cols,
                              colors=[FUEL_COLORS.get(c, "#ccc") for c in cols], alpha=0.8)
        if not ld_sub.empty:
            ac = ld_sub[ld_sub.kind == "actual"].groupby("dt_day")["value"].mean().sort_index()
            if not ac.empty:
                ax2.plot(ac.index, ac.values, color=INK, linewidth=1.3, label="日均实际负荷")
        ax2.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
        ax2.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v/1000:,.0f}k"))
        ax2.set_ylabel("MW")
        ax2.legend(loc="upper right", ncol=5, fontsize=6.4)
    _finish(fig, path)


# --------------------------------------------------------------------------
# markdown renderer
# --------------------------------------------------------------------------
def render_markdown(summary: dict) -> str:
    m = summary["month"]
    pm = summary["prev_month"]
    lines = [
        f"# 美国电力市场月度运行与策略报告（{m}）",
        "",
        f"> **统计周期**：`{summary['cur_span'][0]}` 至 `{summary['cur_span'][1]}` | **环比基期**：`{pm}`（`{summary['prev_span'][0]}` 至 `{summary['prev_span'][1]}`）",
        "> *口径说明：5×16 = 工作日 HE8–23；2×16 = 周末 HE8–23；7×8 (Wrap) = HE1–7 及 HE24+；BESS 套利按 85% 往返效率（RTE）测算。*",
        "",
        "## 执行摘要（Executive Takeaways）",
        "",
    ]
    for h in summary.get("highlights", []):
        lines.append(f"- {h}")

    lines += [
        "",
        "## 一、 跨区月度核心记分牌（Cross-ISO Monthly Scorecard）",
        "",
        "| ISO (主枢纽) | RT ATC ($/MWh) | 月环比 | 5×16 峰时 | 7×8 谷时 | 月度 DART | P95 / P5 | 负电价 (h/%) | 尖峰 (≥$100) | 隐含热耗率 | 月均负荷 (GW) | 负荷环比 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for o in summary["overview"]:
        p95_5 = f"{fmt(o['rt_p95'], 1)} / {fmt(o['rt_p5'], 1)}" if o["rt_p95"] is not None else "—"
        neg = f"{o['rt_neg_h']}h ({fmt(o['rt_neg_pct'], 1)}%)" if o["rt_neg_h"] is not None else "—"
        spk = f"{o['rt_spike_h']}h" if o["rt_spike_h"] is not None else "—"
        ld_gw = fmt(o["load_avg_mw"] / 1000, 1) if o["load_avg_mw"] is not None else "—"
        lines.append(
            f"| **{o['label']}** ({o['main_hub']}) | {fmt(o['rt_atc'], 2)} | {fmt(o['rt_mom_pct'], 1, True, '%')} | "
            f"{fmt(o['rt_b5x16'], 1)} | {fmt(o['rt_b7x8'], 1)} | {fmt(o['dart_avg'], 2, True)} | "
            f"{p95_5} | {neg} | {spk} | {fmt(o['ihr'], 2)} | {ld_gw} | {fmt(o['load_mom_pct'], 1, True, '%')} |"
        )

    lines += [
        "",
        "![分块电价结构](charts/overview_monthly_blocks.png)",
        "![价格持续曲线](charts/overview_pdc.png)",
        "",
        "## 二、 气象背景、核电可用率与需求结构",
        "",
    ]
    nuc = summary.get("nuclear_fleet")
    if nuc:
        lines.append(
            f"- **全美核电运行（NRC）**：本月平均开机率 **{fmt(nuc['cur_pct'], 1, suffix='%')}**（跟踪 {nuc['units_tracked']} 台机组），"
            f"上月 {fmt(nuc['prev_pct'], 1, suffix='%')}，去年同期 {fmt(nuc['yoy_pct'], 1, suffix='%')}。"
        )
    gas_st = summary.get("eia_gas_storage")
    if gas_st:
        lines.append(
            f"- **EIA Lower 48 天然气地下库存**：截至 `{gas_st['latest_period']}` 为 **{fmt(gas_st['latest_bcf'], 0)} Bcf**"
            + (f"（近期净变动 {fmt(gas_st['net_change_bcf'], 0, True, ' Bcf')}）。" if gas_st["net_change_bcf"] is not None else "。")
        )

    weather = summary.get("weather", {})
    if weather:
        lines += [
            "",
            "| ISO 代表城市 | 本月均温 (°F) | 本月 HDD / CDD | 上月 HDD / CDD | 去年同期 HDD / CDD |",
            "| :--- | :---: | :---: | :---: | :---: |",
        ]
        for iso in ISO_ORDER:
            w = weather.get(iso)
            if not w:
                continue
            cur = w["cur"]
            prv = w.get("prev")
            yoy = w.get("yoy")
            lines.append(
                f"| **{ISO_INFO[iso]['label']}** ({w['city']}) | {fmt(cur['avg_f'], 1)} | "
                f"{fmt(cur['hdd'], 0)} / {fmt(cur['cdd'], 0)} | "
                f"{(fmt(prv['hdd'], 0) + ' / ' + fmt(prv['cdd'], 0)) if prv else '—'} | "
                f"{(fmt(yoy['hdd'], 0) + ' / ' + fmt(yoy['cdd'], 0)) if yoy else '—'} |"
            )

    lines += [
        "",
        "## 三、 DART 逐时系统性偏差与虚拟交易诊断",
        "",
        "![DART热力图](charts/overview_dart_heatmap.png)",
        "",
        "## 四、 新能源捕获价值与储能（BESS）月度套利测算",
        "",
        "| ISO | 风电捕获价 / 捕获率 | 光伏捕获价 / 捕获率 | BESS TB2 月收益 ($/kW·30d) | BESS TB4 月收益 ($/kW·30d) | 有效测算天数 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for o in summary["overview"]:
        w_str = f"{fmt(o['wind_cap'], 1)} / {fmt(o['wind_cap_pct'], 1, suffix='%')}" if o["wind_cap"] is not None else "—"
        s_str = f"{fmt(o['solar_cap'], 1)} / {fmt(o['solar_cap_pct'], 1, suffix='%')}" if o["solar_cap"] is not None else "—"
        lines.append(
            f"| **{o['label']}** | {w_str} | {s_str} | {fmt(o['tb2_30d'], 2)} | {fmt(o['tb4_30d'], 2)} | {o['tb_days']} |"
        )

    lines += [
        "",
        "![风光捕获率与BESS套利](charts/overview_capture_bess.png)",
        "",
        "## 五、 空间阻塞基差与能源结构演变",
        "",
        "| ISO | 监测基差对 | 本月均基差 ($/MWh) | 上月均基差 | 基差波动率 (Std) | 主力能源占比 |",
        "| :--- | :--- | :---: | :---: | :---: | :--- |",
    ]
    for o in summary["overview"]:
        b = summary["isos"][o["iso"]].get("basis", {})
        mix = summary["isos"][o["iso"]].get("fuel_mix", {})
        top_mix = "、".join(f"{k} {v:.0f}%" for k, v in list((mix.get("share_pct") or {}).items())[:3]) or "—"
        lines.append(
            f"| **{o['label']}** | {b.get('pair', '—')} | {fmt(b.get('cur_avg'), 2, True)} | "
            f"{fmt(b.get('prev_avg'), 2, True)} | {fmt(b.get('cur_std'), 2)} | {top_mix} |"
        )

    lines += [
        "",
        "![区域阻塞基差箱线图](charts/overview_basis_box.png)",
        "![月度电源结构](charts/overview_mix_mom.png)",
        "",
        "## 六、 七大 ISO 月度分时走势详图",
        "",
    ]
    for iso in ISO_ORDER:
        d = summary["isos"][iso]
        lines += [
            f"### {d['label']}（{d['name_cn']}）",
            f"- **月度数据覆盖**：RT {d['rt']['days'] if d['rt'] else 0} 天 / {d['rt']['hours'] if d['rt'] else 0} 小时；"
            + (f"2×16 周末峰时均价 **{fmt(d['rt']['b2x16'], 2)} $/MWh**。" if d.get("rt") else "暂缺实时电价。"),
            "",
            f"![{d['label']}月度走势](charts/{iso}_monthly.png)",
            "",
        ]
    return "\n".join(lines) + "\n"


def build(args):
    month_str = args.month
    cur_s, cur_e, prev_s, prev_e = month_bounds(month_str)
    prev_m = prev_s[:7]
    out = args.out or os.path.join("reports", "monthly", month_str)
    os.makedirs(os.path.join(out, "charts"), exist_ok=True)
    family = setup_fonts()

    pr = load_all_months(args.data, prev_s, "prices.csv", ["iso", "market", "location", "interval_start_utc"])
    asp = load_all_months(args.data, prev_s, "as_prices.csv", ["iso", "market", "product", "zone", "interval_start_utc"])
    ld = load_all_months(args.data, prev_s, "load.csv", ["iso", "kind", "interval_start_utc"])
    fm = load_all_months(args.data, prev_s, "fuel_mix.csv", ["iso", "fuel", "interval_start_utc"])
    gas = load_all_months(args.data, prev_s, "gas_prices.csv", ["source", "hub", "day"], has_he=False)

    if len(fm):
        fm["group"] = fm["fuel"].map(fuel_group)
    if len(asp):
        lab = asp["product"].map(as_label)
        asp["label"] = [x[0] for x in lab]
        asp = asp[asp["label"].notna()]

    # External macro context (best-effort)
    weather = {} if args.no_external else fetch_weather_hdd_cdd(cur_s, cur_e, prev_s, prev_e)
    nuclear = None if args.no_external else fetch_nrc_nuclear(cur_s, cur_e, prev_s, prev_e)
    eia_stor = None if args.no_external else fetch_eia_storage(cur_s, cur_e)

    # Monthly gas averages
    hh_cur = gas[(gas.hub == "Henry_Hub_Spot") & (gas.day >= cur_s) & (gas.day <= cur_e)]["value"].mean() if len(gas) else np.nan
    ca_cur = gas[(gas.hub == "CAISO_ALL_MEDIAN") & (gas.day >= cur_s) & (gas.day <= cur_e)]["value"].mean() if len(gas) else np.nan

    summary = {
        "month": month_str, "prev_month": prev_m,
        "cur_span": [cur_s, cur_e], "prev_span": [prev_s, prev_e],
        "generated_at_bj": (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M"),
        "chart_font": family,
        "weather": weather, "nuclear_fleet": nuclear, "eia_gas_storage": eia_stor,
        "isos": {}, "overview": [], "highlights": [],
    }

    pdc_series, basis_series, mix_chart_rows = {}, {}, []
    dart_mat = pd.DataFrame(index=ISO_ORDER, columns=list(range(1, 25)), dtype=float)

    for iso in ISO_ORDER:
        info = ISO_INFO[iso]
        main_hub = HUBS[iso][0]
        pr_iso = pr[pr.iso == iso]
        rt_cur = block_stats(pr_iso, "RT", main_hub, cur_s, cur_e)
        rt_prv = block_stats(pr_iso, "RT", main_hub, prev_s, prev_e)
        da_cur = block_stats(pr_iso, "DA", main_hub, cur_s, cur_e)

        rt_sub = pr_iso[(pr_iso.market == "RT") & (pr_iso.location == main_hub) & (pr_iso.day >= cur_s) & (pr_iso.day <= cur_e)]
        da_sub = pr_iso[(pr_iso.market == "DA") & (pr_iso.location == main_hub) & (pr_iso.day >= cur_s) & (pr_iso.day <= cur_e)]
        if len(rt_sub):
            pdc_series[iso] = rt_sub["value"].dropna().values

        # DART hourly matrix
        dart_m = pd.merge(
            da_sub[["day", "he", "value"]], rt_sub[["day", "he", "value"]],
            on=["day", "he"], suffixes=("_da", "_rt"),
        ).dropna()
        dart_avg = r((dart_m["value_da"] - dart_m["value_rt"]).mean()) if len(dart_m) else None
        if len(dart_m):
            by_he = (dart_m["value_da"] - dart_m["value_rt"]).groupby(dart_m["he"]).mean()
            for he_k, val in by_he.items():
                if 1 <= int(he_k) <= 24:
                    dart_mat.loc[iso, int(he_k)] = val

        # BESS TB2 / TB4
        tb2_m, tb2_30, tb_days = bess_tb_arbitrage(rt_sub, 2)
        tb4_m, tb4_30, _ = bess_tb_arbitrage(rt_sub, 4)

        # Basis spread
        h_a, h_b, pair_lbl = BASIS_PAIRS[iso]
        def _basis_df(s_d, e_d):
            sa = pr_iso[(pr_iso.market == "RT") & (pr_iso.location == h_a) & (pr_iso.day >= s_d) & (pr_iso.day <= e_d)].set_index("ts")["value"]
            sb = pr_iso[(pr_iso.market == "RT") & (pr_iso.location == h_b) & (pr_iso.day >= s_d) & (pr_iso.day <= e_d)].set_index("ts")["value"]
            m = pd.concat([sa, sb], axis=1, keys=["a", "b"]).dropna()
            return m["a"] - m["b"]
        b_cur_s = _basis_df(cur_s, cur_e)
        b_prv_s = _basis_df(prev_s, prev_e)
        if len(b_cur_s):
            basis_series[f"{info['label']}\n{pair_lbl}"] = b_cur_s.values

        # Load & forecast error
        ld_iso = ld[ld.iso == iso]
        ld_c = ld_iso[(ld_iso.kind == "actual") & (ld_iso.day >= cur_s) & (ld_iso.day <= cur_e)]["value"].dropna()
        ld_p = ld_iso[(ld_iso.kind == "actual") & (ld_iso.day >= prev_s) & (ld_iso.day <= prev_e)]["value"].dropna()
        ld_avg = r(ld_c.mean(), 0) if len(ld_c) else None
        ld_p_avg = r(ld_p.mean(), 0) if len(ld_p) else None

        # Fuel Mix & Capture Price
        fm_iso = fm[(fm.iso == iso) & (fm.day >= cur_s) & (fm.day <= cur_e)]
        mix_shares = {}
        wind_cap, solar_cap = None, None
        if len(fm_iso):
            by_g = fm_iso.groupby("group")["value"].mean()
            pos_t = by_g[by_g > 0].sum()
            mix_shares = {k: r(v / pos_t * 100, 1) for k, v in by_g.sort_values(ascending=False).items() if v > 0 and pos_t > 0}
            atc_v = rt_cur["atc"] if rt_cur else None
            wind_cap = capture_metrics(rt_sub, fm_iso, "风电", atc_v)
            solar_cap = capture_metrics(rt_sub, fm_iso, "光伏", atc_v)
        mix_chart_rows.append({"iso": iso, "label": info["label"], "share_pct": mix_shares})

        # IHR
        g_ref = ca_cur if (iso == "CAISO" and pd.notna(ca_cur)) else hh_cur
        ihr = r(rt_cur["atc"] / g_ref, 2) if (rt_cur and pd.notna(g_ref) and g_ref > 0) else None

        rt_mom = pct(rt_cur["atc"] if rt_cur else None, rt_prv["atc"] if rt_prv else None)
        ld_mom = pct(ld_avg, ld_p_avg)
        summary["isos"][iso] = {
            "label": info["label"], "name_cn": info["cn"], "main_hub": HUB_LABELS.get(main_hub, main_hub),
            "rt": rt_cur, "rt_prev": rt_prv, "da": da_cur, "rt_mom_pct": rt_mom, "dart_avg": dart_avg,
            "bess": {"tb2_month": tb2_m, "tb2_30d": tb2_30, "tb4_month": tb4_m, "tb4_30d": tb4_30, "days": tb_days},
            "capture": {"wind": wind_cap, "solar": solar_cap},
            "basis": {"pair": pair_lbl, "cur_avg": r(b_cur_s.mean()) if len(b_cur_s) else None,
                      "prev_avg": r(b_prv_s.mean()) if len(b_prv_s) else None,
                      "cur_std": r(b_cur_s.std()) if len(b_cur_s) > 1 else None},
            "fuel_mix": {"share_pct": mix_shares},
            "load": {"avg_mw": ld_avg, "peak_mw": r(ld_c.max(), 0) if len(ld_c) else None, "mom_pct": ld_mom},
            "ihr": ihr,
        }
        summary["overview"].append({
            "iso": iso, "label": info["label"], "main_hub": HUB_LABELS.get(main_hub, main_hub),
            "rt_atc": rt_cur["atc"] if rt_cur else None,
            "rt_mom_pct": rt_mom,
            "rt_b5x16": rt_cur["b5x16"] if rt_cur else None,
            "rt_b7x8": rt_cur["b7x8"] if rt_cur else None,
            "rt_p95": rt_cur["p95"] if rt_cur else None,
            "rt_p5": rt_cur["p5"] if rt_cur else None,
            "rt_neg_h": rt_cur["neg_hours"] if rt_cur else None,
            "rt_neg_pct": rt_cur["neg_pct"] if rt_cur else None,
            "rt_spike_h": rt_cur["spike_100_hours"] if rt_cur else None,
            "dart_avg": dart_avg, "ihr": ihr,
            "load_avg_mw": ld_avg, "load_mom_pct": ld_mom,
            "wind_cap": wind_cap["capture_price"] if wind_cap else None,
            "wind_cap_pct": wind_cap["capture_ratio_pct"] if wind_cap else None,
            "solar_cap": solar_cap["capture_price"] if solar_cap else None,
            "solar_cap_pct": solar_cap["capture_ratio_pct"] if solar_cap else None,
            "tb2_30d": tb2_30, "tb4_30d": tb4_30, "tb_days": tb_days,
        })

        chart_iso_monthly(
            iso, pr_iso[(pr_iso.day >= cur_s) & (pr_iso.day <= cur_e)], fm_iso,
            ld_iso[(ld_iso.day >= cur_s) & (ld_iso.day <= cur_e)], main_hub, month_str,
            os.path.join(out, "charts", f"{iso}_monthly.png"),
        )

    # Auto highlights
    valid_rt = [o for o in summary["overview"] if o["rt_atc"] is not None]
    if valid_rt:
        hi = max(valid_rt, key=lambda x: x["rt_atc"])
        lo = min(valid_rt, key=lambda x: x["rt_atc"])
        summary["highlights"].append(
            f"**价格格局**：{month_str} 全美月均 RT 电价最高为 **{hi['label']}**（{hi['rt_atc']:.2f} $/MWh），最低为 **{lo['label']}**（{lo['rt_atc']:.2f} $/MWh）。"
        )
    tb_valid = [o for o in summary["overview"] if o["tb4_30d"] is not None]
    if tb_valid:
        top_b = max(tb_valid, key=lambda x: x["tb4_30d"])
        summary["highlights"].append(
            f"**储能套利空间**：本月 4 小时储能理论套利收益最高出现在 **{top_b['label']}**（折合 **{top_b['tb4_30d']:.2f} $/kW·30天**，按 85% RTE 计）。"
        )
    cap_low = [f"{o['label']}光伏({o['solar_cap_pct']:.0f}%)" for o in summary["overview"] if o["solar_cap_pct"] and o["solar_cap_pct"] < 80]
    cap_low += [f"{o['label']}风电({o['wind_cap_pct']:.0f}%)" for o in summary["overview"] if o["wind_cap_pct"] and o["wind_cap_pct"] < 80]
    if cap_low:
        summary["highlights"].append(f"**新能源捕获折价**：本月捕获率低于 80%（同类吞噬或阻塞压价明显）的品种：{'、'.join(cap_low)}。")

    chart_monthly_blocks(summary["overview"], month_str, os.path.join(out, "charts", "overview_monthly_blocks.png"))
    chart_pdc(pdc_series, month_str, os.path.join(out, "charts", "overview_pdc.png"))
    chart_dart_heatmap(dart_mat, month_str, os.path.join(out, "charts", "overview_dart_heatmap.png"))
    chart_capture_bess(summary["overview"], month_str, os.path.join(out, "charts", "overview_capture_bess.png"))
    chart_basis_box(basis_series, month_str, os.path.join(out, "charts", "overview_basis_box.png"))
    chart_mix_mom(mix_chart_rows, month_str, os.path.join(out, "charts", "overview_mix_mom.png"))

    with open(os.path.join(out, "monthly_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    md = render_markdown(summary)
    with open(os.path.join(out, "monthly_report.md"), "w", encoding="utf-8") as f:
        f.write(md)
    print(f"monthly report written to {out} | month={month_str} | font={family}")


def default_prev_month() -> str:
    now_bj = datetime.now(timezone.utc) + timedelta(hours=8)
    first_this = now_bj.replace(day=1)
    last_prev = first_this - timedelta(days=1)
    return last_prev.strftime("%Y-%m")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--month", default=default_prev_month(), help="Target month YYYY-MM (default: previous month)")
    ap.add_argument("--out", default="", help="Output directory (default: reports/monthly/<YYYY-MM>)")
    ap.add_argument("--no-external", action="store_true", help="Skip Open-Meteo/NRC/EIA external calls")
    args = ap.parse_args()
    build(args)


if __name__ == "__main__":
    main()