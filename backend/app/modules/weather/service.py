"""weather 示例模块 service：demo_mode 返回 fixture；真实模式无上游，返回 AppError。"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from threading import Lock
from typing import Any

from app.contracts.alert import Alert
from app.contracts.common import EntityRef, KpiItem, SourceRef, TimeWindow
from app.contracts.summary import Finding, Recommendation, SituationSummary
from app.contracts.visual import (
    ChartAnnotation,
    ChartPoint,
    ChartSeries,
    ChartSpec,
    ChartThreshold,
    MapLegendItem,
    MapMarker,
    MapSpec,
    YAxis,
)
from app.core.artifacts import artifact_store
from app.core.catalog import get_catalog
from app.core.config import REPO_ROOT, load_yaml
from app.core.errors import AppError
from app.core.module import PlatformContext
from app.core.timeutil import to_utc_z

from .fixtures import demo_fixtures as fx

logger = logging.getLogger("soads.weather")

_CACHE_LOCK = Lock()
_cached_config: dict[str, Any] | None = None


def load_weather_config() -> dict[str, Any]:
    """读取 config/modules/weather.yaml（阈值不写死在代码里）。"""
    global _cached_config
    with _CACHE_LOCK:
        if _cached_config is None:
            path = REPO_ROOT / "config" / "modules" / "weather.yaml"
            raw = load_yaml(path) or {}
            section = raw.get("weather", raw) if isinstance(raw, dict) else {}
            _cached_config = dict(section) if isinstance(section, dict) else {}
        return _cached_config


def reset_config_cache() -> None:
    """测试用：清空配置缓存。"""
    global _cached_config
    with _CACHE_LOCK:
        _cached_config = None


def thresholds() -> dict[str, float]:
    raw = load_weather_config().get("thresholds", {}) or {}
    out: dict[str, float] = {}
    for key, value in raw.items():
        try:
            out[str(key)] = float(value)
        except (TypeError, ValueError):
            continue
    return out


def demo_note() -> str:
    return str(load_weather_config().get("demo_note", "示例数据，非真实预报"))


def require_demo(ctx: PlatformContext) -> None:
    if not ctx.demo_mode:
        raise AppError(
            "UPSTREAM_ERROR",
            502,
            "上游数据源不可用",
            "weather 示例模块未接入真实上游服务，请启用演示模式（SATOPS_DEMO_MODE=1）",
            retryable=True,
        )


def window_start(ctx: PlatformContext) -> datetime:
    """演示数据对齐整点（演示基准时刻 2026-12-21T01:00:00Z）。"""
    return ctx.now_utc.replace(minute=0, second=0, microsecond=0)


def _source(ctx: PlatformContext) -> list[SourceRef]:
    return [SourceRef(name="示例数据", updated_at_utc=window_start(ctx), stale=False)]


def _resolve_station(station_id: str | None) -> tuple[str, str]:
    catalog = get_catalog()
    if station_id is None:
        station = catalog.get_station(fx.DEMO_STATION_ID) or (
            catalog.stations()[0] if catalog.stations() else None
        )
    else:
        station = catalog.get_station(station_id)
        if station is None:
            raise AppError("NOT_FOUND", 404, "站点不存在", f"主数据中不存在站点 {station_id}")
    if station is None:
        raise AppError("MODULE_UNAVAILABLE", 503, "主数据为空", "主数据中没有任何站点")
    return station.id, station.name


def get_demo_series(ctx: PlatformContext, station_id: str | None = None, hours: int = 72) -> ChartSpec:
    """示例雨衰趋势：单 Y 轴（dB），UTC 时间，hour=12 为 null 断线。"""
    require_demo(ctx)
    sid, sname = _resolve_station(station_id)
    t0 = window_start(ctx)
    th = thresholds()
    margin_db = th.get("rain_margin_db", 6.0)
    points = [
        ChartPoint(time_utc=t, value=fx.rain_fade_at(h))
        for h, t in enumerate(fx.hourly_times(t0, hours))
    ]
    annotations = []
    if hours > 2:
        annotations.append(
            ChartAnnotation(
                time_utc=t0 + timedelta(hours=2), label="峰值", severity="warning"
            )
        )
    return ChartSpec(
        chart_id="weather.rain_fade_trend",
        title=f"未来{hours}小时 Ka 雨衰趋势（30 GHz）",
        subtitle=f"{sname}（{sid}） · 示例数据",
        y_axis=YAxis(label="雨衰", unit="dB"),
        series=[ChartSeries(id="attenuation", label="雨衰", type="line", points=points)],
        thresholds=[ChartThreshold(value=margin_db, label="链路余量", severity="critical")],
        annotations=annotations,
    )


def get_station_status(ctx: PlatformContext) -> MapSpec:
    """示例站点状态地图：坐标与名称全部来自主数据。"""
    require_demo(ctx)
    markers: list[MapMarker] = []
    for station in get_catalog().stations():
        severity, status_label = fx.station_severity(station.id)
        markers.append(
            MapMarker(
                id=station.id,
                kind="station",
                label=station.name,
                lat_deg=station.lat_deg,
                lon_deg=station.lon_deg,
                severity=severity,  # type: ignore[arg-type]
                status_label=status_label,
                detail="示例数据，非真实观测",
            )
        )
    return MapSpec(
        map_id="weather.station_status",
        title="地面站与天线状态",
        subtitle="示例数据",
        markers=markers,
        legend=[
            MapLegendItem(severity="info", label="正常"),
            MapLegendItem(severity="watch", label="关注"),
            MapLegendItem(severity="warning", label="受雨衰影响"),
        ],
    )


def ensure_demo_artifact(ctx: PlatformContext) -> None:
    """首次聚合摘要时写入一份演示产物 var/artifacts/weather/station_risk.json。"""
    if not ctx.demo_mode:
        return
    try:
        if "station_risk" in artifact_store.list_names("weather"):
            return
    except Exception:  # noqa: BLE001 - 产物存储未就绪或测试环境
        return
    t0 = window_start(ctx)
    margin_db = thresholds().get("rain_margin_db", 6.0)
    try:
        artifact_store.write(
            "weather",
            "station_risk",
            {
                "title": "未来72小时站点气象风险清单（示例）",
                "as_of_utc": t0,
                "summary": (
                    f"广州站未来3小时雨衰峰值约 {fx.PEAK_ATTENUATION_DB:g} dB，"
                    f"超过 {margin_db:g} dB 链路余量（示例）。"
                ),
                "data": {
                    "items": [
                        {
                            "station_id": "ST-GZ",
                            "severity": "critical",
                            "peak_attenuation_db": fx.PEAK_ATTENUATION_DB,
                            "margin_db": margin_db,
                        },
                        {
                            "station_id": "ST-SY",
                            "severity": "watch",
                            "peak_attenuation_db": 4.1,
                            "margin_db": margin_db,
                        },
                    ]
                },
                "sources": _source(ctx),
            },
        )
    except Exception as exc:  # noqa: BLE001 - 写产物失败不影响摘要
        logger.warning("写入 weather 示例产物失败：%s", type(exc).__name__)


def build_demo_summary(ctx: PlatformContext) -> SituationSummary:
    require_demo(ctx)
    ensure_demo_artifact(ctx)
    t0 = window_start(ctx)
    th = thresholds()
    margin_db = th.get("rain_margin_db", 6.0)
    return SituationSummary(
        module_id="weather",
        module_title="气象态势",
        status="ok",
        generated_at_utc=ctx.now_utc,
        as_of_utc=ctx.now_utc,
        window=TimeWindow(start_utc=t0, end_utc=t0 + timedelta(hours=72)),
        headline="未来72小时广州站 Ka 雨衰风险最高（示例）",
        headline_severity="warning",
        kpis=[
            KpiItem(
                key="affected_stations",
                label="受影响站点",
                value=fx.AFFECTED_STATIONS,
                unit="个",
                severity="watch",
                hint="示例数据",
            ),
            KpiItem(
                key="max_attenuation",
                label="最大雨衰",
                value=fx.PEAK_ATTENUATION_DB,
                unit="dB",
                severity="warning",
                hint="广州站，示例数据",
            ),
            KpiItem(
                key="max_wind_gust",
                label="最大阵风",
                value=fx.MAX_WIND_GUST_MS,
                unit="m/s",
                severity="watch",
                hint="广州站，示例数据",
            ),
        ],
        findings=[
            Finding(
                text=(
                    f"广州站未来3小时雨衰峰值约 {fx.PEAK_ATTENUATION_DB:g} dB，"
                    f"超过 {margin_db:g} dB 链路余量（示例）。"
                ),
                severity="critical",
                refs=[EntityRef(type="station", id="ST-GZ")],
            )
        ],
        recommendations=[
            Recommendation(
                text="关注广州站天线防风收藏阈值，并准备备份链路。",
                priority="high",
                refs=[EntityRef(type="antenna", id=fx.DEMO_ANTENNA_ID)],
            )
        ],
        sources=_source(ctx),
        notes=demo_note(),
    )


def build_demo_alerts(ctx: PlatformContext) -> list[Alert]:
    require_demo(ctx)
    t0 = window_start(ctx)
    th = thresholds()
    margin_db = th.get("rain_margin_db", 6.0)
    watch_ms = th.get("wind_gust_watch_ms", 15.0)
    sources = _source(ctx)
    valid_from = t0
    valid_to = t0 + timedelta(hours=3)
    deep_link = (
        f"/m/weather?station_id=ST-GZ&start_utc={to_utc_z(t0)}"
        f"&end_utc={to_utc_z(t0 + timedelta(hours=24))}"
    )
    return [
        Alert(
            id="weather:rain-fade:ST-GZ:ANT-GZ-KA-01",
            module_id="weather",
            severity="critical",
            title="广州站 Ka 雨衰超过链路余量",
            description=(
                f"未来3小时峰值雨衰约 {fx.PEAK_ATTENUATION_DB:g} dB，"
                f"链路余量 {margin_db:g} dB（示例）。"
            ),
            raised_at_utc=t0,
            valid_from_utc=valid_from,
            valid_to_utc=valid_to,
            entities=[
                EntityRef(type="station", id="ST-GZ"),
                EntityRef(type="antenna", id=fx.DEMO_ANTENNA_ID),
            ],
            metrics={
                "peak_attenuation_db": fx.PEAK_ATTENUATION_DB,
                "margin_db": margin_db,
            },
            sources=sources,
            deep_link=deep_link,
        ),
        Alert(
            id="weather:wind-gust:ST-GZ:ANT-GZ-KA-01",
            module_id="weather",
            severity="watch",
            title="广州站阵风接近关注阈值",
            description=(
                f"预计最大阵风 {fx.MAX_WIND_GUST_MS:g} m/s，"
                f"关注阈值 {watch_ms:g} m/s（示例）。"
            ),
            raised_at_utc=t0,
            valid_from_utc=valid_from,
            valid_to_utc=t0 + timedelta(hours=6),
            entities=[
                EntityRef(type="station", id="ST-GZ"),
                EntityRef(type="antenna", id=fx.DEMO_ANTENNA_ID),
            ],
            metrics={
                "wind_gust_ms": fx.MAX_WIND_GUST_MS,
                "watch_threshold_ms": watch_ms,
            },
            sources=sources,
            deep_link=deep_link,
        ),
    ]
