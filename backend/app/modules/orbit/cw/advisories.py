"""空间天气预警播报接入（NOAA SWPC / NASA DONKI / D-RAP / OVATION 极区活动）。

只在真实模式调用；每个来源独立磁盘缓存（cache_dir/advisories/<key>.json），失败回退旧缓存。
输出纯数据结构，由 service 映射为 schemas.AdvisoriesResponse。
"""
from __future__ import annotations

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .util import UpstreamError, dump_json, http_get, iso_z

logger = logging.getLogger("soads.orbit")

SWPC_BASE = "https://services.swpc.noaa.gov"
SWPC_ALERTS_URL = f"{SWPC_BASE}/products/alerts.json"
SWPC_SCALES_URL = f"{SWPC_BASE}/products/noaa-scales.json"
SWPC_KP_FORECAST_URL = f"{SWPC_BASE}/products/noaa-planetary-k-index-forecast.json"
SWPC_3DAY_URL = f"{SWPC_BASE}/text/3-day-forecast.txt"
SWPC_DRAP_URL = f"{SWPC_BASE}/text/drap_global_frequencies.txt"
SWPC_AURORA_URL = f"{SWPC_BASE}/json/ovation_aurora_latest.json"
DONKI_BASE = "https://ccmc.gsfc.nasa.gov/DONKI-API/get"
DONKI_OLD_BASE = "https://api.nasa.gov/DONKI"

SWPC_ALERTS_PAGE = "https://www.swpc.noaa.gov/products/alerts-watches-and-warnings"
SWPC_SCALES_PAGE = "https://www.swpc.noaa.gov/products/noaa-scales-explanation"
SWPC_FORECAST_PAGE = "https://www.swpc.noaa.gov/products/3-day-forecast"
SWPC_DRAP_PAGE = "https://www.swpc.noaa.gov/products/d-region-absorption-predictions-d-rap"
SWPC_AURORA_PAGE = "https://www.swpc.noaa.gov/products/aurora-30-minute-forecast"

_CATEGORY_LABELS = {
    "geomagnetic": "地磁暴（G 级）",
    "radiation": "太阳辐射风暴（S 级）",
    "radio_blackout": "无线电中断（R 级）",
    "radiation_belt": "高能电子/辐射带",
    "polar": "极区吸收/极光",
    "solar_flare": "太阳耀斑",
    "solar_radio": "太阳射电爆发",
    "cme": "日冕物质抛射（CME）",
    "high_speed_stream": "高速太阳风",
    "other": "空间天气通报",
}

_ORBIT_IMPACT = {
    "geomagnetic": "地磁扰动加热热层→LEO 大气密度与阻力增大、轨道衰减加快；高纬电离层扰动影响测控/导航信号。",
    "radiation": "高能质子通量升高→星上电子器件单粒子翻转/总剂量风险增大，星敏感器噪声上升。",
    "radio_blackout": "电离层 D 层吸收增强→短波/测控链路信噪比下降、通信中断风险。",
    "radiation_belt": "高能电子通量增强→GEO/MEO 卫星深层介质充电与放电风险上升。",
    "polar": "极区电离层吸收/极光增强→极轨测控与高频链路衰减，极区热层密度变化影响轨道衰减。",
    "solar_flare": "X 射线耀斑→日照侧电离层吸收与链路扰动；可能伴随 CME/质子事件。",
    "solar_radio": "太阳射电爆发→测控/导航接收机噪声抬升，可能短时影响跟踪。",
    "cme": "日冕物质抛射→可能引发地磁暴与热层密度上升，LEO 衰减与轨道预报误差增大。",
    "high_speed_stream": "高速太阳风→持续地磁扰动与热层加热，低轨阻力增大。",
    "other": "关注空间天气对轨道衰减与星上电子设备的影响。",
}

_MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
_ACTION_RE = re.compile(
    r"^(ALERT|WARNING|EXTENDED WARNING|WATCH|SUMMARY|CANCEL WARNING|CANCEL WATCH|CANCEL ALERT|"
    r"CONTINUED ALERT|EXTENDED ALERT|CONTINUED WARNING):\s*(.+)$"
)
_ACTION_LABELS = {
    "ALERT": "警报", "WARNING": "预警", "EXTENDED WARNING": "延长预警", "WATCH": "关注",
    "SUMMARY": "摘要", "CANCEL WARNING": "取消预警", "CANCEL WATCH": "取消关注",
    "CANCEL ALERT": "取消警报", "CONTINUED ALERT": "持续警报", "EXTENDED ALERT": "延长警报",
    "CONTINUED WARNING": "持续预警",
}


def _parse_iso(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    if " " in text and "T" not in text:
        text = text.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0)


def _parse_swpc_stamp(value: Any) -> datetime | None:
    """SWPC 时间：'2026 Dec 24 2046 UTC' / '2026-12-25 00:58 UTC'。"""
    if not value:
        return None
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})", str(value))
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                            int(m.group(4)), int(m.group(5)), tzinfo=timezone.utc)
        except ValueError:
            return None
    m = re.search(r"(\d{4})\s+([A-Za-z]{3})\s+(\d{1,2})\s+(\d{2})(\d{2})", str(value))
    if not m:
        return None
    month = _MONTHS.get(m.group(2)[:3].title())
    if not month:
        return None
    try:
        return datetime(int(m.group(1)), month, int(m.group(3)), int(m.group(4)), int(m.group(5)),
                        tzinfo=timezone.utc)
    except ValueError:
        return None


def _scale_severity(letter: str, scale: int) -> str:
    if scale <= 0:
        return "info"
    if letter == "G":
        return "critical" if scale >= 4 else "warning" if scale >= 2 else "watch"
    if letter == "S":
        return "critical" if scale >= 4 else "warning" if scale >= 2 else "watch"
    if letter == "R":
        return "critical" if scale >= 4 else "warning" if scale >= 3 else "watch" if scale == 2 else "info"
    return "info"


def _classify_swpc(product_id: str, message: str) -> str:
    pid = str(product_id or "").upper()
    up = message.upper()
    if pid.startswith(("K0", "A20")):
        return "geomagnetic"
    if pid.startswith("EF"):
        return "radiation_belt"
    if pid.startswith("TI"):
        return "solar_radio"
    if "POLAR CAP ABSORPTION" in up or re.search(r"\bPCA\b", up):
        return "polar"
    if "GEOMAGNETIC" in up or "K-INDEX" in up:
        return "geomagnetic"
    if "SOLAR RADIATION STORM" in up or "PROTON" in up:
        return "radiation"
    if "RADIO BLACKOUT" in up or "X-RAY" in up:
        return "radio_blackout"
    if "ELECTRON" in up:
        return "radiation_belt"
    if "CORONAL MASS EJECTION" in up or re.search(r"\bCME\b", up):
        return "cme"
    if "FLARE" in up:
        return "solar_flare"
    if "HIGH SPEED STREAM" in up:
        return "high_speed_stream"
    return "other"


def _extract_scale(message: str) -> str | None:
    m = re.search(r"Noaa Scale:\s*([GSR][1-5])", message, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    m = re.search(r"\b([GSR][1-5])\b", message)
    return m.group(1).upper() if m else None


_G_SCALE_CN = {1: "G1 小地磁暴", 2: "G2 中等地磁暴", 3: "G3 强地磁暴", 4: "G4 严重地磁暴", 5: "G5 极强地磁暴"}


def _parse_action_prefix(text: str) -> tuple[str | None, str]:
    raw = str(text or "").replace("\n", " ").strip()
    m = _ACTION_RE.match(raw)
    if m:
        return m.group(1), m.group(2).strip()
    return None, raw


def swpc_cn_title(text: str, action: str | None = None, scale: str | None = None) -> str:
    """把 SWPC 官方英文标题/摘要转成简洁中文（系统整理，非官方翻译）；无法识别时保留原文。"""
    if action is None:
        action, body = _parse_action_prefix(text)
    else:
        body = str(text or "").replace("\n", " ").strip()
    raw = body or str(text or "").strip()
    up = raw.upper()
    act = str(action or "").upper()
    m = re.search(r"K-INDEX OF\s*(\d)", up)
    if m:
        k = int(m.group(1))
        if k >= 5:
            g = scale.upper() if scale and re.match(r"^G[1-5]$", scale.upper()) else f"G{min(5, k - 4)}"
            gtxt = _G_SCALE_CN.get(int(g[1]), "地磁暴")
            if "EXPECTED" in up or "PREDICTED" in up:
                return f"预计地磁 K 指数达到 {k}（{gtxt}）"
            return f"地磁 K 指数达到 {k}（{gtxt}）"
        if act in ("WARNING", "EXTENDED WARNING", "WATCH") or "EXPECTED" in up:
            return f"预计地磁 K 指数达到 {k}（活跃，未达地磁暴阈值）"
        return f"地磁 K 指数 {k}（活跃，未达地磁暴阈值）"
    if "ELECTRON" in up and ("2MEV" in up or "2 MEV" in up or "1,000PFU" in up or "1000PFU" in up or "ELECTRON" in up):
        return "≥2 MeV 高能电子通量超过 1,000 pfu（同步轨道辐射带增强）"
    if "TYPE II RADIO" in up:
        return "太阳 II 型射电暴（CME 驱动激波）"
    m2 = re.search(r"STORM CATEGORY\s+(G[1-5])\s+PREDICTED", up)
    if m2:
        g = m2.group(1)
        return f"预测发生 {_G_SCALE_CN.get(int(g[1]), g)}"
    if "10MEV" in up or "10 MEV" in up:
        if "PROTON" in up:
            return "≥10 MeV 质子通量升高（太阳辐射风暴风险）"
    if "SOLAR RADIATION STORM" in up or "RADIATION STORM" in up:
        return "太阳辐射风暴（高能质子增强）"
    if "RADIO BLACKOUT" in up:
        return "无线电中断（电离层吸收增强）"
    if "HIGH SPEED STREAM" in up:
        return "高速太阳风事件"
    if "CORONAL MASS EJECTION" in up:
        return "日冕物质抛射（CME）"
    return raw


def swpc_cn_summary(text: str, action: str | None = None, scale: str | None = None) -> str:
    """官方 SWPC 通报的中文通俗释义（不改动事实、不夸大；与官方原文并列展示）。"""
    if action is None:
        action, body = _parse_action_prefix(text)
    else:
        body = str(text or "").replace("\n", " ").strip()
    raw = body or str(text or "").strip()
    up = raw.upper()
    act = str(action or "").upper()
    act_cn = _ACTION_LABELS.get(act, "通报")
    title_cn = swpc_cn_title(raw, action=action, scale=scale)
    if title_cn == raw:
        return f"NOAA SWPC 官方{act_cn}（英文原文）：{raw}。完整内容与最新状态请以 NOAA SWPC 官网为准。"
    m = re.search(r"K-INDEX OF\s*(\d)", up)
    if m:
        k = int(m.group(1))
        if k >= 5:
            effect = ("这是官方地磁暴警报：地磁扰动加热热层，使低轨大气阻力/轨道衰减加快，"
                      "并可能扰动高纬电离层与测控/导航链路。")
        elif k == 4:
            effect = "属于地磁活跃预判，通常影响较小；请继续关注是否升级为 Kp≥5 的地磁暴。"
        else:
            effect = "地磁活动略有增强，通常对轨道影响较小。"
    elif "ELECTRON" in up:
        effect = "高能电子通量增强会提高 GEO/MEO 卫星深层介质充电与电子器件风险。"
    elif "TYPE II RADIO" in up:
        effect = "II 型射电暴常由 CME 驱动的激波产生，并不等同于地磁暴；需结合 CME 速度与太阳风监测判断。"
    elif "10MEV" in up or "10 MEV" in up or "RADIATION STORM" in up:
        effect = "高能质子增强会提高星上电子器件单粒子效应与极区电离层吸收风险。"
    elif "STORM CATEGORY" in up:
        effect = "预测地磁暴：关注热层密度上升导致的 LEO 轨道衰减加快与电离层链路扰动。"
    elif "RADIO BLACKOUT" in up:
        effect = "电离层 D 层吸收增强，可能影响日照侧短波/测控链路。"
    elif "HIGH SPEED STREAM" in up:
        effect = "高速太阳风可能带来持续地磁扰动与热层加热，低轨阻力增大。"
    elif "CORONAL MASS EJECTION" in up:
        effect = "日冕物质抛射可能引发地磁暴，需关注后续太阳风与地磁响应。"
    else:
        effect = "请结合官方原文与后续通报判断影响。"
    return f"NOAA SWPC 官方{act_cn}：{title_cn}。{effect}"


def parse_swpc_alerts(raw: list[dict], now: datetime, days: int = 7) -> list[dict]:
    """解析 SWPC alerts.json（最新在前）为统一播报条目；保留近 days 天。"""
    cutoff = now - timedelta(days=days)
    items: list[dict] = []
    for rec in raw or []:
        if not isinstance(rec, dict):
            continue
        message = str(rec.get("message") or "")
        product_id = str(rec.get("product_id") or "")
        issued = _parse_iso(str(rec.get("issue_datetime") or "").strip()) or _parse_swpc_stamp(message)
        if issued is None or issued < cutoff:
            continue
        lines = [ln.strip() for ln in message.splitlines() if ln.strip()]
        action, text, action_idx = "NOTICE", lines[0] if lines else "空间天气通报", -1
        for idx, line in enumerate(lines):
            m = _ACTION_RE.match(line)
            if m:
                action, text, action_idx = m.group(1), m.group(2).strip(), idx
                break
        category = _classify_swpc(product_id, message)
        scale = _extract_scale(message)
        scale_int = int(scale[1]) if scale else 0
        if action in ("SUMMARY", "CANCEL WARNING", "CANCEL WATCH", "CANCEL ALERT"):
            severity = "info"
        elif action == "WATCH":
            severity = _scale_severity(scale[0], scale_int) if scale else "info"
        elif category == "solar_radio" and not scale:
            severity = "info"
        elif scale:
            severity = _scale_severity(scale[0], scale_int)
        elif "K-index of 4" in text:
            severity = "info"
        elif "ALERT" in action:
            severity = "watch"
        elif "WARNING" in action:
            severity = "warning"
        else:
            severity = "info"
        valid_to = None
        m_valid = re.search(r"(?:Now Valid Until|Valid To):\s*([^\r\n]+)", message)
        if m_valid:
            valid_to = _parse_swpc_stamp(m_valid.group(1))
        detail_lines = []
        for line in lines[action_idx + 1:] if action_idx >= 0 else lines:
            if line.startswith(("Space Weather Message Code", "Serial Number", "Issue Time")):
                continue
            if len(line) > 160:
                line = line[:158] + "…"
            detail_lines.append(line)
        summary = "；".join(detail_lines)[:300] or None
        active = False
        if action not in ("SUMMARY", "CANCEL WARNING", "CANCEL WATCH", "CANCEL ALERT"):
            if valid_to is not None:
                active = valid_to >= now
            else:
                active = (now - issued) <= timedelta(hours=24)
        items.append({
            "id": f"swpc:{product_id}:{iso_z(issued)}",
            "source_key": "noaa_swpc", "source_name": "NOAA SWPC",
            "category": category, "category_label": _CATEGORY_LABELS.get(category, "空间天气通报"),
            "action_label": _ACTION_LABELS.get(action, action.title()),
            "title": text[:120],
            "title_cn": swpc_cn_title(text, action=action, scale=scale)[:160],
            "summary": summary,
            "summary_cn": swpc_cn_summary(text, action=action, scale=scale)[:400],
            "severity": severity,
            "issued_at_utc": issued,
            "valid_to_utc": valid_to,
            "noaa_scale": scale,
            "orbit_impact": _ORBIT_IMPACT.get(category),
            "source_url": SWPC_ALERTS_PAGE,
            "is_active": active,
        })
    items.sort(key=lambda x: x["issued_at_utc"], reverse=True)
    return items[:80]


def _int_or_none(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def parse_swpc_scales(raw: dict, now: datetime) -> list[dict]:
    """noaa-scales.json：-1=昨日观测、0=当前、1..3=未来 3 天；R/S/G 等级与概率。"""
    out: list[dict] = []
    if not isinstance(raw, dict):
        return out
    for key, kind in (("-1", "observed"), ("0", "current"), ("1", "forecast"), ("2", "forecast"), ("3", "forecast")):
        rec = raw.get(key)
        if not isinstance(rec, dict):
            continue
        day = _parse_iso(str(rec.get("DateStamp") or "").strip()) or now
        entry: dict[str, Any] = {"day_utc": day.replace(hour=0, minute=0, second=0), "kind": kind}
        for letter in ("R", "S", "G"):
            part = rec.get(letter) if isinstance(rec.get(letter), dict) else {}
            scale = _int_or_none(part.get("Scale"))
            entry[f"{letter.lower()}_scale"] = scale
            entry[f"{letter.lower()}_text"] = part.get("Text")
            entry[f"{letter.lower()}_severity"] = _scale_severity(letter, scale or 0)
        r_part = rec.get("R") if isinstance(rec.get("R"), dict) else {}
        s_part = rec.get("S") if isinstance(rec.get("S"), dict) else {}
        entry["r_minor_prob_pct"] = _int_or_none(r_part.get("MinorProb"))
        entry["r_major_prob_pct"] = _int_or_none(r_part.get("MajorProb"))
        entry["s_prob_pct"] = _int_or_none(s_part.get("Prob"))
        out.append(entry)
    return out


def parse_swpc_kp_forecast(raw: list[dict]) -> list[dict]:
    out: list[dict] = []
    for rec in raw or []:
        if not isinstance(rec, dict):
            continue
        t = _parse_iso(str(rec.get("time_tag") or "").strip())
        try:
            kp = float(rec.get("kp"))
        except (TypeError, ValueError):
            continue
        if t is None:
            continue
        status = str(rec.get("observed") or "observed").lower()
        if status not in ("observed", "estimated", "predicted"):
            status = "predicted"
        out.append({"time_utc": t, "kp": round(kp, 2), "status": status})
    out.sort(key=lambda x: x["time_utc"])
    return out


def parse_forecast_text(text: str) -> tuple[datetime | None, str]:
    """NOAA 3 天预报文本：解析 Issued 时间并截断（保留完整预报要点）。"""
    issued = None
    m = re.search(r":Issued:\s*([^\r\n]+)", text or "")
    if m:
        issued = _parse_swpc_stamp(m.group(1))
    body = (text or "").strip()
    return issued, body[:6000]


def parse_drap(text: str) -> dict:
    """D-RAP 全球最高受影响频率（HAF, MHz）表：解析表头信息与全球/南北极区最大值。"""
    out: dict[str, Any] = {
        "drap_valid_at_utc": None, "drap_xray_message": None, "drap_proton_message": None,
        "drap_recovery_time": None, "drap_max_haf_mhz": None,
        "drap_north_polar_max_haf_mhz": None, "drap_south_polar_max_haf_mhz": None,
    }
    if not text:
        return out
    m = re.search(r"Product Valid At\s*:\s*([^\r\n]+)", text)
    if m:
        out["drap_valid_at_utc"] = _parse_swpc_stamp(m.group(1))
    for key, pattern in (
        ("drap_xray_message", r"X-RAY Message\s*:\s*([^\r\n]*)"),
        ("drap_proton_message", r"Proton Message\s*:\s*([^\r\n]*)"),
        ("drap_recovery_time", r"Estimated Recovery Time\s*:\s*([^\r\n]*)"),
    ):
        mm = re.search(pattern, text, re.IGNORECASE)
        if mm:
            out[key] = mm.group(1).strip() or None
    max_all = max_n = max_s = 0.0
    for line in text.splitlines():
        if "|" not in line:
            continue
        left, right = line.split("|", 1)
        try:
            lat = int(left.strip())
            vals = [float(x) for x in right.split() if x]
        except ValueError:
            continue
        if not vals:
            continue
        row_max = max(vals)
        max_all = max(max_all, row_max)
        if lat >= 60:
            max_n = max(max_n, row_max)
        elif lat <= -60:
            max_s = max(max_s, row_max)
    out["drap_max_haf_mhz"] = round(max_all, 2)
    out["drap_north_polar_max_haf_mhz"] = round(max_n, 2)
    out["drap_south_polar_max_haf_mhz"] = round(max_s, 2)
    return out


def parse_ovation(raw: dict) -> dict:
    """OVATION 极光 30 分钟预报：北/南半球最大概率、极区（|lat|≥60°）≥10% 格点占比与赤道向边界。"""
    out: dict[str, Any] = {
        "aurora_observed_at_utc": None, "aurora_forecast_at_utc": None,
        "north_max_prob_pct": None, "south_max_prob_pct": None,
        "north_equatorward_lat_deg": None, "south_equatorward_lat_deg": None,
        "polar_ge10_cell_pct": None,
    }
    if not isinstance(raw, dict):
        return out
    out["aurora_observed_at_utc"] = _parse_iso(raw.get("Observation Time"))
    out["aurora_forecast_at_utc"] = _parse_iso(raw.get("Forecast Time"))
    coords = raw.get("coordinates") or []
    north_max = south_max = 0
    north_boundary: int | None = None
    south_boundary: int | None = None
    polar_total = polar_ge10 = 0
    for pt in coords:
        if not isinstance(pt, (list, tuple)) or len(pt) < 3:
            continue
        try:
            lat = int(pt[1])
            prob = int(pt[2])
        except (TypeError, ValueError):
            continue
        if lat >= 0:
            north_max = max(north_max, prob)
            if prob >= 10 and (north_boundary is None or lat < north_boundary):
                north_boundary = lat
        else:
            south_max = max(south_max, prob)
            if prob >= 10 and (south_boundary is None or lat > south_boundary):
                south_boundary = lat
        if abs(lat) >= 60:
            polar_total += 1
            if prob >= 10:
                polar_ge10 += 1
    if coords:
        out["north_max_prob_pct"] = north_max
        out["south_max_prob_pct"] = south_max
        out["north_equatorward_lat_deg"] = float(north_boundary) if north_boundary is not None else None
        out["south_equatorward_lat_deg"] = float(south_boundary) if south_boundary is not None else None
        out["polar_ge10_cell_pct"] = round(100.0 * polar_ge10 / polar_total, 1) if polar_total else None
    return out


# --------------------------------------------------------------------------
# NASA DONKI（新 CCMC 无 key API：ccmc.gsfc.nasa.gov/DONKI-API/get/<KIND>）
# --------------------------------------------------------------------------

def _donki_speed_analysis(rec: dict) -> dict:
    analyses = rec.get("cmeAnalyses") or []
    for a in analyses:
        if isinstance(a, dict) and a.get("isMostAccurate"):
            return a
    return analyses[0] if analyses and isinstance(analyses[0], dict) else {}


def _donki_instruments(rec: dict) -> str:
    names = []
    for inst in rec.get("instruments") or []:
        if isinstance(inst, dict) and inst.get("displayName"):
            names.append(str(inst["displayName"]))
    return "、".join(names[:3])


def parse_donki_kind(kind: str, raw: list[dict]) -> list[dict]:
    """把 NASA DONKI 结构化事件转成与 SWPC 统一的播报条目（只保留最近条目，按时间倒序）。"""
    items: list[dict] = []
    for rec in raw or []:
        if not isinstance(rec, dict):
            continue
        kind_u = kind.upper()
        if kind_u == "FLR":
            cls = str(rec.get("classType") or "")
            issued = _parse_iso(rec.get("peakTime") or rec.get("beginTime"))
            if issued is None:
                continue
            sev = "critical" if cls.startswith("X") else "warning" if cls.startswith("M") else "watch" if cls.startswith("C") else "info"
            item_id = str(rec.get("flrID") or rec.get("activityID") or issued.isoformat())
            title = f"{cls or '未知级别'} 级太阳耀斑"
            summary = (f"峰值 {rec.get('peakTime') or '—'} UTC；源区 {rec.get('sourceLocation') or '—'}；"
                       f"活动区 {rec.get('activeRegionNum') or '—'}；仪器 {_donki_instruments(rec) or '—'}")
            cat = "solar_flare"
        elif kind_u == "GST":
            issued = _parse_iso(rec.get("startTime"))
            if issued is None:
                continue
            kps = [float(x.get("kpIndex")) for x in (rec.get("allKpIndex") or [])
                   if isinstance(x, dict) and isinstance(x.get("kpIndex"), (int, float))]
            max_kp = max(kps) if kps else None
            sev = "critical" if (max_kp or 0) >= 7 else "warning" if (max_kp or 0) >= 6 else "watch" if (max_kp or 0) >= 5 else "info"
            scale = None
            if max_kp is not None and max_kp >= 5:
                scale = f"G{min(5, int(max_kp) - 4)}"
            item_id = str(rec.get("gstID") or issued.isoformat())
            title = f"地磁暴（Kp 峰值 {max_kp:.2f}）" if max_kp is not None else "地磁暴"
            summary = (f"起始 {rec.get('startTime')} UTC；Kp 观测 {len(kps)} 次，峰值 {max_kp if max_kp is not None else '—'}"
                       f"（阈值 Kp≥5 判定地磁暴）")
            cat = "geomagnetic"
        elif kind_u == "CME":
            issued = _parse_iso(rec.get("startTime"))
            if issued is None:
                continue
            best = _donki_speed_analysis(rec)
            speed = best.get("speed") if isinstance(best.get("speed"), (int, float)) else None
            half = best.get("halfAngle") if isinstance(best.get("halfAngle"), (int, float)) else None
            ctype = best.get("type") or "—"
            sev = "warning" if speed is not None and speed >= 1500 else "watch" if speed is not None and speed >= 1000 else "info"
            item_id = str(rec.get("activityID") or issued.isoformat())
            title = f"日冕物质抛射（CME，{round(speed)} km/s）" if speed is not None else "日冕物质抛射（CME）"
            summary = (f"起始 {rec.get('startTime')} UTC；{ctype} 型；速度 {speed if speed is not None else '—'} km/s，"
                       f"半角 {half if half is not None else '—'}°；源区 {rec.get('sourceLocation') or '—'}")
            cat = "cme"
            scale = None
        elif kind_u == "HSS":
            issued = _parse_iso(rec.get("eventTime"))
            if issued is None:
                continue
            item_id = str(rec.get("hssID") or issued.isoformat())
            title = "高速太阳风（HSS）"
            summary = f"事件时间 {rec.get('eventTime')} UTC；仪器 {_donki_instruments(rec) or '—'}"
            cat, sev, scale = "high_speed_stream", "info", None
        elif kind_u == "RBE":
            issued = _parse_iso(rec.get("eventTime"))
            if issued is None:
                continue
            item_id = str(rec.get("rbeID") or issued.isoformat())
            title = "辐射带增强（RBE）"
            summary = f"事件时间 {rec.get('eventTime')} UTC；仪器 {_donki_instruments(rec) or '—'}（高能电子充电风险）"
            cat, sev, scale = "radiation_belt", "watch", None
        elif kind_u == "SEP":
            issued = _parse_iso(rec.get("eventTime") or rec.get("beginTime") or rec.get("peakTime"))
            if issued is None:
                continue
            item_id = str(rec.get("sepID") or issued.isoformat())
            title = "太阳高能粒子事件（SEP）"
            summary = f"事件时间 {rec.get('eventTime') or '—'} UTC；仪器 {_donki_instruments(rec) or '—'}"
            cat, sev, scale = "radiation", "warning", None
        else:
            continue
        link = rec.get("link")
        items.append({
            "id": f"donki:{kind_u}:{item_id}",
            "source_key": "nasa_donki", "source_name": "NASA DONKI",
            "category": cat, "category_label": _CATEGORY_LABELS.get(cat, "空间天气通报"),
            "action_label": "事件",
            "title": title[:120],
            "summary": summary[:300],
            "severity": sev,
            "issued_at_utc": issued,
            "valid_to_utc": None,
            "noaa_scale": scale if kind_u == "GST" else None,
            "orbit_impact": _ORBIT_IMPACT.get(cat),
            "source_url": link if isinstance(link, str) and link.startswith("http") else None,
            "is_active": False,
        })
    items.sort(key=lambda x: x["issued_at_utc"], reverse=True)
    limits = {"FLR": 8, "GST": 6, "CME": 8, "HSS": 6, "RBE": 6, "SEP": 6}
    return items[: limits.get(kind.upper(), 6)]


# --------------------------------------------------------------------------
# 带磁盘缓存的取数（失败回退旧缓存）
# --------------------------------------------------------------------------

def _cache_file(cache_dir: Path, key: str) -> Path:
    return Path(cache_dir) / "advisories" / f"{key}.json"


def _cached(cache_dir: Path, key: str, ttl_s: float, fetch: Callable[[], Any],
            force: bool = False) -> tuple[Any, str, float | None]:
    """返回 (data, status, fetched_at_epoch)。status ∈ cache/ok/stale_cache；失败且无缓存抛 UpstreamError。"""
    path = _cache_file(cache_dir, key)
    now_ts = time.time()
    if path.is_file() and not force:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            age = now_ts - float(payload.get("fetched_at") or path.stat().st_mtime)
            if age <= ttl_s and "data" in payload:
                return payload["data"], "cache", float(payload.get("fetched_at") or path.stat().st_mtime)
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass
    try:
        data = fetch()
        dump_json(path, {"fetched_at": now_ts, "data": data})
        return data, "ok", now_ts
    except Exception as exc:  # noqa: BLE001 - 失败回退旧缓存
        if path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if "data" in payload:
                    fetched = float(payload.get("fetched_at") or path.stat().st_mtime)
                    return payload["data"], "stale_cache", fetched
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                pass
        raise UpstreamError(f"预警来源 {key} 获取失败：{type(exc).__name__}") from exc


def _get_json(url: str, timeout: float) -> Any:
    return http_get(url, timeout=timeout, retries=1).json()


def _get_text(url: str, timeout: float) -> str:
    return http_get(url, timeout=timeout, retries=1).text


def _fetch_donki_kind(kind: str, base: str, start: str, end: str, timeout: float,
                      old_api_key: str | None = None) -> list[dict]:
    url = f"{base.rstrip('/')}/{kind}"
    params: dict[str, Any] = {"startDate": start, "endDate": end}
    try:
        r = http_get(url, params=params, timeout=timeout, retries=1)
        data = r.json()
    except Exception:
        if not (old_api_key and old_api_key.strip()):
            raise
        # 兼容旧 api.nasa.gov/DONKI
        r = http_get(f"{DONKI_OLD_BASE}/{kind}", params={**params, "api_key": old_api_key.strip()},
                     timeout=timeout, retries=1)
        data = r.json()
    return data if isinstance(data, list) else []


_PRIORITY_SEV = {"critical": 4, "warning": 3, "watch": 2, "info": 1}
_PRIORITY_ACTION = {
    "警报": 4, "持续警报": 4, "延长警报": 4, "预警": 3, "延长预警": 3, "持续预警": 3,
    "关注": 2, "事件": 1, "摘要": 0,
}
_PRIORITY_CATEGORY = {
    "geomagnetic": 5, "radiation": 5, "radio_blackout": 5, "radiation_belt": 4,
    "polar": 3, "solar_flare": 3, "cme": 2, "solar_radio": 1, "high_speed_stream": 1, "other": 1,
}


def priority_of(item: dict) -> tuple[float, str]:
    """按危害/紧迫度计算优先级：生效中 > 级别 > NOAA 尺度 > 类别影响 > 动作；同日按发布时间。"""
    active = bool(item.get("is_active"))
    sev = str(item.get("severity") or "info")
    scale = str(item.get("noaa_scale") or "")
    scale_n = int(scale[1]) if len(scale) == 2 and scale[1].isdigit() else 0
    cat_w = _PRIORITY_CATEGORY.get(str(item.get("category") or "other"), 1)
    act_w = _PRIORITY_ACTION.get(str(item.get("action_label") or ""), 1)
    score = (100000 if active else 0) + _PRIORITY_SEV.get(sev, 1) * 1000 + scale_n * 80 + cat_w * 10 + act_w * 3
    if not active:
        label = "历史"
    elif sev == "critical":
        label = "最高优先"
    elif sev == "warning":
        label = "重点"
    elif sev == "watch":
        label = "关注"
    else:
        label = "提示"
    return float(score), label


def prioritize_items(items: list[dict]) -> list[dict]:
    """就地写入 priority_score/priority_label、合并生效中同类同级别重复通报，并按优先级 + 发布时间倒序排序。"""
    for it in items:
        score, label = priority_of(it)
        it["priority_score"] = score
        it["priority_label"] = label
    items.sort(key=lambda x: (float(x.get("priority_score") or 0), x["issued_at_utc"].timestamp()), reverse=True)
    # 生效中同一通报（同源/类别/NOAA 尺度/标题）按最新一条合并，避免告警页被重复通报刷屏；历史保留全部
    kept: list[dict] = []
    seen_active: set[tuple[Any, ...]] = set()
    for it in items:
        if it.get("is_active"):
            key = (it.get("source_key"), it.get("category"), it.get("noaa_scale"), it.get("title"))
            if key in seen_active:
                continue
            seen_active.add(key)
        kept.append(it)
    items[:] = kept
    return items


def load_cached(cache_dir: Path, now: datetime, cfg: dict | None = None) -> dict:
    """只读磁盘缓存（不访问网络）：供告警/摘要同步使用；缓存不存在时返回空结构。"""
    cache_dir = Path(cache_dir)
    cfg = cfg or {}

    def _read(key: str) -> Any:
        path = _cache_file(cache_dir, key)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            return payload.get("data")
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return None

    days = int(cfg.get("alerts_days", 7))
    scales = parse_swpc_scales(_read("swpc_scales") or {}, now)
    items = parse_swpc_alerts(_read("swpc_alerts") or [], now, days=days)
    for kind in ("GST", "FLR", "CME", "HSS", "RBE", "SEP"):
        items.extend(parse_donki_kind(kind, _read(f"donki_{kind.lower()}") or []))
    prioritize_items(items)
    return {"scales": scales, "items": items}


def run(cfg: dict, cache_dir: Path, now: datetime, donki_api_key: str | None = None,
        force: bool = False) -> dict:
    """并发获取各预警源（独立缓存），返回 {scales, items, polar, kp_forecast, forecast_text, ...来源状态}。"""
    cache_dir = Path(cache_dir)
    ttl = cfg.get("cache_seconds") or {}
    timeout = float(cfg.get("timeout_s", 20.0))
    days = int(cfg.get("alerts_days", 7))
    donki_days = int(cfg.get("donki_days", 14))
    donki_base = str(cfg.get("donki_base") or DONKI_BASE)
    start = (now.date() - timedelta(days=donki_days)).isoformat()
    end = now.date().isoformat()
    kinds = ("GST", "FLR", "CME", "HSS", "RBE", "SEP")

    jobs: list[tuple[str, str, float, Callable[[], Any]]] = [
        ("swpc_alerts", "NOAA SWPC 警报/预警/关注", float(ttl.get("swpc_alerts", 600)),
         lambda: _get_json(SWPC_ALERTS_URL, timeout)),
        ("swpc_scales", "NOAA SWPC R/S/G 等级", float(ttl.get("swpc_scales", 600)),
         lambda: _get_json(SWPC_SCALES_URL, timeout)),
        ("swpc_kp_forecast", "NOAA SWPC Kp 3 天预报", float(ttl.get("kp_forecast", 1800)),
         lambda: _get_json(SWPC_KP_FORECAST_URL, timeout)),
        ("swpc_3day_forecast", "NOAA SWPC 3 天预报文本", float(ttl.get("forecast_text", 1800)),
         lambda: _get_text(SWPC_3DAY_URL, timeout)),
        ("swpc_drap", "NOAA SWPC D-RAP 极区吸收", float(ttl.get("drap", 600)),
         lambda: _get_text(SWPC_DRAP_URL, timeout)),
        ("swpc_aurora", "NOAA SWPC OVATION 极光预报", float(ttl.get("aurora", 900)),
         lambda: _get_json(SWPC_AURORA_URL, timeout)),
    ]
    for kind in kinds:
        jobs.append((
            f"donki_{kind.lower()}", f"NASA DONKI {kind}", float(ttl.get("donki", 1800)),
            (lambda k=kind: _fetch_donki_kind(k, donki_base, start, end, timeout, donki_api_key)),
        ))

    results: dict[str, tuple[Any, str, float | None]] = {}
    errors: dict[str, str] = {}

    def _job(key: str, ttl_s: float, fetch: Callable[[], Any]):
        try:
            return key, _cached(cache_dir, key, ttl_s, fetch, force=force), None
        except Exception as exc:  # noqa: BLE001
            return key, None, str(exc)[:160]

    with ThreadPoolExecutor(max_workers=6) as ex:
        futures = [ex.submit(_job, key, ttl_s, fetch) for key, _label, ttl_s, fetch in jobs]
        labels = {key: label for key, label, _ttl, _fn in jobs}
        for fut in futures:
            key, ok, err = fut.result()
            if ok is not None:
                results[key] = ok
            else:
                errors[key] = err or "failed"

    source_statuses: list[dict] = []
    for key, label, _ttl, _fn in jobs:
        if key in results:
            _data, status, fetched = results[key]
            source_statuses.append({
                "key": key, "name": labels[key], "status": status,
                "fetched_at_utc": datetime.fromtimestamp(fetched, tz=timezone.utc) if fetched else None,
                "note": None,
            })
        else:
            source_statuses.append({"key": key, "name": labels[key], "status": "failed",
                                    "fetched_at_utc": None, "note": "上游不可达且无旧缓存"})

    if not results:
        raise UpstreamError("空间天气预警来源全部不可用")

    def _data(key: str, default: Any = None) -> Any:
        return results[key][0] if key in results else default

    scales = parse_swpc_scales(_data("swpc_scales", {}), now)
    items = parse_swpc_alerts(_data("swpc_alerts", []), now, days=days)
    for kind in kinds:
        items.extend(parse_donki_kind(kind, _data(f"donki_{kind.lower()}", [])))
    prioritize_items(items)
    kp_forecast = parse_swpc_kp_forecast(_data("swpc_kp_forecast", []))
    forecast_issued, forecast_text = parse_forecast_text(_data("swpc_3day_forecast", "") or "")
    drap = parse_drap(_data("swpc_drap", "") or "")
    aurora = parse_ovation(_data("swpc_aurora", {}) or {})
    polar = {**aurora, **drap}
    return {
        "generated_at_utc": now,
        "scales": scales,
        "items": items[:120],
        "polar": polar,
        "kp_forecast": kp_forecast,
        "forecast_text": forecast_text or None,
        "forecast_issued_at_utc": forecast_issued,
        "source_statuses": source_statuses,
        "donki_window_days": donki_days,
        "alerts_window_days": days,
    }
