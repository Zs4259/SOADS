"""接近事件简报（纯函数）：结构化 JSON 字段 + 中文 Markdown。"""
from __future__ import annotations

OBJECT_TYPE_LABELS = {
    "PAYLOAD": "卫星",
    "DEBRIS": "残骸",
    "ROCKET BODY": "火箭残骸",
    "UNKNOWN": "未知目标",
    "TBA": "待确认目标",
}


def object_type_label(value: str | None) -> str | None:
    if not value:
        return None
    return OBJECT_TYPE_LABELS.get(str(value).upper(), str(value))


def _fmt(v, nd=2, unit=""):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{nd}f}{unit}"
    return f"{v}{unit}"


def build_event_briefing_json(ev: dict, generated_at: str, disclaimer: str) -> dict:
    """接近事件结构化简报（字段名/单位对齐模块 C 需求规格 §7）。"""
    p, s = ev["primary"], ev["secondary"]
    rtn = ev.get("components_rtn_km") or {}
    return {
        "schema_version": "1.0",
        "generated_at": generated_at,
        "event_id": ev["event_id"],
        "primary": {
            "norad_cat_id": int(p["norad"]), "name": p.get("name"), "label": p.get("label"),
            "object_type": "PAYLOAD",
            "epoch_utc": ev.get("primary_epoch_utc"),
            "epoch_age_days": ev.get("primary_epoch_age_days"),
        },
        "secondary": {
            "norad_cat_id": int(s["norad"]), "name": s.get("name"),
            "cospar_id": s.get("object_id"), "group": s.get("group"),
            "object_type": s.get("object_type"),
            "epoch_utc": ev.get("secondary_epoch_utc"),
            "epoch_age_days": ev.get("secondary_epoch_age_days"),
        },
        "tca_utc": ev["tca_utc"],
        "miss_distance_km": ev["miss_distance_km"],
        "relative_speed_kms": ev["relative_speed_kms"],
        "components_km": {
            "radial": rtn.get("radial"), "in_track": rtn.get("in_track"),
            "cross_track": rtn.get("cross_track"),
        },
        "risk_level": ev["level"],
        "risk_level_label": ev.get("level_label"),
        "thresholds": {"red_km": ev.get("levels_km", {}).get("red"),
                       "orange_km": ev.get("levels_km", {}).get("orange"),
                       "yellow_km": ev.get("levels_km", {}).get("yellow"),
                       "watch_km": ev.get("watch_radius_km")},
        "pc_demo": ev.get("pc_demo_foster_2d"),
        "pc_basis": ev.get("pc_basis"),
        "epoch_stale": bool(ev.get("primary_epoch_stale") or ev.get("secondary_epoch_stale")),
        "limitation": disclaimer,
    }


def build_event_briefing_md(ev: dict, window: dict, disclaimer: str) -> str:
    """ev 使用 cw.screening 的原始事件字段；window 含 levels_km/watch_radius_km/start_utc/end_utc/step_seconds。"""
    p, s = ev["primary"], ev["secondary"]
    pc = ev.get("pc_demo_foster_2d")
    pc_txt = f"{pc:.3e}" if isinstance(pc, (int, float)) else "不可用"
    levels = window.get("levels_km", {})
    rtn = ev.get("components_rtn_km") or {}
    obj_label = object_type_label(s.get("object_type"))
    lines = [
        f"# 接近事件简报 · {ev['event_id']}",
        "",
        f"- **告警级别**：{ev['level_label']}（{ev['level']}）"
        + ("（高速接近升级）" if ev.get("fast_approach") and ev["level"] == "yellow" else ""),
        f"- **主星**：{p.get('name')}（NORAD {p['norad']}）" + (f" — {p['label']}" if p.get("label") else ""),
        f"- **次星**：{s.get('name')}（NORAD {s['norad']}，COSPAR {s.get('object_id') or '—'}，"
        f"类型 {obj_label or '—'}"
        + (f"，编目组 {s.get('group')}" if s.get("group") else "") + "）",
        f"- **预计最近接近时刻 TCA（UTC）**：{ev['tca_utc']}（T+{ev['tca_in_hours']:.2f} h）",
        f"- **最小距离**：{ev['miss_distance_km']:.3f} km（告警阈值 {ev['threshold_km']} km）",
        f"- **相对速度**：{ev['relative_speed_kms']:.3f} km/s",
        f"- **相对位置三分量（主星 RTN）**：径向 {_fmt(rtn.get('radial'), 3, ' km')}，"
        f"沿迹 {_fmt(rtn.get('in_track'), 3, ' km')}，法向 {_fmt(rtn.get('cross_track'), 3, ' km')}",
        f"- **TEME 相对位置（主星-次星）**：x={ev['relative_position_teme_km'][0]:.1f} km, "
        f"y={ev['relative_position_teme_km'][1]:.1f} km, z={ev['relative_position_teme_km'][2]:.1f} km",
        f"- **轨道高度（地心距-RE）**：主星 {ev['primary_altitude_km']:.1f} km / 次星 {ev['secondary_altitude_km']:.1f} km",
        f"- **历元年龄**：主星 {ev['primary_epoch_age_days']:.2f} 天 / 次星 {ev['secondary_epoch_age_days']:.2f} 天"
        + ("（**含超过 7 天的陈旧星历，结果可靠性下降**）"
           if (ev.get("primary_epoch_stale") or ev.get("secondary_epoch_stale")) else ""),
        f"- **NASA CARA Foster 2D Pc 演示值**：{pc_txt}（{ev.get('pc_basis')}）",
        "",
        "## 分级依据",
        f"按最小距离分级：严重 < {levels.get('red')} km；警告 {levels.get('red')}–{levels.get('orange')} km；"
        f"关注 {levels.get('orange')}–{levels.get('yellow')} km；监测 {levels.get('yellow')}–{window.get('watch_radius_km')} km。"
        + (f" 高速接近规则：相对速度 ≥ {window.get('speed_escalation', {}).get('min_rel_speed_km_s', '—')} km/s 且 "
           f"距离 ≤ {window.get('speed_escalation', {}).get('max_miss_distance_km', '—')} km 时，监测级升级为关注级。"
           if window.get("speed_escalation", {}).get("enabled") else ""),
        "",
        "## 建议处置",
        "1. 本事件来自 TLE/SGP4 距离初筛，**不是碰撞概率告警**；请以业务定轨/精密星历与 CDM 协方差复核。",
        "2. 持续跟踪后续 TLE 并重算；临近 TCA 前 24 h 加密复核。",
        "3. 若基于 CDM 的 Pc 超过任务阈值，按值班流程会商规避机动方案。",
        "",
        "## 数据来源与免责声明",
        f"- 星历：Space-Track/CelesTrak GP/OMM，SGP4 WGS-72 TEME；时间 UTC。筛选窗口 {window.get('start_utc')} — {window.get('end_utc')}。",
        f"- {disclaimer}",
    ]
    return "\n".join(lines) + "\n"
