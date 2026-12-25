"""schedule 摘要提供者（底座侧接入层）：只读模块 B 运行时数据，不改 bmodule 内部实现。

读取 ``<data_dir>/schedule/{planning,resources,weather}.json`` 汇总卫星、任务、站点与天线，
并写一份小体量产物 ``var/artifacts/schedule/schedule_state.json`` 供首页、AI 简报与问答使用；
不触发调度求解、不修改任何任务/计划数据（只读）。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.contracts.common import KpiItem, SourceRef, TimeWindow
from app.contracts.summary import Finding, Recommendation, SituationSummary
from app.core.artifacts import artifact_store
from app.core.module import PlatformContext
from app.core.timeutil import parse_utc, to_utc_z

logger = logging.getLogger("soads.schedule")

MODULE_ID = "schedule"
MODULE_TITLE = "多星调度"
ARTIFACT_NAME = "schedule_state"


def _load_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("读取调度数据失败 file=%s error=%s", path.name, type(exc).__name__)
        return None
    return data if isinstance(data, dict) else None


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return parse_utc(value)
    except ValueError:
        return None


def _fmt_window(start: datetime | None, end: datetime | None) -> str:
    if start is None or end is None:
        return "未设置时间窗"
    return f"{start.strftime('%m-%d %H:%M')}~{end.strftime('%m-%d %H:%M')} UTC"


def _hm(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%m-%d %H:%M")


def _unavailable(ctx: PlatformContext, reason: str) -> SituationSummary:
    return SituationSummary.unavailable(
        module_id=MODULE_ID,
        module_title=MODULE_TITLE,
        as_of_utc=ctx.now_utc,
        reason=reason,
    )


def _write_artifact(
    ctx: PlatformContext,
    as_of: datetime,
    source: SourceRef,
    artifact_summary: str,
    data: dict[str, Any],
) -> None:
    try:
        artifact_store.write(
            MODULE_ID,
            ARTIFACT_NAME,
            {
                "title": "调度中心当前配置与任务摘要",
                "as_of_utc": as_of,
                "summary": artifact_summary,
                "data": data,
                "sources": [source],
            },
        )
    except Exception as exc:  # noqa: BLE001 - 写产物失败不影响摘要
        logger.warning("写入 schedule 产物失败：%s", type(exc).__name__)


def _write_resources_artifact(
    ctx: PlatformContext,
    as_of: datetime,
    source: SourceRef,
    resources: dict[str, Any],
) -> None:
    """站点/天线资源明细产物（按站分组，供 AI 语境回答站址、Ka 天线与频率/极化/余量问题，data ≤2048 字符）。"""
    raw_stations = resources.get("stations")
    raw_antennas = resources.get("antennas")
    stations_in = [s for s in raw_stations if isinstance(s, dict)] if isinstance(raw_stations, list) else []
    antennas_in = [a for a in raw_antennas if isinstance(a, dict)] if isinstance(raw_antennas, list) else []
    by_station: dict[str, list[dict[str, Any]]] = {}
    for a in antennas_in:
        by_station.setdefault(str(a.get("station_id")), []).append(a)

    def _ant_text(a: dict[str, Any]) -> str:
        state = "启用" if a.get("enabled", True) else "停用"
        return f"{a.get('code')}({a.get('band_mode') or '-'},{state})"

    ka_samples = [a.get("ka") for a in antennas_in if isinstance(a.get("ka"), dict)]
    ka_default = None
    if ka_samples:
        k0 = ka_samples[0]
        ka_default = (f"Ka参数：{k0.get('frequency_ghz')}GHz、{k0.get('polarization')}极化、"
                      f"晴空余量{k0.get('clear_sky_margin_db')}dB、最低剩余余量{k0.get('min_remaining_margin_db')}dB、"
                      f"最大速率{k0.get('max_data_rate_mbps')}Mbps（各天线一致，S 频段天线无 Ka 参数）")

    stations = []
    for st in stations_in:
        sid = str(st.get("id"))
        ants = by_station.get(sid, [])
        stations.append({
            "code": str(st.get("code") or sid), "id": sid, "name": st.get("name"),
            "lat_deg": st.get("lat_deg"), "lon_deg": st.get("lon_deg"), "altitude_m": st.get("altitude_m"),
            "enabled": bool(st.get("enabled", True)),
            "antennas_total": len(ants), "antennas_enabled": sum(1 for a in ants if a.get("enabled", True)),
            "antennas": [_ant_text(a) for a in ants],
        })
    data: dict[str, Any] = {
        "as_of_utc": to_utc_z(as_of),
        "ka_default": ka_default,
        "stations": stations,
        "note": ("band_mode: KA=Ka, KAS=Ka/S 双频, S=S；antennas 格式 编号(频段,启用状态)；"
                 "station_id 形如 st-ksh/st-hs/st-jms/st-hn；站点/天线为模块 B 主数据"),
    }
    try:
        artifact_store.write(
            MODULE_ID,
            "schedule_resources",
            {
                "title": "站点与天线资源配置（站址坐标、各站天线清单、Ka 频率/极化/余量、启用状态）",
                "as_of_utc": as_of,
                "summary": (
                    f"{len(stations)} 站 {len(antennas_in)} 面天线（启用 {sum(1 for a in antennas_in if a.get('enabled', True))} 面）："
                    + "、".join(st.get("name") + str(st.get("code")) for st in stations[:4])
                ),
                "data": data,
                "sources": [source],
            },
        )
    except Exception as exc:  # noqa: BLE001 - 写产物失败不影响摘要
        logger.warning("写入 schedule_resources 产物失败：%s", type(exc).__name__)


def build_summary_for_ctx(ctx: PlatformContext) -> SituationSummary:
    runtime = Path(ctx.config.data_dir) / "schedule"
    planning = _load_json(runtime / "planning.json")
    resources = _load_json(runtime / "resources.json")
    if planning is None or resources is None:
        return _unavailable(ctx, "尚无调度数据（未找到模块 B 的 planning/resources 运行时数据）")

    now = ctx.now_utc
    updated_candidates = [
        dt for dt in (_parse(planning.get("updated_at")), _parse(resources.get("updated_at"))) if dt
    ]
    as_of = max(updated_candidates) if updated_candidates else now

    raw_satellites = planning.get("satellites")
    raw_tasks = planning.get("tasks")
    raw_stations = resources.get("stations")
    raw_antennas = resources.get("antennas")
    satellites = [s for s in raw_satellites if isinstance(s, dict)] if isinstance(raw_satellites, list) else []
    tasks = [t for t in raw_tasks if isinstance(t, dict)] if isinstance(raw_tasks, list) else []
    stations = [s for s in raw_stations if isinstance(s, dict)] if isinstance(raw_stations, list) else []
    antennas = [a for a in raw_antennas if isinstance(a, dict)] if isinstance(raw_antennas, list) else []

    enabled_sats = [s for s in satellites if s.get("enabled", True)]
    enabled_tasks = [t for t in tasks if t.get("enabled", True)]
    enabled_stations = [s for s in stations if s.get("enabled", True)]
    enabled_antennas = [a for a in antennas if a.get("enabled", True)]

    sat_code = {str(s.get("id")): str(s.get("code") or s.get("id")) for s in satellites}
    station_by_id = {str(s.get("id")): s for s in stations}
    antenna_count_by_station: dict[str, int] = {}
    for antenna in enabled_antennas:
        sid = str(antenna.get("station_id"))
        antenna_count_by_station[sid] = antenna_count_by_station.get(sid, 0) + 1

    active_tasks: list[dict[str, Any]] = []
    window_starts: list[datetime] = []
    window_ends: list[datetime] = []
    priority_counts: dict[str, int] = {"P1": 0, "P2": 0, "P3": 0}
    for task in enabled_tasks:
        start = _parse(task.get("earliest_start_utc"))
        end = _parse(task.get("latest_end_utc"))
        if start is not None:
            window_starts.append(start)
        if end is not None:
            window_ends.append(end)
        if start is not None and end is not None and start <= now <= end:
            active_tasks.append(task)
        prio = str(task.get("priority") or "P2")
        priority_counts[prio] = priority_counts.get(prio, 0) + 1

    window_start = min(window_starts) if window_starts else None
    window_end = max(window_ends) if window_ends else None
    station_parts = []
    for station in enabled_stations:
        sid = str(station.get("id"))
        station_parts.append(f"{station.get('name') or sid}{antenna_count_by_station.get(sid, 0)}面")

    if not enabled_sats and not enabled_tasks:
        headline = "调度数据为空：未配置启用卫星与任务"
    elif active_tasks:
        headline = (
            f"{len(enabled_sats)} 星 {len(enabled_tasks)} 任务 {len(enabled_stations)} 站可用；"
            f"当前生效任务 {len(active_tasks)} 个"
        )
    else:
        window_text = (
            f"（任务窗口 {_hm(window_start)}~{_hm(window_end)}）"
            if window_start and window_end
            else ""
        )
        headline = (
            f"{len(enabled_sats)} 星 {len(enabled_tasks)} 任务 {len(enabled_stations)} 站可用；"
            f"当前无生效任务{window_text}"
        )
    if len(headline) > 80:
        headline = headline[:79] + "…"

    kpis = [
        KpiItem(key="enabled_satellites", label="启用卫星", value=len(enabled_sats), unit="颗", severity="info"),
        KpiItem(key="enabled_tasks", label="启用任务", value=len(enabled_tasks), unit="个", severity="info"),
        KpiItem(
            key="active_tasks",
            label="当前生效任务",
            value=len(active_tasks),
            unit="个",
            severity="info" if active_tasks else "watch",
            hint="时间窗覆盖当前 UTC 时刻的启用任务",
        ),
        KpiItem(key="enabled_stations", label="启用站点", value=len(enabled_stations), unit="个", severity="info"),
        KpiItem(key="enabled_antennas", label="启用天线", value=len(enabled_antennas), unit="面", severity="info"),
    ]

    findings: list[Finding] = []
    if enabled_tasks:
        window_desc = _fmt_window(window_start, window_end)
        if active_tasks:
            active_desc = f"当前生效任务 {len(active_tasks)} 个"
        elif window_end is not None and window_end < now:
            active_desc = f"任务窗口已于 {_hm(window_end)} UTC 结束，当前无生效任务；如需今日调度，请先在「卫星与建链」页调整任务时间窗"
        else:
            active_desc = "当前时刻无生效任务"
        findings.append(
            Finding(
                text=(
                    f"启用任务 {len(enabled_tasks)} 个（P1×{priority_counts['P1']}、P2×{priority_counts['P2']}、"
                    f"P3×{priority_counts['P3']}），任务窗口 {window_desc}，{active_desc}"
                ),
                severity="info",
            )
        )
        task_briefs = []
        for task in enabled_tasks[:4]:
            task_briefs.append(
                f"{task.get('code')}（{sat_code.get(str(task.get('satellite_id')), task.get('satellite_id'))}，"
                f"{task.get('priority')}，最小服务 {int((task.get('min_service_duration_s') or 0) / 3600)}h）"
            )
        if task_briefs:
            findings.append(
                Finding(
                    text="代表任务：" + "；".join(task_briefs) + ("…" if len(enabled_tasks) > 4 else ""),
                    severity="info",
                )
            )
    else:
        findings.append(Finding(text="当前未配置启用的调度任务", severity="info"))
    if enabled_stations:
        findings.append(
            Finding(
                text=f"站点与天线：{'、'.join(station_parts)}（启用天线共 {len(enabled_antennas)} 面）",
                severity="info",
            )
        )
    if enabled_sats:
        findings.append(
            Finding(
                text=f"启用卫星 {len(enabled_sats)} 颗：{'、'.join(str(s.get('code') or s.get('id')) for s in enabled_sats[:8])}",
                severity="info",
            )
        )

    recommendations = [
        Recommendation(
            text=(
                "生成/查看调度计划请到 /m/schedule：在「卫星与建链」页维护任务时间窗，"
                "在「智能调度」页选择起始时间与时长后求解（支持几何/气象感知、每日单段连续建链、覆盖模型与多目标优化）。"
            ),
            priority="medium",
        ),
        Recommendation(
            text="调度中心为只读摘要：AI 只读取配置与任务数据，不修改任务、不触发求解、不重排计划。",
            priority="low",
        ),
    ]

    source = SourceRef(name="模块B调度中心数据（var/schedule）", updated_at_utc=as_of, stale=False)

    artifact_tasks = [
        {
            "code": task.get("code"),
            "satellite": sat_code.get(str(task.get("satellite_id")), task.get("satellite_id")),
            "priority": task.get("priority"),
            "min_service_s": task.get("min_service_duration_s"),
            "start_utc": task.get("earliest_start_utc"),
            "end_utc": task.get("latest_end_utc"),
        }
        for task in enabled_tasks
    ]
    artifact_stations = [
        {
            "code": station.get("code"),
            "name": station.get("name"),
            "antennas": antenna_count_by_station.get(str(station.get("id")), 0),
        }
        for station in enabled_stations
    ]
    artifact_data = {
        "as_of_utc": to_utc_z(as_of),
        "counts": {
            "satellites_enabled": len(enabled_sats),
            "tasks_enabled": len(enabled_tasks),
            "tasks_active_now": len(active_tasks),
            "stations_enabled": len(enabled_stations),
            "antennas_enabled": len(enabled_antennas),
        },
        "tasks": artifact_tasks,
        "stations": artifact_stations,
        "satellites": [str(s.get("code") or s.get("id")) for s in enabled_sats],
        "how_to": "在 /m/schedule「卫星与建链」维护任务时间窗，在「智能调度」页选择起始时间与时长后生成计划。",
    }
    artifact_summary = (
        f"{len(enabled_sats)} 星 {len(enabled_tasks)} 任务 {len(enabled_stations)} 站 {len(enabled_antennas)} 天线；"
        f"任务窗口 {_fmt_window(window_start, window_end)}，当前生效 {len(active_tasks)} 个"
    )
    _write_artifact(ctx, as_of, source, artifact_summary, artifact_data)
    _write_resources_artifact(ctx, as_of, source, resources)

    return SituationSummary(
        module_id=MODULE_ID,
        module_title=MODULE_TITLE,
        status="ok",
        generated_at_utc=now,
        as_of_utc=as_of,
        window=TimeWindow(start_utc=now, end_utc=now + timedelta(hours=24)),
        headline=headline,
        headline_severity="watch" if active_tasks else "info",
        kpis=kpis,
        findings=findings[:5],
        recommendations=recommendations,
        sources=[source],
        notes="只读摘要（来自模块 B 运行时数据 backend/var/schedule）；不触发调度求解。",
    )


def build_summary(ctx: PlatformContext) -> SituationSummary:
    return build_summary_for_ctx(ctx)
