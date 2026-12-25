"""气象态势 service：真实模式由后端进程内直连上游取降雨/阵风/短临雨衰，demo_mode 返回确定性 fixture。

站点与天线：优先只读模块 B（schedule）的运行时 ``resources.json``；不可用时回退底座主数据。
数据源（进程内复用 ENV Gateway 核心适配器，不依赖外部 8101 服务）：
- 实况：Open-Meteo（current，含降雨率、阵风、0°C 层）
- 24h 预报：Open-Meteo（逐小时，含阵风；步长 60 min）
- 短临 Ka 雨衰：ITU-R P.838/P.618 简化模型（30 GHz，最长 6 h，0°C 层取 Open-Meteo）
- 雷达：RainViewer 雷达帧/瓦片 + Esri 深色底图，由本模块后端代理（前端不直连外网）
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from app.contracts.alert import Alert
from app.contracts.common import EntityRef, KpiItem, Severity, SourceRef, TimeWindow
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
from app.core import env_data
from app.core.artifacts import artifact_store
from app.core.config import REPO_ROOT, load_yaml
from app.core.errors import AppError
from app.core.module import PlatformContext
from app.core.timeutil import parse_utc, to_utc_z

from . import schemas
from . import extreme_warnings
from . import open_meteo_forecast
from . import rain_fade
from . import station_source
from .fixtures import demo_fixtures as fx

logger = logging.getLogger("soads.weather")

MODULE_ID = "weather"
MODULE_TITLE = "气象态势"
UA = "soads-weather/0.1 (satellite operations prototype)"

_SEV_RANK: dict[str, int] = {"info": 0, "watch": 1, "warning": 2, "critical": 3}
_SEV_LABEL: dict[str, str] = {"info": "提示", "watch": "关注", "warning": "警告", "critical": "严重"}
_RADAR_PATH_RE = re.compile(r"^/v2/radar/[0-9a-f]+$")

_CONFIG_LOCK = threading.Lock()
_cached_config: dict[str, Any] | None = None
_FETCH_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
_SNAPSHOT_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_RADAR_LOCK = threading.Lock()
_RADAR_META: dict[str, tuple[float, dict[str, Any]]] = {}
_TILE_CACHE: "OrderedDict[tuple[Any, ...], tuple[bytes, str]]" = OrderedDict()


# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------

def load_weather_config() -> dict[str, Any]:
    """读取 config/modules/weather.yaml（阈值/上游参数不写死在代码里）。"""
    global _cached_config
    with _CONFIG_LOCK:
        if _cached_config is None:
            path = REPO_ROOT / "config" / "modules" / "weather.yaml"
            raw = load_yaml(path) or {}
            section = raw.get("weather", raw) if isinstance(raw, dict) else {}
            _cached_config = dict(section) if isinstance(section, dict) else {}
        return _cached_config


def reset_config_cache() -> None:
    """测试用：清空配置缓存。"""
    global _cached_config
    with _CONFIG_LOCK:
        _cached_config = None


def reset_caches() -> None:
    """测试用：清空配置、结果缓存与雷达缓存。"""
    reset_config_cache()
    with _CACHE_LOCK:
        _SNAPSHOT_CACHE.clear()
    with _RADAR_LOCK:
        _RADAR_META.clear()
        _TILE_CACHE.clear()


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
    return str(load_weather_config().get("demo_note", "示例数据，非真实观测或预报"))


def _upstream_cfg() -> dict[str, Any]:
    return load_weather_config().get("upstream", {}) or {}


def _radar_cfg() -> dict[str, Any]:
    return load_weather_config().get("radar", {}) or {}


def _forecast_hours() -> int:
    return int(load_weather_config().get("forecast_hours", 24))


def _forecast_horizon_hours() -> int:
    """趋势预报的最长取数窗口（默认 72h）；概览/告警仍只看 forecast_hours。"""
    try:
        value = int(load_weather_config().get("forecast_horizon_hours", 72))
    except (TypeError, ValueError):
        value = 72
    return max(_forecast_hours(), min(168, value))


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------

def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def _dt(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    try:
        return parse_utc(value)
    except Exception:  # noqa: BLE001 - 上游时间字段格式异常时按缺失处理
        return None


def _fmt(value: float | None, digits: int = 1) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


def _max_sev(*values: str) -> Severity:
    best = "info"
    for v in values:
        if _SEV_RANK.get(v, 0) > _SEV_RANK.get(best, 0):
            best = v
    return best  # type: ignore[return-value]


def rain_severity(rate_mm_h: float | None, th: dict[str, float]) -> Severity:
    if rate_mm_h is None:
        return "info"
    if rate_mm_h >= th.get("rain_rate_critical_mm_h", 25.0):
        return "critical"
    if rate_mm_h >= th.get("rain_rate_warning_mm_h", 10.0):
        return "warning"
    if rate_mm_h >= th.get("rain_rate_watch_mm_h", 2.5):
        return "watch"
    return "info"


def gust_severity(gust_ms: float | None, th: dict[str, float]) -> Severity:
    if gust_ms is None:
        return "info"
    if gust_ms >= th.get("wind_gust_critical_ms", 25.0):
        return "critical"
    if gust_ms >= th.get("wind_gust_warning_ms", 17.0):
        return "warning"
    if gust_ms >= th.get("wind_gust_watch_ms", 10.0):
        return "watch"
    return "info"


def _resolve_station(ctx: PlatformContext, station_id: str | None) -> station_source.WeatherStation:
    station = station_source.get_station(ctx, station_id)
    if station is None:
        if station_id:
            raise AppError("NOT_FOUND", 404, "站点不存在", f"站点数据中不存在站点 {station_id}")
        raise AppError("MODULE_UNAVAILABLE", 503, "站点为空", "站点数据中没有任何站点")
    return station


def _antenna_counts(station: station_source.WeatherStation) -> schemas.AntennaCount:
    antennas = station.antennas
    return schemas.AntennaCount(
        ka=sum(1 for antenna in antennas if antenna.band_mode.upper() in {"KA", "KAS"}),
        s=sum(1 for antenna in antennas if antenna.band_mode.upper() in {"S", "KAS"}),
        total=len(antennas),
    )


def _fade_settings() -> dict[str, Any]:
    up = _upstream_cfg()
    th = thresholds()
    return {
        "elevation_deg": float(up.get("rain_fade_elevation_deg", 30.0)),
        "default_frequency_ghz": float(up.get("rain_fade_default_frequency_ghz", 30.0)),
        "default_polarization": str(up.get("rain_fade_default_polarization", "circular")),
        "default_clear_sky_margin_db": float(th.get("rain_margin_db", 6.0)),
    }


def _polarization_label(polarization: str) -> str:
    return {
        "horizontal": "水平极化（H）",
        "vertical": "垂直极化（V）",
        "circular": "圆极化",
    }.get(polarization, polarization or "—")


def _antenna_statuses(station: station_source.WeatherStation) -> list[schemas.AntennaStatus]:
    return [
        schemas.AntennaStatus(
            antenna_id=antenna.id,
            code=antenna.code,
            name=antenna.name,
            band_mode=antenna.band_mode,
            enabled=antenna.enabled,
            unavailable_now=antenna.unavailable_now,
            maintenance_count=antenna.maintenance_count,
            ka_frequency_ghz=antenna.ka_frequency_ghz,
            ka_polarization=antenna.ka_polarization,
            clear_sky_margin_db=antenna.ka_clear_sky_margin_db,
            min_remaining_margin_db=antenna.ka_min_remaining_margin_db,
        )
        for antenna in station.antennas
    ]


# --------------------------------------------------------------------------
# 快照：演示 fixture / 真实上游抓取 + 缓存
# --------------------------------------------------------------------------

def build_demo_snapshot(ctx: PlatformContext) -> dict[str, Any]:
    t0 = ctx.now_utc.replace(minute=0, second=0, microsecond=0)
    hours = _forecast_horizon_hours()
    stations: dict[str, Any] = {}
    for st in station_source.list_stations(ctx):
        stations[st.id] = {
            "current": fx.demo_current(st.id, t0),
            "forecast": fx.demo_forecast(st.id, t0, hours),
        }
    return {
        "demo_mode": True,
        "generated_at_utc": to_utc_z(ctx.now_utc),
        "as_of_utc": to_utc_z(ctx.now_utc),
        "degraded": False,
        "warnings": [],
        "current_sources": ["示例数据"],
        "gust_fill_sources": [],
        "forecast_sources": ["示例数据"],
        "stations": stations,
    }


def _source_label(src: Any) -> str | None:
    if isinstance(src, dict):
        for key in ("id", "model_name"):
            value = src.get(key)
            if isinstance(value, str) and value:
                return value
        return None
    return str(src) if isinstance(src, str) and src else None


def _clean_now(data: dict[str, Any], fallback_ts: datetime) -> dict[str, Any]:
    field_sources = data.get("field_sources") if isinstance(data.get("field_sources"), dict) else {}
    return {
        "observed_at": data.get("observed_at"),
        "fetched_at": data.get("fetched_at") or to_utc_z(fallback_ts),
        "precip_rate_mm_h": _num(data.get("precip_rate_mm_h")),
        "precip_type": data.get("precip_type") if isinstance(data.get("precip_type"), str) else None,
        "wind_speed_ms": _num(data.get("wind_speed_ms")),
        "wind_gust_ms": _num(data.get("wind_gust_ms")),
        "wind_dir_deg": _num(data.get("wind_dir_deg")),
        "temperature_c": _num(data.get("temperature_c")),
        "freezing_level_m_asl": _num(data.get("freezing_level_m_asl")),
        "cloud_cover_pct": _num(data.get("cloud_cover_pct")),
        "source": _source_label(data.get("source")),
        "field_sources": {str(k): str(v) for k, v in field_sources.items()},
    }


def _clean_forecast(data: dict[str, Any], fallback_ts: datetime) -> dict[str, Any]:
    points: list[dict[str, Any]] = []
    for p in data.get("points") or []:
        if not isinstance(p, dict):
            continue
        valid_at = _dt(p.get("valid_at"))
        if valid_at is None:
            continue
        points.append(
            {
                "valid_at": to_utc_z(valid_at),
                "precip_rate_mm_h": _num(p.get("precip_rate_mm_h")),
                "precip_probability_pct": _num(p.get("precip_probability_pct")),
                "wind_speed_ms": _num(p.get("wind_speed_ms")),
                "wind_gust_ms": _num(p.get("wind_gust_ms")),
                "temperature_c": _num(p.get("temperature_c")),
                "freezing_level_m_asl": _num(p.get("freezing_level_m_asl")),
            }
        )
    points.sort(key=lambda x: x["valid_at"])
    return {
        "issued_at": data.get("issued_at"),
        "fetched_at": data.get("fetched_at") or to_utc_z(fallback_ts),
        "step_minutes": int(data.get("step_minutes") or 60),
        "source": _source_label(data.get("source")),
        "points": points,
    }


def _open_meteo_bundle(
    env: Any,
    pts: list[dict[str, Any]],
    *,
    minutes: int,
    step_minutes: int,
    current_sources: list[str],
    forecast_sources: list[str],
    now: datetime | None = None,
    timeout: float = 40.0,
) -> dict[str, Any]:
    """按指定数据源抓取实况 + 预报。

    底座的 ``EnvDataService.weather_bundle`` 只开放了预报源参数，实况仍走
    ``sources.yaml`` 的默认区域顺序；这里直接复用其内部 WeatherService 的
    公开异步方法，把实况也固定为 Open-Meteo，其他字段与 weather_bundle 一致。
    """
    weather = getattr(env, "_weather", None)
    gather = getattr(env, "_gather", None)
    if weather is None or not callable(gather):
        # 测试替身/简化门面没有内部 WeatherService 时退回原有门面接口。
        return env.weather_bundle(
            pts,
            minutes=minutes,
            step_minutes=step_minutes,
            forecast_sources=forecast_sources,
        )
    gps = [
        env_data.GeoPoint(lat=float(p["lat"]), lon=float(p["lon"]), name=p.get("name"))
        for p in pts
    ]

    def _split(items: list[Any]) -> tuple[list[dict[str, Any] | None], list[str | None]]:
        data: list[dict[str, Any] | None] = []
        errors: list[str | None] = []
        for item in items:
            if isinstance(item, BaseException):
                data.append(None)
                errors.append(type(item).__name__)
            else:
                model, _meta = item
                data.append(model.model_dump(mode="json"))
                errors.append(None)
        return data, errors

    current_coros = [
        weather.get_current(gp, sources=current_sources or None, fill_missing=False)
        for gp in gps
    ]
    count = len(gps)
    if minutes > 48 * 60 and now is not None:
        # 底座 Open-Meteo 适配器只取 2 天，72h 趋势由模块自己的取数链路补齐。
        current_results = gather(current_coros, timeout)
        current, current_errors = _split(current_results)
        forecast, forecast_errors = open_meteo_forecast.fetch_hourly_forecasts(
            pts,
            now=now,
            horizon_hours=max(1, round(minutes / 60)),
            timeout_s=float(_upstream_cfg().get("forecast_timeout_s", 15.0)),
        )
        failures: list[Any] = list(current_results)
    else:
        coros = current_coros + [
            weather.get_forecast(
                gp,
                minutes=int(minutes),
                step_minutes=int(step_minutes),
                sources=forecast_sources or None,
            )
            for gp in gps
        ]
        results = gather(coros, timeout)
        current, current_errors = _split(results[:count])
        forecast, forecast_errors = _split(results[count:])
        failures = results
    if all(item is None for item in current) and all(item is None for item in forecast):
        first = next((item for item in failures if isinstance(item, BaseException)), None)
        if first is not None and hasattr(env_data, "_app_error"):
            raise env_data._app_error(first)
        raise AppError(
            "UPSTREAM_ERROR", 502, "上游数据源不可用", "Open-Meteo 数据获取失败，请稍后重试", retryable=True
        )
    return {
        "current": current,
        "forecast": forecast,
        "current_errors": current_errors,
        "forecast_errors": forecast_errors,
    }


def fetch_real_snapshot(ctx: PlatformContext) -> dict[str, Any]:
    """真实模式：进程内直连上游取实况 + 24h 预报（各站并发），失败抛 AppError。"""
    up = _upstream_cfg()
    stations = station_source.list_stations(ctx)
    if not stations:
        raise AppError("MODULE_UNAVAILABLE", 503, "站点为空", "站点数据中没有任何站点")
    now = ctx.now_utc
    hours = _forecast_horizon_hours()
    step = int(up.get("forecast_step_minutes", 60))
    current_sources = [
        s.strip() for s in str(up.get("current_sources", "open_meteo")).split(",") if s.strip()
    ]
    forecast_sources = [
        s.strip() for s in str(up.get("forecast_sources", "open_meteo")).split(",") if s.strip()
    ]
    pts = [{"id": st.id, "lat": st.lat_deg, "lon": st.lon_deg, "name": st.name} for st in stations]
    bundle = _open_meteo_bundle(
        env_data.get_env_service(ctx.config),
        pts,
        minutes=hours * 60,
        step_minutes=step,
        current_sources=current_sources,
        forecast_sources=forecast_sources,
        now=now,
    )

    warnings: list[str] = []
    cur_by_id: dict[str, dict[str, Any] | None] = {}
    fc_by_id: dict[str, dict[str, Any] | None] = {}
    for st, cur, cur_err, fc, fc_err in zip(
        stations,
        bundle["current"],
        bundle["current_errors"],
        bundle["forecast"],
        bundle["forecast_errors"],
    ):
        if cur is not None:
            cur_by_id[st.id] = _clean_now(cur, now)
        elif cur_err:
            warnings.append(f"{st.name} 实况获取失败（{cur_err}）")
        if fc is not None:
            fc_by_id[st.id] = _clean_forecast(fc, now)
        elif fc_err:
            warnings.append(f"{st.name} 预报获取失败（{fc_err}）")

    stations_out: dict[str, Any] = {}
    for st in stations:
        cur = cur_by_id.get(st.id)
        fc = fc_by_id.get(st.id)
        if cur is None and fc is None and not any(w.startswith(st.name) for w in warnings):
            warnings.append(f"{st.name}：无实况与预报数据")
        stations_out[st.id] = {"current": cur, "forecast": fc}

    current_sources = sorted({c["source"] for c in cur_by_id.values() if c and c.get("source")})
    gust_sources = sorted(
        {
            str((c.get("field_sources") or {}).get("wind_gust_ms"))
            for c in cur_by_id.values()
            if c and (c.get("field_sources") or {}).get("wind_gust_ms")
        }
    )
    forecast_sources = sorted({f["source"] for f in fc_by_id.values() if f and f.get("source")})
    return {
        "demo_mode": False,
        "generated_at_utc": to_utc_z(now),
        "as_of_utc": to_utc_z(now),
        "degraded": bool(warnings),
        "warnings": warnings,
        "current_sources": current_sources,
        "gust_fill_sources": gust_sources,
        "forecast_sources": forecast_sources,
        "forecast_step_minutes": step,
        "stations": stations_out,
    }


def _cache_key(ctx: PlatformContext) -> str:
    return str(Path(ctx.config.data_dir))


def _persist_path(ctx: PlatformContext) -> Path:
    return Path(ctx.config.data_dir) / "weather" / "last_snapshot.json"


def _persist_snapshot(ctx: PlatformContext, snapshot: dict[str, Any]) -> None:
    try:
        path = _persist_path(ctx)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        tmp.replace(path)
    except Exception as exc:  # noqa: BLE001 - 落盘失败不影响响应
        logger.warning("持久化 weather 最近结果失败：%s", type(exc).__name__)


def _load_persisted(ctx: PlatformContext) -> dict[str, Any] | None:
    path = _persist_path(ctx)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _age_seconds(snapshot: dict[str, Any], now: datetime) -> float | None:
    gen = _dt(snapshot.get("generated_at_utc")) or _dt(snapshot.get("as_of_utc"))
    return abs((now - gen).total_seconds()) if gen else None


def get_snapshot(ctx: PlatformContext) -> tuple[dict[str, Any], bool]:
    """返回 (snapshot, stale)。演示模式走 fixture；真实模式缓存 + 单飞抓取，失败时回退上次结果。"""
    if ctx.demo_mode:
        return build_demo_snapshot(ctx), False
    up = _upstream_cfg()
    ttl = float(up.get("cache_ttl_s", 300))
    stale_after = float(up.get("stale_after_s", 1800))
    degraded_ttl = min(ttl, float(up.get("degraded_retry_s", 30)))
    key = _cache_key(ctx)
    with _CACHE_LOCK:
        entry = _SNAPSHOT_CACHE.get(key)
    if entry is not None:
        effective_ttl = degraded_ttl if entry[1].get("degraded") else ttl
        if (time.monotonic() - entry[0]) <= effective_ttl:
            return entry[1], False
    with _FETCH_LOCK:
        with _CACHE_LOCK:
            entry = _SNAPSHOT_CACHE.get(key)
        if entry is not None:
            effective_ttl = degraded_ttl if entry[1].get("degraded") else ttl
            if (time.monotonic() - entry[0]) <= effective_ttl:
                return entry[1], False
        fallback = entry[1] if entry else _load_persisted(ctx)
        if entry is None and fallback is not None:
            age = _age_seconds(fallback, ctx.now_utc)
            if age is not None and -60 <= age <= ttl:
                with _CACHE_LOCK:
                    _SNAPSHOT_CACHE[key] = (time.monotonic(), fallback)
                return fallback, age > stale_after
        try:
            snapshot = fetch_real_snapshot(ctx)
        except AppError:
            if fallback is not None:
                logger.warning("weather 上游失败，返回上次结果（陈旧）")
                return fallback, True
            raise
        with _CACHE_LOCK:
            _SNAPSHOT_CACHE[key] = (time.monotonic(), snapshot)
        _persist_snapshot(ctx, snapshot)
        return snapshot, False


def get_cached_snapshot(ctx: PlatformContext) -> tuple[dict[str, Any], bool] | None:
    """summary/alerts 用：只读缓存/已落盘结果，不主动抓取。"""
    if ctx.demo_mode:
        return build_demo_snapshot(ctx), False
    key = _cache_key(ctx)
    with _CACHE_LOCK:
        entry = _SNAPSHOT_CACHE.get(key)
    snapshot = entry[1] if entry else _load_persisted(ctx)
    if snapshot is None:
        return None
    stale_after = float(_upstream_cfg().get("stale_after_s", 1800))
    age = _age_seconds(snapshot, ctx.now_utc)
    return snapshot, bool(age is not None and age > stale_after)


# --------------------------------------------------------------------------
# 视图映射
# --------------------------------------------------------------------------

def _source_refs(ctx: PlatformContext, snapshot: dict[str, Any], stale: bool) -> list[SourceRef]:
    as_of = _dt(snapshot.get("as_of_utc")) or ctx.now_utc
    if snapshot.get("demo_mode"):
        return [SourceRef(name="示例数据", updated_at_utc=as_of, stale=False)]
    refs: list[SourceRef] = []
    cur_sources = [str(s) for s in (snapshot.get("current_sources") or []) if s]
    if cur_sources:
        refs.append(
            SourceRef(
                name=f"气象实况（{' / '.join(cur_sources)}）",
                updated_at_utc=as_of,
                stale=stale,
            )
        )
    fc_sources = [str(s) for s in (snapshot.get("forecast_sources") or []) if s]
    if fc_sources:
        refs.append(
            SourceRef(
                name=f"{_forecast_hours()}h 预报（{' / '.join(fc_sources)}）",
                updated_at_utc=as_of,
                stale=stale,
            )
        )
    return refs


def _station_views(ctx: PlatformContext, snapshot: dict[str, Any]) -> list[schemas.StationWeather]:
    th = thresholds()
    fade_settings = _fade_settings()
    raw_stations = snapshot.get("stations") or {}
    out: list[schemas.StationWeather] = []
    for station in station_source.list_stations(ctx):
        raw = raw_stations.get(station.id) or {}
        cur = raw.get("current") or {}
        fc = raw.get("forecast") or {}
        rain = _num(cur.get("precip_rate_mm_h"))
        gust = _num(cur.get("wind_gust_ms"))
        fc_points = fc.get("points") or []
        fc_cutoff = ctx.now_utc + timedelta(hours=_forecast_hours())

        def _peak(field: str) -> tuple[float | None, datetime | None]:
            best_v: float | None = None
            best_t: datetime | None = None
            for p in fc_points:
                v = _num(p.get(field))
                t = _dt(p.get("valid_at"))
                if v is None or t is None or t > fc_cutoff:
                    continue
                if best_v is None or v > best_v:
                    best_v, best_t = v, t
            return best_v, best_t

        fc_rain, fc_rain_at = _peak("precip_rate_mm_h")
        fc_gust, fc_gust_at = _peak("wind_gust_ms")
        fade = rain_fade.analyze_station_rain_fade(
            station,
            fc_points,
            elevation_deg=fade_settings["elevation_deg"],
            default_frequency_ghz=fade_settings["default_frequency_ghz"],
            default_polarization=fade_settings["default_polarization"],
            default_clear_sky_margin_db=fade_settings["default_clear_sky_margin_db"],
        )
        fade_peak = None
        if fade is not None:
            candidates = [
                point
                for point in fade.points
                if point.attenuation_db is not None and point.valid_at <= fc_cutoff
            ]
            if candidates:
                fade_peak = max(candidates, key=lambda point: point.attenuation_db or 0.0)
        fade_severity = (
            rain_fade.fade_severity(fade.link, fade_peak.attenuation_db)
            if fade is not None and fade_peak is not None
            else "info"
        )
        severity = _max_sev(
            rain_severity(rain, th),
            gust_severity(gust, th),
            rain_severity(fc_rain, th),
            gust_severity(fc_gust, th),
            fade_severity,
        )
        source_name = cur.get("source")
        gust_source = (cur.get("field_sources") or {}).get("wind_gust_ms") or source_name
        status_label = f"降雨 {_fmt(rain)} mm/h · 阵风 {_fmt(gust)} m/s"
        if fade_peak is not None:
            status_label += f" · 24h最大雨衰 {_fmt(fade_peak.attenuation_db)} dB"
        out.append(
            schemas.StationWeather(
                station_id=station.id,
                name=station.name,
                lat_deg=station.lat_deg,
                lon_deg=station.lon_deg,
                alt_m=station.alt_m,
                region=station.region,
                antennas=_antenna_counts(station),
                antennas_total=len(station.antennas),
                antennas_enabled=sum(1 for antenna in station.antennas if antenna.enabled),
                station_enabled=station.enabled,
                station_outage_now=station.outage_now,
                station_outage_count=station.outage_count,
                antenna_status=_antenna_statuses(station),
                observed_at_utc=_dt(cur.get("observed_at")),
                precip_rate_mm_h=rain,
                wind_gust_ms=gust,
                wind_speed_ms=_num(cur.get("wind_speed_ms")),
                temperature_c=_num(cur.get("temperature_c")),
                precip_type=cur.get("precip_type") if isinstance(cur.get("precip_type"), str) else None,
                source_name=str(source_name) if source_name else None,
                gust_source_name=str(gust_source) if gust_source else None,
                rain_severity=rain_severity(rain, th),
                gust_severity=gust_severity(gust, th),
                severity=severity,
                status_label=status_label,
                forecast_max_rain_mm_h=fc_rain,
                forecast_max_rain_at_utc=fc_rain_at,
                forecast_max_gust_ms=fc_gust,
                forecast_max_gust_at_utc=fc_gust_at,
                forecast_source_name=str(fc.get("source")) if fc.get("source") else None,
                rain_fade_max_24h_db=fade_peak.attenuation_db if fade_peak else None,
                rain_fade_max_at_utc=fade_peak.valid_at if fade_peak else None,
                rain_fade_remaining_margin_db=fade_peak.remaining_margin_db if fade_peak else None,
                rain_fade_rate_mbps=fade_peak.rate_mbps if fade_peak else None,
                rain_fade_max_rate_mbps=fade.link.max_data_rate_mbps if fade is not None else None,
                rain_fade_antenna_id=fade.link.antenna_id if fade is not None else None,
                rain_fade_frequency_ghz=fade.link.frequency_ghz if fade is not None else None,
                rain_fade_elevation_deg=fade.link.elevation_deg if fade is not None else None,
                rain_fade_severity=fade_severity,
            )
        )
    return out


def _map_spec(ctx: PlatformContext, snapshot: dict[str, Any], items: list[schemas.StationWeather]) -> MapSpec:
    demo = bool(snapshot.get("demo_mode"))
    hours = _forecast_hours()
    markers: list[MapMarker] = []
    for st in items:
        detail = (
            f"实况 {_fmt(st.precip_rate_mm_h)} mm/h · 阵风 {_fmt(st.wind_gust_ms)} m/s"
            f"（{st.source_name or '—'}）｜{hours}h 峰值 降雨 {_fmt(st.forecast_max_rain_mm_h)} mm/h · "
            f"阵风 {_fmt(st.forecast_max_gust_ms)} m/s"
            f"｜站址{'启用' if st.station_enabled else '停用'}"
            f"{'·维护中' if st.station_outage_now else ''}"
            f" · 天线 {st.antennas_enabled}/{st.antennas_total} 启用"
            f" · 24h 最大雨衰 {_fmt(st.rain_fade_max_24h_db)} dB"
            f"（余量 {_fmt(st.rain_fade_remaining_margin_db)} dB）"
        )
        if demo:
            detail += "｜示例数据"
        markers.append(
            MapMarker(
                id=st.station_id,
                kind="station",
                label=st.name,
                lat_deg=st.lat_deg,
                lon_deg=st.lon_deg,
                severity=st.severity,
                status_label=st.status_label,
                detail=detail,
            )
        )
    return MapSpec(
        map_id="weather.station_status",
        title="地面站降雨与阵风态势",
        subtitle=("示例数据（非真实观测）" if demo else f"后端直连上游实况 + {hours}h 预报峰值"),
        markers=markers,
        legend=[
            MapLegendItem(severity="info", label="正常"),
            MapLegendItem(severity="watch", label="关注"),
            MapLegendItem(severity="warning", label="警告"),
            MapLegendItem(severity="critical", label="严重"),
        ],
    )


def _alerts(ctx: PlatformContext, snapshot: dict[str, Any], items: list[schemas.StationWeather]) -> list[Alert]:
    """由同一份快照生成降雨/阵风告警（实况与 24h 预报峰值取较严重者）。"""
    th = thresholds()
    demo = bool(snapshot.get("demo_mode"))
    now = ctx.now_utc
    hours = _forecast_hours()
    end = now + timedelta(hours=hours)
    sources = _source_refs(ctx, snapshot, stale=False)
    tag = "（示例）" if demo else ""
    out: list[Alert] = []
    stations_by_id = {st.id: st for st in station_source.list_stations(ctx)}
    for st in items:
        record = stations_by_id.get(st.station_id)
        ka_ids = record.ka_antenna_ids if record is not None else ()
        all_antenna_ids = record.antenna_ids if record is not None else ()
        rain_entities = [EntityRef(type="station", id=st.station_id)] + [
            EntityRef(type="antenna", id=antenna_id) for antenna_id in ka_ids[:2]
        ]
        gust_entities = [EntityRef(type="station", id=st.station_id)] + [
            EntityRef(type="antenna", id=antenna_id) for antenna_id in all_antenna_ids[:2]
        ]
        deep_link = (
            f"/m/weather?station_id={st.station_id}&start_utc={to_utc_z(now)}&end_utc={to_utc_z(end)}"
        )
        # 降雨（实况 + 24h 预报峰值）
        cur_rain = st.precip_rate_mm_h
        fc_rain = st.forecast_max_rain_mm_h
        peak_rain = max([v for v in (cur_rain, fc_rain) if v is not None], default=None)
        rain_sev = rain_severity(peak_rain, th)
        if rain_sev != "info" and peak_rain is not None:
            from_forecast = fc_rain is not None and (cur_rain is None or fc_rain > cur_rain)
            peak_at = st.forecast_max_rain_at_utc if from_forecast and st.forecast_max_rain_at_utc else now
            valid_to = max(peak_at + timedelta(hours=1), now + timedelta(hours=1))
            out.append(
                Alert(
                    id=f"weather:rain-rate:{st.station_id}",
                    module_id=MODULE_ID,
                    severity=rain_sev,
                    title=f"{st.name}站降雨达到{_SEV_LABEL[rain_sev]}阈值（{peak_rain:.1f} mm/h）{tag}",
                    description=(
                        f"{'预计' if from_forecast else '当前'}降雨率 {peak_rain:.2f} mm/h"
                        f"（关注≥{th.get('rain_rate_watch_mm_h', 2.5):g} / 警告≥{th.get('rain_rate_warning_mm_h', 10):g} / "
                        f"严重≥{th.get('rain_rate_critical_mm_h', 25):g} mm/h），Ka 频段雨衰风险升高。"
                        f"数据来源：{'示例数据' if demo else '后端直连上游气象实况与 24h 预报'}。"
                    ),
                    raised_at_utc=now,
                    valid_from_utc=now,
                    valid_to_utc=valid_to,
                    entities=rain_entities,
                    metrics={
                        "precip_rate_mm_h": round(peak_rain, 3),
                        "threshold_watch_mm_h": th.get("rain_rate_watch_mm_h", 2.5),
                        "threshold_warning_mm_h": th.get("rain_rate_warning_mm_h", 10.0),
                        "threshold_critical_mm_h": th.get("rain_rate_critical_mm_h", 25.0),
                    },
                    sources=sources,
                    deep_link=deep_link,
                )
            )
        # 阵风（实况 + 24h 预报峰值）
        cur_gust = st.wind_gust_ms
        fc_gust = st.forecast_max_gust_ms
        peak_gust = max([v for v in (cur_gust, fc_gust) if v is not None], default=None)
        gust_sev = gust_severity(peak_gust, th)
        if gust_sev != "info" and peak_gust is not None:
            from_forecast = fc_gust is not None and (cur_gust is None or fc_gust > cur_gust)
            peak_at = st.forecast_max_gust_at_utc if from_forecast and st.forecast_max_gust_at_utc else now
            valid_to = max(peak_at + timedelta(hours=1), now + timedelta(hours=1))
            gust_src = st.gust_source_name or "—"
            gust_source_text = (
                "示例数据" if demo
                else f"后端直连上游气象实况（阵风 {gust_src}）与 24h 预报"
            )
            out.append(
                Alert(
                    id=f"weather:wind-gust:{st.station_id}",
                    module_id=MODULE_ID,
                    severity=gust_sev,
                    title=f"{st.name}站阵风达到{_SEV_LABEL[gust_sev]}阈值（{peak_gust:.1f} m/s）{tag}",
                    description=(
                        f"{'预计' if from_forecast else '当前'}阵风 {peak_gust:.2f} m/s"
                        f"（关注≥{th.get('wind_gust_watch_ms', 10):g} / 警告≥{th.get('wind_gust_warning_ms', 17):g} / "
                        f"严重≥{th.get('wind_gust_critical_ms', 25):g} m/s），请按天线防风规程评估收藏。"
                        f"数据来源：{gust_source_text}。"
                    ),
                    raised_at_utc=now,
                    valid_from_utc=now,
                    valid_to_utc=valid_to,
                    entities=gust_entities,
                    metrics={
                        "wind_gust_ms": round(peak_gust, 3),
                        "threshold_watch_ms": th.get("wind_gust_watch_ms", 10.0),
                        "threshold_warning_ms": th.get("wind_gust_warning_ms", 17.0),
                        "threshold_critical_ms": th.get("wind_gust_critical_ms", 25.0),
                    },
                    sources=sources,
                    deep_link=deep_link,
                )
            )
        # Ka 雨衰（24h 预报峰值，按 B 模块天线速率档分级）
        fade_sev = st.rain_fade_severity
        if fade_sev != "info" and st.rain_fade_max_24h_db is not None:
            peak_at = st.rain_fade_max_at_utc or now
            valid_to = max(peak_at + timedelta(hours=1), now + timedelta(hours=1))
            fade_entities = [EntityRef(type="station", id=st.station_id)]
            if st.rain_fade_antenna_id:
                fade_entities.append(EntityRef(type="antenna", id=st.rain_fade_antenna_id))
            detail_parts = [f"{st.rain_fade_max_24h_db:.2f} dB"]
            if st.rain_fade_frequency_ghz is not None:
                detail_parts.append(f"{st.rain_fade_frequency_ghz:g} GHz")
            if st.rain_fade_remaining_margin_db is not None:
                detail_parts.append(f"剩余余量 {st.rain_fade_remaining_margin_db:.2f} dB")
            if st.rain_fade_rate_mbps is not None:
                rate_text = f"可用速率 {st.rain_fade_rate_mbps:.0f} Mbps"
                if st.rain_fade_max_rate_mbps is not None:
                    rate_text += f"（最高 {st.rain_fade_max_rate_mbps:.0f} Mbps）"
                detail_parts.append(rate_text)
            metrics = {"peak_attenuation_db": round(st.rain_fade_max_24h_db, 3)}
            if st.rain_fade_frequency_ghz is not None:
                metrics["frequency_ghz"] = st.rain_fade_frequency_ghz
            if st.rain_fade_remaining_margin_db is not None:
                metrics["remaining_margin_db"] = round(st.rain_fade_remaining_margin_db, 3)
            if st.rain_fade_max_rate_mbps is not None:
                metrics["max_data_rate_mbps"] = st.rain_fade_max_rate_mbps
            out.append(
                Alert(
                    id=f"weather:rain-fade:{st.station_id}:{st.rain_fade_antenna_id or 'ka'}",
                    module_id=MODULE_ID,
                    severity=fade_sev,
                    title=f"{st.name}站 Ka 雨衰达到{_SEV_LABEL[fade_sev]}阈值（{st.rain_fade_max_24h_db:.1f} dB）{tag}",
                    description=(
                        f"未来24小时 Ka 雨衰峰值 {', '.join(detail_parts)}。"
                        f"数据来源：{'示例数据' if demo else 'Open-Meteo 逐小时预报 + ITU-R P.838/P.618 简化模型（天线参数来自调度中心）'}。"
                    ),
                    raised_at_utc=now,
                    valid_from_utc=now,
                    valid_to_utc=valid_to,
                    entities=fade_entities,
                    metrics=metrics,
                    sources=sources,
                    deep_link=deep_link,
                )
            )
    order = {"critical": 0, "warning": 1, "watch": 2, "info": 3}
    out.sort(key=lambda a: (order.get(a.severity, 9), a.id))
    return out


def _kpis(items: list[schemas.StationWeather], alerts: list[Alert]) -> list[KpiItem]:
    th = thresholds()
    hours = _forecast_hours()

    def _best(attr: str) -> tuple[float | None, schemas.StationWeather | None]:
        cands = [(getattr(s, attr), s) for s in items if getattr(s, attr) is not None]
        if not cands:
            return None, None
        value, station = max(cands, key=lambda x: x[0])
        return float(value), station

    max_gust, gust_st = _best("wind_gust_ms")
    max_rain, rain_st = _best("precip_rate_mm_h")
    fc_gust, fcg_st = _best("forecast_max_gust_ms")
    fc_rain, fcr_st = _best("forecast_max_rain_mm_h")
    affected = [s for s in items if s.severity != "info"]
    affected_sev: Severity = "info"
    for s in affected:
        affected_sev = _max_sev(affected_sev, s.severity)
    alert_sev: Severity = "info"
    for a in alerts:
        alert_sev = _max_sev(alert_sev, a.severity)
    return [
        KpiItem(
            key="max_wind_gust", label="最大阵风（实况）",
            value=round(max_gust, 1) if max_gust is not None else None, unit="m/s",
            severity=gust_severity(max_gust, th),
            hint=(
                f"{gust_st.name}站 · 关注≥{th.get('wind_gust_watch_ms', 10):g} / 警告≥{th.get('wind_gust_warning_ms', 17):g} m/s"
                if gust_st else "无数据"
            ),
        ),
        KpiItem(
            key="max_precip_rate", label="最大降雨率（实况）",
            value=round(max_rain, 2) if max_rain is not None else None, unit="mm/h",
            severity=rain_severity(max_rain, th),
            hint=(
                f"{rain_st.name}站 · 关注≥{th.get('rain_rate_watch_mm_h', 2.5):g} / 警告≥{th.get('rain_rate_warning_mm_h', 10):g} mm/h"
                if rain_st else "无数据"
            ),
        ),
        KpiItem(
            key="forecast_max_gust", label=f"{hours}h 最大阵风（预报）",
            value=round(fc_gust, 1) if fc_gust is not None else None, unit="m/s",
            severity=gust_severity(fc_gust, th),
            hint=f"{fcg_st.name}站 · {hours}h 预报" if fcg_st else "无数据",
        ),
        KpiItem(
            key="forecast_max_rain", label=f"{hours}h 最大降雨（预报）",
            value=round(fc_rain, 2) if fc_rain is not None else None, unit="mm/h",
            severity=rain_severity(fc_rain, th),
            hint=f"{fcr_st.name}站 · {hours}h 预报" if fcr_st else "无数据",
        ),
        KpiItem(
            key="affected_stations", label="受影响站点（≥关注）",
            value=len(affected), unit="个", severity=affected_sev,
            hint=f"共 {len(items)} 站，阈值见 config/modules/weather.yaml",
        ),
        KpiItem(
            key="alert_count", label="当前有效告警",
            value=len(alerts), unit="条", severity=alert_sev,
            hint="降雨/阵风/Ka 雨衰告警（实况与预报峰值）",
        ),
    ]


def _overview_from_snapshot(
    ctx: PlatformContext, snapshot: dict[str, Any], stale: bool
) -> schemas.WeatherOverview:
    demo = bool(snapshot.get("demo_mode"))
    now = ctx.now_utc
    hours = _forecast_hours()
    items = _station_views(ctx, snapshot)
    alerts = _alerts(ctx, snapshot, items)
    _ensure_artifact(ctx, snapshot, items)
    extreme_warnings.write_artifact(ctx, load_weather_config())
    radar_cfg = _radar_cfg()
    radar_available = bool(not demo and str(radar_cfg.get("meta_url", "")).strip())
    notes_parts: list[str] = []
    if demo:
        notes_parts.append(demo_note())
    else:
        notes_parts.extend(str(w) for w in (snapshot.get("warnings") or []))
        if stale:
            notes_parts.append("结果已陈旧，显示上次抓取的数据")
    return schemas.WeatherOverview(
        generated_at_utc=_dt(snapshot.get("generated_at_utc")) or now,
        as_of_utc=_dt(snapshot.get("as_of_utc")) or now,
        window=TimeWindow(start_utc=now, end_utc=now + timedelta(hours=hours)),
        forecast_hours=hours,
        demo_mode=demo,
        stale=stale,
        degraded=bool(snapshot.get("degraded")),
        kpis=_kpis(items, alerts),
        stations=items,
        map=_map_spec(ctx, snapshot, items),
        alert_count=len(alerts),
        radar_available=radar_available,
        sources=_source_refs(ctx, snapshot, stale),
        notes="；".join(p for p in notes_parts if p) or None,
    )


def get_overview(ctx: PlatformContext) -> schemas.WeatherOverview:
    snapshot, stale = get_snapshot(ctx)
    return _overview_from_snapshot(ctx, snapshot, stale)


def refresh_overview(ctx: PlatformContext) -> schemas.WeatherOverview:
    """手动补数据：忽略缓存 TTL 重新抓取实况与预报；失败保留上次结果并抛错。"""
    if ctx.demo_mode:
        return get_overview(ctx)
    with _FETCH_LOCK:
        snapshot = fetch_real_snapshot(ctx)
        with _CACHE_LOCK:
            _SNAPSHOT_CACHE[_cache_key(ctx)] = (time.monotonic(), snapshot)
        _persist_snapshot(ctx, snapshot)
    return _overview_from_snapshot(ctx, snapshot, False)


# --------------------------------------------------------------------------
# 趋势（ChartSpec）
# --------------------------------------------------------------------------

def _clean_points(raw_points: list[tuple[datetime, float | None]]) -> list[ChartPoint]:
    points: list[ChartPoint] = []
    for t, v in raw_points:
        if points and t <= points[-1].time_utc:
            continue
        points.append(ChartPoint(time_utc=t, value=round(v, 2) if v is not None else None))
    return points


def build_series(
    ctx: PlatformContext,
    station_id: str | None,
    metric: str,
    antenna_id: str | None = None,
    elevation_deg: float | None = None,
) -> ChartSpec:
    station = _resolve_station(ctx, station_id)
    cfg = load_weather_config()
    th = thresholds()
    up = _upstream_cfg()
    horizon_hours = _forecast_horizon_hours()
    if metric in ("rain_rate", "wind_gust"):
        snapshot, stale = get_snapshot(ctx)
        demo = bool(snapshot.get("demo_mode"))
        raw = ((snapshot.get("stations") or {}).get(station.id) or {})
        forecast = raw.get("forecast") or {}
        field = "precip_rate_mm_h" if metric == "rain_rate" else "wind_gust_ms"
        pts_raw: list[tuple[datetime, float | None]] = []
        for p in forecast.get("points") or []:
            t = _dt(p.get("valid_at"))
            if t is not None:
                pts_raw.append((t, _num(p.get(field))))
        points = _clean_points(pts_raw)
        if metric == "rain_rate":
            title = f"未来{horizon_hours}小时降雨率预报"
            y_axis = YAxis(label="降雨率", unit="mm/h")
            chart_thresholds = [
                ChartThreshold(value=th.get("rain_rate_watch_mm_h", 2.5), label="关注", severity="watch"),
                ChartThreshold(value=th.get("rain_rate_warning_mm_h", 10.0), label="警告", severity="warning"),
                ChartThreshold(value=th.get("rain_rate_critical_mm_h", 25.0), label="严重", severity="critical"),
            ]
            series_label = "降雨率"
            sev_of = lambda v: rain_severity(v, th)  # noqa: E731
        else:
            title = f"未来{horizon_hours}小时阵风预报"
            y_axis = YAxis(label="阵风", unit="m/s")
            chart_thresholds = [
                ChartThreshold(value=th.get("wind_gust_watch_ms", 10.0), label="关注", severity="watch"),
                ChartThreshold(value=th.get("wind_gust_warning_ms", 17.0), label="警告", severity="warning"),
                ChartThreshold(value=th.get("wind_gust_critical_ms", 25.0), label="严重", severity="critical"),
            ]
            series_label = "阵风"
            sev_of = lambda v: gust_severity(v, th)  # noqa: E731
        annotations: list[ChartAnnotation] = []
        valued = [(p.value, p.time_utc) for p in points if p.value is not None]
        if valued:
            peak_v, peak_t = max(valued, key=lambda x: x[0])
            annotations.append(ChartAnnotation(time_utc=peak_t, label=f"峰值 {peak_v:.1f}", severity=sev_of(peak_v)))
        src = forecast.get("source") or "—"
        subtitle = (
            f"{station.name}（{station.id}） · 示例数据"
            if demo
            else f"{station.name}（{station.id}） · {horizon_hours}h 预报（{src}）"
        )
        if stale and not demo:
            subtitle += " · 上次结果"
        return ChartSpec(
            chart_id=f"weather.{metric}",
            title=title,
            subtitle=subtitle,
            y_axis=y_axis,
            series=[ChartSeries(id=metric, label=series_label, type="line", points=points)],
            thresholds=chart_thresholds,
            annotations=annotations,
        )
    if metric == "rain_fade":
        snapshot, stale = get_snapshot(ctx)
        demo = bool(snapshot.get("demo_mode"))
        raw = ((snapshot.get("stations") or {}).get(station.id) or {})
        forecast = raw.get("forecast") or {}
        settings = _fade_settings()
        if antenna_id:
            selected_antenna = next((a for a in station.antennas if a.id == antenna_id), None)
            if selected_antenna is None:
                raise AppError(
                    "NOT_FOUND",
                    404,
                    "天线不存在",
                    f"站点 {station.id} 下不存在天线 {antenna_id}",
                )
            if not rain_fade.is_ka_antenna(selected_antenna):
                raise AppError(
                    "BAD_REQUEST",
                    400,
                    "天线频段不支持",
                    f"Ka 雨衰仅支持 Ka/KAS 天线，{selected_antenna.id} 的频段为 {selected_antenna.band_mode}",
                )
        fade_elevation = settings["elevation_deg"] if elevation_deg is None else float(elevation_deg)
        if not 5.0 <= fade_elevation <= 90.0:
            raise AppError("BAD_REQUEST", 400, "参数不合法", "雨衰仰角需在 5~90° 之间")
        fade = rain_fade.analyze_station_rain_fade(
            station,
            forecast.get("points") or [],
            elevation_deg=fade_elevation,
            default_frequency_ghz=settings["default_frequency_ghz"],
            default_polarization=settings["default_polarization"],
            default_clear_sky_margin_db=settings["default_clear_sky_margin_db"],
            antenna_id=antenna_id,
        )
        if fade is None:
            return ChartSpec(
                chart_id="weather.rain_fade",
                title=f"未来{horizon_hours}小时 Ka 雨衰趋势",
                subtitle=f"{station.name}（{station.id}） · 无可用 Ka 天线",
                y_axis=YAxis(label="雨衰", unit="dB"),
                series=[ChartSeries(id="attenuation", label="雨衰", type="line", points=[])],
                thresholds=[],
                annotations=[],
            )
        points = _clean_points([(p.valid_at, p.attenuation_db) for p in fade.points])
        annotations: list[ChartAnnotation] = []
        valued = [(p.value, p.time_utc) for p in points if p.value is not None]
        if valued:
            peak_v, peak_t = max(valued, key=lambda x: x[0])
            if peak_v > 0.0:
                annotations.append(
                    ChartAnnotation(
                        time_utc=peak_t,
                        label=f"峰值 {peak_v:.1f} dB",
                        severity=rain_fade.fade_severity(fade.link, peak_v),
                    )
                )
        source = forecast.get("source") or "—"
        antenna_text = (
            f"{fade.link.antenna_name}（{fade.link.antenna_id}，{fade.link.band_mode}"
            f"{'，停用' if not fade.link.antenna_enabled else ''}）"
        )
        band_text = (
            f"{fade.link.frequency_ghz:g} GHz · {_polarization_label(fade.link.polarization)} · "
            f"晴空余量 {fade.link.clear_sky_margin_db:g} dB"
        )
        if demo:
            subtitle = (
                f"{station.name}（{station.id}） · 示例数据 · Ka 天线 {antenna_text} · {band_text} · "
                f"仰角 {fade.link.elevation_deg:g}°"
            )
        else:
            subtitle = (
                f"{station.name}（{station.id}） · {horizon_hours}h 预报（{source}） · "
                f"Ka 天线 {antenna_text} · {band_text} · "
                f"仰角 {fade.link.elevation_deg:g}°"
            )
            if stale:
                subtitle += " · 上次结果"
        subtitle += " · ITU-R P.838/P.618 简化（工程估算）"
        return ChartSpec(
            chart_id="weather.rain_fade",
            title=f"未来{horizon_hours}小时 Ka 雨衰趋势（{fade.link.frequency_ghz:g} GHz）",
            subtitle=subtitle,
            y_axis=YAxis(label="雨衰", unit="dB"),
            series=[ChartSeries(id="attenuation", label="雨衰", type="line", points=points)],
            thresholds=[
                ChartThreshold(value=value, label=label, severity=severity)
                for value, label, severity in rain_fade.rain_fade_thresholds(fade.link)
            ],
            annotations=annotations,
        )
    raise AppError("BAD_REQUEST", 400, "参数不合法", "metric 仅支持 rain_rate / wind_gust / rain_fade")


# --------------------------------------------------------------------------
# 雷达代理（RainViewer 帧/瓦片 + Esri 底图；与 ENV Gateway 看板雷达视图同源）
# --------------------------------------------------------------------------

def _http_get_bytes(url: str, timeout: float, retries: int = 1) -> tuple[bytes, str]:
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with httpx.Client(timeout=timeout, follow_redirects=True, headers={"User-Agent": UA}, trust_env=False) as client:
                resp = client.get(url)
            if resp.status_code == 200 and resp.content:
                ctype = (resp.headers.get("content-type") or "").split(";")[0].strip()
                return resp.content, ctype
            last = RuntimeError(f"HTTP {resp.status_code}")
        except httpx.TimeoutException as exc:
            last = exc
        except httpx.HTTPError as exc:
            last = exc
        if attempt < retries:
            time.sleep(0.3 * (attempt + 1))
    raise AppError("UPSTREAM_ERROR", 502, "雷达数据源不可用", "雷达数据获取失败，请稍后重试", retryable=True)


def _radar_meta(cfg: dict[str, Any], force: bool = False) -> dict[str, Any]:
    """返回 {'host': ..., 'paths': {frame_id: path}}；带 TTL 缓存。"""
    meta_url = str(cfg.get("meta_url", "")).strip()
    ttl = float(cfg.get("frames_ttl_s", 300))
    with _RADAR_LOCK:
        cached = _RADAR_META.get(meta_url)
        if cached is not None and not force and (time.monotonic() - cached[0]) <= ttl:
            return cached[1]
    content, _ctype = _http_get_bytes(meta_url, timeout=float(cfg.get("timeout_s", 6.0)), retries=1)
    try:
        meta = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AppError("UPSTREAM_ERROR", 502, "雷达数据源不可用", "雷达帧元数据格式不合法", retryable=True) from exc
    # 主机白名单：只允许配置的 RainViewer 瓦片主机，避免变成任意 URL 代理
    tile_host = str(cfg.get("tile_host") or "").rstrip("/")
    meta_host = str(meta.get("host") or "").rstrip("/")
    allowed = {h for h in (tile_host, "https://tilecache.rainviewer.com") if h}
    host = meta_host if meta_host in allowed else tile_host
    radar = meta.get("radar") if isinstance(meta.get("radar"), dict) else {}
    paths: dict[str, str] = {}
    for frame in radar.get("past") or []:
        if not isinstance(frame, dict):
            continue
        ts = frame.get("time")
        path = frame.get("path")
        if (
            isinstance(ts, (int, float))
            and not isinstance(ts, bool)
            and isinstance(path, str)
            and _RADAR_PATH_RE.fullmatch(path)
        ):
            paths[str(int(ts))] = path
    if not host or not paths:
        raise AppError("UPSTREAM_ERROR", 502, "雷达数据源不可用", "雷达帧元数据为空", retryable=True)
    result = {"host": host, "paths": paths}
    with _RADAR_LOCK:
        _RADAR_META[meta_url] = (time.monotonic(), result)
    return result


def get_radar_frames(ctx: PlatformContext) -> schemas.RadarFrames:
    cfg = _radar_cfg()
    now = ctx.now_utc
    if ctx.demo_mode:
        return schemas.RadarFrames(
            generated_at_utc=now, as_of_utc=now, available=False, demo_mode=True,
            note="演示模式不加载在线雷达",
        )
    if not str(cfg.get("meta_url", "")).strip():
        return schemas.RadarFrames(
            generated_at_utc=now, as_of_utc=now, available=False, note="未配置雷达数据源",
        )
    try:
        meta = _radar_meta(cfg)
    except AppError as exc:
        logger.warning("雷达帧获取失败：%s", exc.detail)
        return schemas.RadarFrames(
            generated_at_utc=now, as_of_utc=now, available=False, note=exc.detail,
        )
    frames: list[schemas.RadarFrame] = []
    for fid in sorted(meta["paths"].keys(), key=lambda k: int(k)):
        frames.append(
            schemas.RadarFrame(
                frame_id=fid,
                time_utc=datetime.fromtimestamp(int(fid), tz=timezone.utc),
                tile_url_template=f"/api/v1/weather/radar/tiles/{fid}/{{z}}/{{x}}/{{y}}",
            )
        )
    return schemas.RadarFrames(
        generated_at_utc=now, as_of_utc=now, available=bool(frames),
        frames=frames,
        basemap_url_template="/api/v1/weather/radar/basemap/{z}/{x}/{y}",
        min_zoom=int(cfg.get("min_zoom", 3)), max_zoom=int(cfg.get("max_zoom", 8)),
        attribution="Weather data by RainViewer（rainviewer.com）· 底图 © Esri",
        note=None,
    )


def _validate_tile(z: int, x: int, y: int, max_zoom: int = 10) -> None:
    if z < 0 or z > max_zoom or x < 0 or y < 0 or x >= (1 << z) or y >= (1 << z):
        raise AppError("BAD_REQUEST", 400, "瓦片坐标不合法", f"z 须在 0..{max_zoom}，x/y 须在 0..2^z-1")


def _cached_tile(key: tuple[Any, ...], loader) -> tuple[bytes, str]:
    size = max(16, int(_radar_cfg().get("tile_cache_size", 256)))
    with _RADAR_LOCK:
        hit = _TILE_CACHE.get(key)
        if hit is not None:
            _TILE_CACHE.move_to_end(key)
            return hit
    content, ctype = loader()
    with _RADAR_LOCK:
        _TILE_CACHE[key] = (content, ctype)
        _TILE_CACHE.move_to_end(key)
        while len(_TILE_CACHE) > size:
            _TILE_CACHE.popitem(last=False)
    return content, ctype


def get_radar_tile(ctx: PlatformContext, frame_id: int, z: int, x: int, y: int) -> tuple[bytes, str]:
    if ctx.demo_mode:
        raise AppError("NOT_FOUND", 404, "雷达不可用", "演示模式不加载在线雷达")
    cfg = _radar_cfg()
    if not str(cfg.get("meta_url", "")).strip():
        raise AppError("NOT_FOUND", 404, "雷达不可用", "未配置雷达数据源")
    _validate_tile(z, x, y, 10)
    meta = _radar_meta(cfg)
    path = meta["paths"].get(str(frame_id))
    if path is None:
        try:
            meta = _radar_meta(cfg, force=True)
        except AppError:
            meta = {"host": meta["host"], "paths": meta["paths"]}
        path = meta["paths"].get(str(frame_id))
    if path is None:
        raise AppError("NOT_FOUND", 404, "雷达帧不存在", "雷达帧不存在或已过期，请刷新帧列表")
    url = f"{meta['host']}{path}/256/{z}/{x}/{y}/4/1_1.png"
    timeout = float(cfg.get("timeout_s", 6.0))
    content, ctype = _cached_tile(
        ("radar", str(frame_id), z, x, y),
        lambda: _http_get_bytes(url, timeout=timeout, retries=1),
    )
    return content, "image/png" if "png" in ctype or not ctype else ctype


def get_basemap_tile(ctx: PlatformContext, z: int, x: int, y: int) -> tuple[bytes, str]:
    if ctx.demo_mode:
        raise AppError("NOT_FOUND", 404, "底图不可用", "演示模式不加载在线地图")
    cfg = _radar_cfg()
    template = str(cfg.get("basemap_url", "")).strip()
    if not template:
        raise AppError("NOT_FOUND", 404, "底图不可用", "未配置底图数据源")
    _validate_tile(z, x, y, 10)
    url = template.format(z=z, x=x, y=y)
    timeout = float(cfg.get("timeout_s", 6.0))
    return _cached_tile(("base", z, x, y), lambda: _http_get_bytes(url, timeout=timeout, retries=1))


# --------------------------------------------------------------------------
# 产物、摘要与告警
# --------------------------------------------------------------------------

def _ensure_artifact(ctx: PlatformContext, snapshot: dict[str, Any], items: list[schemas.StationWeather]) -> None:
    """写入站点气象风险清单产物 var/artifacts/weather/station_risk.json（随快照刷新覆盖，供首页索引与 AI 上下文读取）。"""
    demo = bool(snapshot.get("demo_mode"))
    as_of = _dt(snapshot.get("as_of_utc")) or ctx.now_utc
    ordered = sorted(items, key=lambda s: -_SEV_RANK.get(s.severity, 0))
    top = ordered[0] if ordered else None
    if top is not None and top.severity != "info":
        summary_text = (
            f"最高风险站点：{top.name}站（{_SEV_LABEL[top.severity]}，降雨 {_fmt(top.precip_rate_mm_h)} mm/h、"
            f"阵风 {_fmt(top.wind_gust_ms)} m/s）"
        )
    else:
        summary_text = "各站点当前与预报均未达到关注阈值"
    payload_items = []
    for s in ordered:
        payload_items.append(
            {
                "station_id": s.station_id,
                "name": s.name,
                "severity": s.severity,
                "precip_rate_mm_h": s.precip_rate_mm_h,
                "wind_gust_ms": s.wind_gust_ms,
                "forecast_max_rain_mm_h": s.forecast_max_rain_mm_h,
                "forecast_max_gust_ms": s.forecast_max_gust_ms,
                "forecast_max_rain_fade_db": s.rain_fade_max_24h_db,
                "forecast_max_rain_fade_at_utc": (
                    to_utc_z(s.rain_fade_max_at_utc) if s.rain_fade_max_at_utc is not None else None
                ),
            }
        )
    fade_frequencies = sorted(
        {s.rain_fade_frequency_ghz for s in ordered if s.rain_fade_frequency_ghz is not None}
    )
    try:
        artifact_store.write(
            MODULE_ID,
            "station_risk",
            {
                "title": "站点气象风险清单" + ("（示例）" if demo else ""),
                "as_of_utc": as_of,
                "summary": summary_text,
                "data": {
                    "items": payload_items,
                    "forecast_window_hours": _forecast_hours(),
                    "rain_fade_frequency_ghz": (
                        fade_frequencies[0] if fade_frequencies else 30.0
                    ),
                    "demo_mode": demo,
                },
                "sources": _source_refs(ctx, snapshot, stale=False),
            },
        )
    except Exception as exc:  # noqa: BLE001 - 写产物失败不影响摘要
        logger.warning("写入 weather 产物失败：%s", type(exc).__name__)


def _summary_from_snapshot(
    ctx: PlatformContext, snapshot: dict[str, Any], stale: bool
) -> SituationSummary:
    th = thresholds()
    demo = bool(snapshot.get("demo_mode"))
    now = ctx.now_utc
    hours = _forecast_hours()
    as_of = _dt(snapshot.get("as_of_utc")) or now
    items = _station_views(ctx, snapshot)
    alerts = _alerts(ctx, snapshot, items)
    _ensure_artifact(ctx, snapshot, items)
    extreme_warnings.write_artifact(ctx, load_weather_config())

    prefix = "示例数据：" if demo else ""
    max_sev: Severity = "info"
    for s in items:
        max_sev = _max_sev(max_sev, s.severity)
    for a in alerts:
        max_sev = _max_sev(max_sev, a.severity)
    if alerts:
        top_alert = alerts[0]
        headline = f"{prefix}{top_alert.title.split('（示例）')[0]}"
    else:
        top_gust = max((s for s in items if s.wind_gust_ms is not None), key=lambda s: s.wind_gust_ms or 0.0, default=None)
        if top_gust is not None:
            headline = f"{prefix}{len(items)}站气象平稳，最大阵风 {top_gust.wind_gust_ms:.1f} m/s（{top_gust.name}站）"
        else:
            headline = f"{prefix}暂无站点气象数据"
    if len(headline) > 80:
        headline = headline[:79] + "…"

    findings: list[Finding] = []
    for s in sorted(items, key=lambda x: -_SEV_RANK.get(x.severity, 0)):
        if s.severity == "info" or len(findings) >= 3:
            continue
        findings.append(
            Finding(
                text=(
                    f"{prefix}{s.name}站：实况降雨 {_fmt(s.precip_rate_mm_h)} mm/h、阵风 {_fmt(s.wind_gust_ms)} m/s；"
                    f"{hours}h 预报峰值降雨 {_fmt(s.forecast_max_rain_mm_h)} mm/h、阵风 {_fmt(s.forecast_max_gust_ms)} m/s；"
                    f"{hours}h 最大 Ka 雨衰 {_fmt(s.rain_fade_max_24h_db)} dB"
                    f"（余量 {_fmt(s.rain_fade_remaining_margin_db)} dB）"
                ),
                severity=s.severity,
                refs=[EntityRef(type="station", id=s.station_id)],
            )
        )
    if not findings:
        findings.append(
            Finding(
                text=f"{prefix}{len(items)} 个站点当前实况与未来 {hours} 小时预报均未达到关注阈值",
                severity="info",
                refs=[],
            )
        )

    recs: list[Recommendation] = []
    if alerts:
        top_alert = alerts[0]
        station_refs = [e for e in top_alert.entities if e.type == "station"]
        recs.append(
            Recommendation(
                text="关注超阈值站点的降雨/阵风演变，按天线防风与 Ka 链路余量规程评估防护或调整计划。",
                priority="high" if top_alert.severity in ("warning", "critical") else "medium",
                refs=station_refs,
            )
        )
    recs.append(
        Recommendation(
            text=(
                "数据为示例 fixture。" if demo
                else "气象数据由后端直连 Open-Meteo 获取（实况 + 24h 预报）；强降水短临以实测为准，阈值须按链路预算标定。"
            ),
            priority="low",
            refs=[],
        )
    )

    headline_sev: Severity = max_sev
    return SituationSummary(
        module_id=MODULE_ID,
        module_title=MODULE_TITLE,
        status="degraded" if (stale or snapshot.get("degraded")) else "ok",
        generated_at_utc=_dt(snapshot.get("generated_at_utc")) or now,
        as_of_utc=as_of,
        window=TimeWindow(start_utc=now, end_utc=now + timedelta(hours=hours)),
        headline=headline,
        headline_severity=headline_sev,
        kpis=_kpis(items, alerts),
        findings=findings,
        recommendations=recs,
        sources=_source_refs(ctx, snapshot, stale),
        notes=(
            demo_note() if demo
            else ("；".join(str(w) for w in (snapshot.get("warnings") or [])) or ("结果已陈旧" if stale else None))
        ),
    )


def build_summary_for_ctx(ctx: PlatformContext) -> SituationSummary:
    """摘要提供者：demo 走 fixture；真实模式读缓存/上一次结果，无缓存时尝试抓取，失败返回 unavailable。"""
    if ctx.demo_mode:
        snapshot, stale = build_demo_snapshot(ctx), False
        return _summary_from_snapshot(ctx, snapshot, stale)
    cached = get_cached_snapshot(ctx)
    if cached is None:
        try:
            snapshot, stale = get_snapshot(ctx)
        except AppError as exc:
            return SituationSummary.unavailable(
                module_id=MODULE_ID,
                module_title=MODULE_TITLE,
                as_of_utc=ctx.now_utc,
                reason=exc.detail,
            )
    else:
        snapshot, stale = cached
    return _summary_from_snapshot(ctx, snapshot, stale)


def build_alerts_for_ctx(ctx: PlatformContext) -> list[Alert]:
    """告警提供者：demo 走 fixture；真实模式只读缓存/已落盘结果，不触发抓取。"""
    cached = get_cached_snapshot(ctx)
    if cached is None:
        return []
    snapshot, _stale = cached
    return _alerts(ctx, snapshot, _station_views(ctx, snapshot))


def get_extreme_warnings(ctx: PlatformContext, force: bool = False) -> schemas.ExtremeWarningsResponse:
    """极端天气预警（中央气象台 NMC，仅关注地区 + 极端类型白名单）：真实抓取缓存/演示 fixture。"""
    return extreme_warnings.get_extreme_warnings(ctx, load_weather_config(), force=force)
