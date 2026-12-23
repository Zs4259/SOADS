"""orbit 模块 service：演示模式读确定性 fixture；真实模式经 httpx/curl 调上游并缓存到 data_dir/orbit。

业务时间只使用 ctx.now_utc；summary/alerts 只读最近缓存，不触发全量算法。
"""
from __future__ import annotations

import copy
import json
import logging
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock, Thread
from typing import Any

from app.contracts.alert import Alert
from app.contracts.common import EntityRef, KpiItem, Severity, SourceRef, TimeWindow
from app.contracts.summary import Finding, Recommendation, SituationSummary
from app.contracts.visual import ChartAnnotation, ChartPoint, ChartSeries, ChartSpec, YAxis
from app.core import env_data
from app.core.artifacts import artifact_store
from app.core.config import REPO_ROOT, load_yaml
from app.core.errors import AppError
from app.core.module import PlatformContext
from app.core.timeutil import parse_utc as strict_parse_utc, to_utc_z

from . import schemas
from .cw import briefing as cw_briefing
from .cw import decay as cw_decay
from .cw import ephemeris as cw_ephemeris
from .cw import screening as cw_screening
from .cw import space_weather as cw_sw
from .cw import propagate as cw_propagate
from .cw.util import UpstreamError, UpstreamTimeout

logger = logging.getLogger("soads.orbit")

MODULE_ID = "orbit"
MODULE_TITLE = "轨道预警"
MODULE_DIR = Path(__file__).resolve().parent
_CONFIG_LOCK = Lock()
_cached_config: dict[str, Any] | None = None
_MEM_LOCK = Lock()
_mem_snapshot: dict[str, Any] | None = None
_FIXTURE: dict[str, Any] | None = None
_REFRESH_LOCK = Lock()
_recomputing: set[str] = set()
_COMPUTE_LOCK = Lock()

_RAW_TIME_KEYS = {
    "observed_at", "fetched_at", "issued_at", "kp_observed_at", "dst_observed_at",
    "f107_observed_at", "f107_90d_observed_at", "max_time", "begin_time", "end_time",
    "peak_time", "start_time", "time", "valid_until",
}
_RAW_DATE_KEYS = {"date", "start_date", "end_date", "peak_Ap_day"}
_SEVERITY_ORDER: dict[str, int] = {"info": 0, "watch": 1, "warning": 2, "critical": 3}


# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------

def load_orbit_config() -> dict[str, Any]:
    global _cached_config
    with _CONFIG_LOCK:
        if _cached_config is None:
            path = REPO_ROOT / "config" / "modules" / "orbit.yaml"
            raw = load_yaml(path) or {}
            section = raw.get("orbit", raw) if isinstance(raw, dict) else {}
            _cached_config = dict(section) if isinstance(section, dict) else {}
        return _cached_config


def reset_config_cache() -> None:
    global _cached_config
    with _CONFIG_LOCK:
        _cached_config = None


def reset_snapshot_cache() -> None:
    global _mem_snapshot
    with _MEM_LOCK:
        _mem_snapshot = None


def _demo_note(cfg: dict[str, Any]) -> str:
    return str(cfg.get("demo_note", "示例数据，非实时预报"))


def _window_presets(cfg: dict[str, Any]) -> list[int]:
    vals = cfg.get("window_presets_days", [3, 5, 7])
    return [int(x) for x in vals]


def _default_window_days(cfg: dict[str, Any]) -> int:
    return int(cfg.get("default_window_days", 7))


def _validate_window_days(window_days: int, cfg: dict[str, Any]) -> int:
    presets = _window_presets(cfg)
    if window_days not in presets:
        raise AppError(
            "BAD_REQUEST", 400, "时间窗不合法",
            f"window_days 仅支持 {', '.join(str(x) for x in presets)}，收到 {window_days}",
        )
    return window_days


def _severity_for_level(cfg: dict[str, Any], level: str) -> Severity:
    mapping = cfg.get("screening", {}).get("severity_map", {})
    sev = mapping.get(level, "info")
    return sev if sev in _SEVERITY_ORDER else "info"


def _pc_disclaimer(cfg: dict[str, Any]) -> str:
    return str(cfg.get("pc_demo", {}).get("disclaimer",
               "Pc 演示值采用 NASA CARA Foster 2D 算法 + 假设协方差，不可作为避碰决策依据。"))


def _satellites(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    sats: list[dict[str, Any]] = []
    for role_key, role in (("primaries", "primary"), ("decay_reference", "decay_reference")):
        for s in (cfg.get("satellites", {}) or {}).get(role_key, []) or []:
            sats.append({
                "satellite_id": str(s.get("id", s.get("norad_id"))),
                "norad_id": int(s.get("norad_id")),
                "name": str(s.get("name", s.get("id"))),
                "label": str(s.get("label", s.get("name", s.get("id")))),
                "cospar_id": s.get("cospar_id"),
                "regime": str(s.get("regime", "leo")),
                "role": role,
                "tle_file": s.get("tle_file"),
            })
    return sats


def _resolve_satellite(cfg: dict[str, Any], satellite_id: str | None) -> dict[str, Any]:
    sats = _satellites(cfg)
    primaries = [s for s in sats if s["role"] == "primary"]
    if satellite_id is None or satellite_id == "":
        if not primaries:
            raise AppError("MODULE_UNAVAILABLE", 503, "模块不可用", "未配置主星")
        return primaries[0]
    for s in sats:
        if s["satellite_id"] == str(satellite_id):
            return s
    raise AppError("NOT_FOUND", 404, "卫星不存在", f"未找到卫星 {satellite_id}")


# --------------------------------------------------------------------------
# 时间小工具（仅做格式转换/平移，不做业务“当前时间”）
# --------------------------------------------------------------------------

def _round_num(v: Any, nd: int = 3) -> float | None:
    if isinstance(v, (int, float)) and math.isfinite(float(v)):
        return round(float(v), nd)
    return None


def _as_utc(value: Any, default: datetime) -> datetime:
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(microsecond=0)
    if value is None or value == "":
        return default
    text = str(value).strip()
    if len(text) == 10 and text[4] == "-":
        text = text + "T00:00:00"
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return default
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0)


def _shift_time_str(s: str, delta: timedelta) -> str:
    if not delta:
        return s
    try:
        return to_utc_z(_as_utc(s, datetime(2000, 1, 1, tzinfo=timezone.utc)) + delta)
    except Exception:  # noqa: BLE001 - 非时间字符串原样返回
        return s


def _shift_snapshot(obj: Any, delta: timedelta) -> Any:
    if not delta:
        return copy.deepcopy(obj)
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(v, str):
                if k.endswith("_utc") or k in _RAW_TIME_KEYS:
                    if len(v) >= 16 and v[:2] == "20" and "T" in v:
                        out[k] = _shift_time_str(v, delta)
                    else:
                        out[k] = v
                elif k in _RAW_DATE_KEYS and len(v) == 10 and v[4] == "-":
                    try:
                        d = datetime.strptime(v, "%Y-%m-%d") + delta
                        out[k] = d.strftime("%Y-%m-%d")
                    except ValueError:
                        out[k] = v
                else:
                    out[k] = v
            else:
                out[k] = _shift_snapshot(v, delta)
        return out
    if isinstance(obj, list):
        return [_shift_snapshot(x, delta) for x in obj]
    return copy.deepcopy(obj)


# --------------------------------------------------------------------------
# fixture / 缓存 / 真实上游
# --------------------------------------------------------------------------

def _load_fixture() -> dict[str, Any]:
    global _FIXTURE
    if _FIXTURE is None:
        path = MODULE_DIR / "fixtures" / "demo.json"
        _FIXTURE = json.loads(path.read_text(encoding="utf-8"))
    return _FIXTURE


def build_demo_snapshot(ctx: PlatformContext) -> dict[str, Any]:
    fx = _load_fixture()
    anchor = _as_utc(fx.get("anchor_utc"), ctx.now_utc)
    delta = ctx.now_utc - anchor
    snap = _shift_snapshot(fx["snapshot"], delta)
    snap["demo_mode"] = True
    snap["generated_at_utc"] = to_utc_z(ctx.now_utc)
    snap["as_of_utc"] = to_utc_z(ctx.now_utc)
    return snap


def _result_dir(ctx: PlatformContext) -> Path:
    return Path(ctx.config.data_dir) / "orbit"


def _result_path(ctx: PlatformContext) -> Path:
    return _result_dir(ctx) / "last_snapshot.json"


def compute_real_snapshot(ctx: PlatformContext) -> dict[str, Any]:
    """真实模式：进程内空间天气适配器（SWPC/DONKI）+ GFZ/NOAA + CelesTrak 编目并运行算法，不依赖外部 8101。"""
    cfg = load_orbit_config()
    now = ctx.now_utc
    cache_dir = _result_dir(ctx) / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    primaries: list[dict[str, Any]] = []
    for p in (cfg.get("satellites", {}) or {}).get("primaries", []) or []:
        tle_file = p.get("tle_file")
        o = None
        if tle_file:
            tle_path = MODULE_DIR / tle_file
            if tle_path.is_file():
                o = cw_ephemeris.load_tle_file(tle_path)
        if o is None:
            o = cw_ephemeris.fetch_omm_catnr(int(p["norad_id"]), cache_dir,
                                             float(cfg.get("catalog", {}).get("cache_hours", 2)))
        o = dict(o)
        o["_label"] = p.get("label", "")
        primaries.append(o)
    if not primaries:
        raise UpstreamError("未配置主星")

    sw_cfg = dict(cfg.get("space_weather", {}) or {})
    sw_cfg["donki_api_key"] = ctx.config.donki_api_key
    space = env_data.get_env_service(ctx.config).space_current_and_events(limit=20)
    space_override = {
        "source_name": "进程内空间天气适配器（SWPC/DONKI）",
        "current": {"data": space.get("current"), "meta": space.get("meta") or {}},
        "events": space.get("events") or [],
        "history": [],
    }
    sw_bundle = cw_sw.run(sw_cfg, cache_dir, "", now, gateway_override=space_override)

    catalog_cfg = dict(cfg.get("catalog", {}) or {})
    catalog, statuses = cw_ephemeris.load_catalog(catalog_cfg, cache_dir)
    if not catalog:
        raise UpstreamError("轨道编目为空")

    screen_cfg = {
        "screening": cfg.get("screening", {}),
        "catalog": catalog_cfg,
        "pc_demo": cfg.get("pc_demo", {}),
    }
    conj = cw_screening.run(screen_cfg, primaries, catalog, statuses, now=now)

    decay_res = cw_decay.run(cfg.get("decay", {}), sw_bundle.get("daily_all", []), cache_dir, now)

    snapshot = {
        "generated_at_utc": to_utc_z(now),
        "as_of_utc": to_utc_z(now),
        "demo_mode": False,
        "space_weather": {k: v for k, v in sw_bundle.items() if k != "daily_all"},
        "decay": decay_res,
        "screening": conj,
    }
    return snapshot


def _persist_snapshot(ctx: PlatformContext, snapshot: dict[str, Any]) -> None:
    path = _result_path(ctx)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        tmp.replace(path)
    except Exception as exc:  # noqa: BLE001 - 落盘失败不影响响应
        logger.warning("持久化 orbit 最近结果失败：%s", type(exc).__name__)


def _load_persisted_snapshot(ctx: PlatformContext) -> dict[str, Any] | None:
    path = _result_path(ctx)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _snapshot_age_seconds(snapshot: dict[str, Any], now: datetime) -> float | None:
    raw = snapshot.get("generated_at_utc") or snapshot.get("as_of_utc")
    if not raw:
        return None
    dt = _as_utc(raw, now)
    return abs((now - dt).total_seconds())


def _store_snapshot(ctx: PlatformContext, snap: dict[str, Any]) -> None:
    global _mem_snapshot
    with _MEM_LOCK:
        _mem_snapshot = snap
    _persist_snapshot(ctx, snap)
    _write_artifact(ctx, snap)


def _refresh_async(ctx: PlatformContext) -> None:
    """后台单飞刷新（stale-while-revalidate）：请求先拿到旧结果，计算完再替换缓存。"""
    with _REFRESH_LOCK:
        if "orbit" in _recomputing:
            return
        _recomputing.add("orbit")

    def _job() -> None:
        try:
            snap = compute_real_snapshot(ctx)
            _store_snapshot(ctx, snap)
        except Exception as exc:  # noqa: BLE001 - 后台刷新失败保留旧结果
            logger.warning("orbit 后台刷新失败：%s", type(exc).__name__)
        finally:
            with _REFRESH_LOCK:
                _recomputing.discard("orbit")

    Thread(target=_job, daemon=True, name="soads-orbit-refresh").start()


def get_snapshot(ctx: PlatformContext) -> tuple[dict[str, Any], bool]:
    """返回 (snapshot, stale)。演示模式走 fixture；真实模式：有缓存先返回并后台刷新，无缓存才同步计算。"""
    global _mem_snapshot
    cfg = load_orbit_config()
    if ctx.demo_mode:
        return build_demo_snapshot(ctx), False

    cache_cfg = cfg.get("cache", {}) or {}
    ttl = float(cache_cfg.get("result_ttl_s", 1800))
    stale_after = float(cache_cfg.get("stale_after_seconds", 7200))
    with _MEM_LOCK:
        cached = _mem_snapshot
        if cached is None:
            cached = _load_persisted_snapshot(ctx)
            if cached is not None:
                _mem_snapshot = cached
    if cached is not None:
        age = _snapshot_age_seconds(cached, ctx.now_utc)
        stale = age is not None and age > stale_after
        if age is None or age <= ttl:
            return cached, stale
        # 结果过期：立即返回上次结果，后台刷新（避免页面等待完整计算）
        _refresh_async(ctx)
        return cached, stale

    with _COMPUTE_LOCK:
        # 等锁期间其他请求可能已完成计算/刷新
        with _MEM_LOCK:
            cached = _mem_snapshot or _load_persisted_snapshot(ctx)
        if cached is not None:
            age = _snapshot_age_seconds(cached, ctx.now_utc)
            if age is None or age <= ttl:
                return cached, age is not None and age > stale_after
        try:
            snap = compute_real_snapshot(ctx)
        except AppError:
            raise
        except UpstreamTimeout as exc:
            if cached is not None:
                return cached, True
            raise AppError("UPSTREAM_TIMEOUT", 504, "上游数据源超时", "轨道预警上游请求超时，请稍后重试", retryable=True) from exc
        except UpstreamError as exc:
            if cached is not None:
                return cached, True
            raise AppError("UPSTREAM_ERROR", 502, "上游数据源不可用", "轨道预警上游数据获取失败", retryable=True) from exc
        except Exception as exc:  # noqa: BLE001 - 不泄露上游细节/URL
            logger.warning("orbit 真实计算失败：%s", type(exc).__name__)
            if cached is not None:
                return cached, True
            raise AppError("UPSTREAM_ERROR", 502, "上游数据源不可用", "轨道预警计算失败，请稍后重试", retryable=True) from exc
        with _MEM_LOCK:
            _mem_snapshot = snap
        _persist_snapshot(ctx, snap)
        _write_artifact(ctx, snap)
        return snap, False


def get_cached_snapshot(ctx: PlatformContext) -> tuple[dict[str, Any], bool] | None:
    """summary/alerts 专用：只读最近结果/fixture；过期时触发后台刷新，但绝不阻塞等待。"""
    global _mem_snapshot
    if ctx.demo_mode:
        return build_demo_snapshot(ctx), False
    cfg = load_orbit_config()
    cache_cfg = cfg.get("cache", {}) or {}
    ttl = float(cache_cfg.get("result_ttl_s", 1800))
    with _MEM_LOCK:
        cached = _mem_snapshot or _load_persisted_snapshot(ctx)
        if cached is not None:
            _mem_snapshot = cached
    if cached is None:
        return None
    age = _snapshot_age_seconds(cached, ctx.now_utc)
    stale = age is not None and age > float(cache_cfg.get("stale_after_seconds", 7200))
    if age is None or age > ttl:
        _refresh_async(ctx)
    return cached, stale


def _write_artifact(ctx: PlatformContext, snapshot: dict[str, Any]) -> None:
    """写一份代表产物（最近一次轨道预警结果摘要；随快照刷新覆盖）。"""
    cfg = load_orbit_config()
    events = snapshot.get("screening", {}).get("events", []) or []
    alert_n = sum(1 for e in events if e.get("level") != "blue")
    min_miss = min((float(e["miss_distance_km"]) for e in events), default=None)
    as_of = _as_utc(snapshot.get("as_of_utc"), ctx.now_utc)
    try:
        artifact_store.write(MODULE_ID, "orbit_snapshot", {
            "title": "轨道预警最近一次接近事件筛查结果" + ("（示例）" if ctx.demo_mode else ""),
            "as_of_utc": as_of,
            "summary": f"7 天窗口告警 {alert_n} 起，监测 {len(events) - alert_n} 起，最小距离 "
                       + (f"{min_miss:.3f} km" if min_miss is not None else "—"),
            "data": {"events_total": len(events), "alert_events": alert_n,
                     "min_miss_distance_km": min_miss, "demo_mode": bool(snapshot.get("demo_mode"))},
            "sources": _source_refs(ctx, cfg, snapshot),
        })
    except Exception as exc:  # noqa: BLE001 - 写产物失败不影响响应
        logger.warning("写入 orbit 产物失败：%s", type(exc).__name__)


# --------------------------------------------------------------------------
# 视图映射
# --------------------------------------------------------------------------

def _source_refs(ctx: PlatformContext, cfg: dict[str, Any], snapshot: dict[str, Any]) -> list[SourceRef]:
    as_of = _as_utc(snapshot.get("as_of_utc"), ctx.now_utc)
    if snapshot.get("demo_mode"):
        return [SourceRef(name="示例数据", updated_at_utc=as_of, stale=False)]
    cur = snapshot.get("space_weather", {}).get("current", {}) or {}
    obs = _as_utc(cur.get("observed_at"), as_of)
    return [
        SourceRef(name="空间天气实况（SWPC/DONKI）", updated_at_utc=obs, stale=bool(cur.get("gateway_stale"))),
        SourceRef(name="GFZ Kp/ap/F10.7 日值", updated_at_utc=as_of, stale=False),
        SourceRef(name="CelesTrak GP/SGP4", updated_at_utc=as_of, stale=False),
    ]


def _satellite_options(cfg: dict[str, Any], snapshot: dict[str, Any]) -> list[schemas.SatelliteOption]:
    pred = (snapshot.get("screening", {}) or {}).get("primary_prediction", {}) or {}
    meta = {int(s["norad"]): s for s in pred.get("satellites", []) or []}
    out: list[schemas.SatelliteOption] = []
    for s in _satellites(cfg):
        m = meta.get(int(s["norad_id"]))
        out.append(schemas.SatelliteOption(
            satellite_id=s["satellite_id"], name=s["name"], label=s["label"],
            norad_id=int(s["norad_id"]), regime=s["regime"], role=s["role"],
            epoch_utc=_as_utc(m.get("epoch_utc"), datetime(2000, 1, 1, tzinfo=timezone.utc)) if m and m.get("epoch_utc") else None,
            period_minutes=float(m["period_min"]) if m and m.get("period_min") is not None else None,
        ))
    return out


def _space_weather_panel(cfg: dict[str, Any], snapshot: dict[str, Any], ctx: PlatformContext) -> schemas.SpaceWeatherPanel:
    demo = bool(snapshot.get("demo_mode"))
    sw = snapshot.get("space_weather", {}) or {}
    cur = sw.get("current", {}) or {}
    as_of = _as_utc(snapshot.get("as_of_utc"), ctx.now_utc)
    observed = _as_utc(cur.get("observed_at"), as_of)
    th = (cfg.get("space_weather", {}) or {}).get("thresholds", {}) or {}
    kp = cur.get("kp")
    dst = cur.get("dst_nt")
    proton = cur.get("proton_flux_gt10mev_pfu")
    flux = cur.get("xray_flux_wm2")
    xcls = cur.get("xray_class") or (cw_sw.xray_class(float(flux)) if flux else None)

    def kp_sev(v):
        if v is None:
            return "info"
        if v >= float(th.get("kp_critical", 7.0)):
            return "critical"
        if v >= float(th.get("kp_warning", 6.0)):
            return "warning"
        if v >= float(th.get("kp_watch", 5.0)):
            return "watch"
        return "info"

    def dst_sev(v):
        if v is None:
            return "info"
        if v <= float(th.get("dst_critical_nt", -100.0)):
            return "critical"
        if v <= float(th.get("dst_warning_nt", -50.0)):
            return "warning"
        if v <= float(th.get("dst_watch_nt", -30.0)):
            return "watch"
        return "info"

    def proton_sev(v):
        if v is None:
            return "info"
        if v >= float(th.get("proton_warning_pfu", 10.0)):
            return "warning"
        if v >= float(th.get("proton_watch_pfu", 1.0)):
            return "watch"
        return "info"

    xcls_s = str(xcls) if xcls else None
    xsev = "critical" if xcls_s and xcls_s.startswith("X") else "warning" if xcls_s and xcls_s.startswith("M") else "info"
    kp_obs = _as_utc(cur.get("kp_observed_at"), observed)
    indices = [
        schemas.SpaceWeatherIndex(key="kp", label="Kp 指数", value=_round_num(kp, 2), unit=None,
                                  severity=kp_sev(kp), observed_at_utc=kp_obs,
                                  hint=f"关注≥{th.get('kp_watch', 5)} / 警告≥{th.get('kp_warning', 6)} / 严重≥{th.get('kp_critical', 7)}"),
        schemas.SpaceWeatherIndex(key="dst", label="Dst", value=_round_num(dst, 1), unit="nT",
                                  severity=dst_sev(dst), observed_at_utc=_as_utc(cur.get("dst_observed_at"), observed),
                                  hint=f"扰动≤{th.get('dst_watch_nt', -30)} nT"),
        schemas.SpaceWeatherIndex(key="f107", label="F10.7 射电通量", value=_round_num(cur.get("f107_sfu"), 1), unit="sfu",
                                  severity="info", observed_at_utc=_as_utc(cur.get("f107_observed_at"), observed),
                                  hint=f"81 天均值 {cur.get('f107_81d_mean') if cur.get('f107_81d_mean') is not None else '—'} sfu"),
        schemas.SpaceWeatherIndex(key="xray", label="GOES X 射线", value=xcls_s, unit=None,
                                  severity=xsev, observed_at_utc=observed,
                                  hint=f"{flux:.2e} W/m²" if isinstance(flux, (int, float)) else None),
        schemas.SpaceWeatherIndex(key="proton", label="≥10 MeV 质子通量", value=_round_num(proton, 3), unit="pfu",
                                  severity=proton_sev(proton), observed_at_utc=observed,
                                  hint=f"警告≥{th.get('proton_warning_pfu', 10)} pfu"),
        schemas.SpaceWeatherIndex(key="solar_wind", label="太阳风速度", value=_round_num(cur.get("solar_wind_speed_kms"), 1),
                                  unit="km/s", severity="info", observed_at_utc=observed,
                                  hint=f"Bz {cur.get('bz_nt') if cur.get('bz_nt') is not None else '—'} nT"),
    ]

    events: list[schemas.SpaceWeatherEvent] = []
    src_prefix = "示例数据（原：" if demo else ""
    ev = sw.get("events", {}) or {}
    sev_map = {"critical": "critical", "warning": "warning", "watch": "watch", "summary": "info",
               "info": "info", "alert": "warning"}
    for i, a in enumerate((ev.get("alerts") or [])[:4]):
        title = str(a.get("summary") or "空间天气预警").replace("\n", " ").strip()[:80]
        events.append(schemas.SpaceWeatherEvent(
            event_id=f"alert-{i}-{a.get('product_id', 'SW')}", kind="alert", title=title,
            severity=sev_map.get(str(a.get("severity", "info")).lower(), "info"),
            start_utc=_as_utc(a.get("issued_at"), as_of),
            detail=str(a.get("message") or "")[:200] or None,
            source_name="示例数据" if demo else "SWPC 预警",
        ))
    for i, st in enumerate((ev.get("geomagnetic_storms_gfz_1y") or [])[:3]):
        scale = str(st.get("scale", "G0"))
        sev = "critical" if scale >= "G4" else "warning" if scale == "G3" else "watch"
        events.append(schemas.SpaceWeatherEvent(
            event_id=f"storm-{st.get('id', i)}", kind="storm",
            title=f"{scale} 地磁暴（峰值 Kp {st.get('peak_kp')}）", severity=sev,
            start_utc=_as_utc(st.get("start_date"), as_of),
            end_utc=_as_utc(st.get("end_date"), as_of) + timedelta(days=1) if st.get("end_date") else None,
            detail="GFZ Kp 派生", source_name="示例数据" if demo else "GFZ Kp",
        ))
    for i, fl in enumerate((ev.get("flares_goes_7d") or [])[:3]):
        cls = str(fl.get("max_class") or "")
        sev = "critical" if cls.startswith("X") else "warning" if cls.startswith("M") else "info"
        events.append(schemas.SpaceWeatherEvent(
            event_id=f"flare-{i}", kind="flare", title=f"{cls or '耀斑'} 耀斑", severity=sev,
            start_utc=_as_utc(fl.get("max_time"), as_of),
            detail="NOAA SWPC GOES", source_name="示例数据" if demo else "NOAA SWPC",
        ))
    for i, cme in enumerate((ev.get("cmes_donki_30d") or [])[:2]):
        speed = cme.get("speed_km_s")
        events.append(schemas.SpaceWeatherEvent(
            event_id=f"cme-{i}", kind="cme",
            title=f"CME" + (f"（{round(float(speed))} km/s）" if isinstance(speed, (int, float)) else ""),
            severity="info", start_utc=_as_utc(cme.get("start_time"), as_of),
            detail=(cme.get("source_location") or None), source_name="示例数据" if demo else "NASA DONKI",
        ))
    events.sort(key=lambda e: e.start_utc, reverse=True)
    return schemas.SpaceWeatherPanel(
        indices=indices, events=events[:30],
        sources=_source_refs(ctx, cfg, snapshot),
        stale=False, degraded=bool(cur.get("degraded")),
        demo_mode=demo,
    )


def _satellite_omm(cfg: dict[str, Any], sat: dict[str, Any], ctx: PlatformContext) -> dict[str, Any] | None:
    """读取卫星 OMM/TLE：主星用模块内 TLE 文件；其余优先本地缓存，仅在真实模式尝试 CelesTrak。"""
    tle_file = sat.get("tle_file")
    if tle_file:
        path = MODULE_DIR / str(tle_file)
        if path.is_file():
            try:
                return cw_ephemeris.load_tle_file(path)
            except Exception as exc:  # noqa: BLE001
                logger.warning("读取 %s 的 TLE 失败：%s", sat["satellite_id"], type(exc).__name__)
    if ctx.demo_mode:
        return None
    try:
        cache_dir = _result_dir(ctx) / "cache"
        return cw_ephemeris.fetch_omm_catnr(int(sat["norad_id"]), cache_dir, 24.0, timeout=15)
    except Exception as exc:  # noqa: BLE001
        logger.warning("获取 %s 的 TLE/OMM 失败：%s", sat["satellite_id"], type(exc).__name__)
        return None


def _prediction_points(cfg: dict[str, Any], sat: dict[str, Any], ctx: PlatformContext,
                       horizon_days: int) -> list[ChartPoint]:
    """用 SGP4 对选中卫星做未来 N 天轨道高度外推（每 6 小时一点）。"""
    omm = _satellite_omm(cfg, sat, ctx)
    if omm is None:
        return []
    try:
        satrec, _epoch_jd = cw_propagate.omm_to_satrec(omm)
    except Exception as exc:  # noqa: BLE001
        logger.warning("构造 %s 的 SGP4 失败：%s", sat["satellite_id"], type(exc).__name__)
        return []
    start = ctx.now_utc
    step_s = 6 * 3600
    jd, fr = cw_propagate.make_grid(start, float(horizon_days * 24), float(step_s))
    points: list[ChartPoint] = []
    for i in range(len(jd)):
        value: float | None = None
        try:
            err, r, _v = cw_propagate.propagate_one(satrec, float(jd[i]), float(fr[i]))
            if err == 0:
                value = round(cw_propagate.geocentric_alt_km(r), 2)
        except Exception:  # noqa: BLE001 - 单点失败按缺测断线
            value = None
        points.append(ChartPoint(time_utc=start + timedelta(seconds=step_s * i), value=value))
    return points


def _decay_chart(cfg: dict[str, Any], snapshot: dict[str, Any], sat: dict[str, Any],
                 ctx: PlatformContext, days: int | None = None) -> ChartSpec:
    demo = bool(snapshot.get("demo_mode"))
    decay = snapshot.get("decay", {}) or {}
    series_list = decay.get("series", []) or []
    target = None
    for ser in series_list:
        if int(ser.get("norad", -1)) == int(sat["norad_id"]):
            target = ser
            break
    points: list[ChartPoint] = []
    if target:
        for s in target.get("snapshots", []) or []:
            val = s.get("altitude_km")
            if val is None and s.get("a_km") is not None:
                val = round(float(s["a_km"]) - 6378.137, 2)
            t = _as_utc(s.get("epoch_utc"), ctx.now_utc)
            points.append(ChartPoint(time_utc=t, value=round(float(val), 2) if val is not None else None))
        points.sort(key=lambda p: p.time_utc)
    # 去重同一时间点（严格升序契约）
    clean: list[ChartPoint] = []
    for p in points:
        if clean and p.time_utc <= clean[-1].time_utc:
            continue
        clean.append(p)

    annotations: list[ChartAnnotation] = []
    for st in (decay.get("storm_cases", []) or [])[:3]:
        scale = str(st.get("scale", ""))
        annotations.append(ChartAnnotation(
            time_utc=_as_utc(st.get("start_date"), ctx.now_utc),
            label=f"{scale} 地磁暴", severity="critical" if scale >= "G4" else "warning",
        ))
    flares = (snapshot.get("space_weather", {}).get("events", {}) or {}).get("flares_goes_7d", []) or []
    if flares:
        cls = str(flares[0].get("max_class") or "耀斑")
        annotations.append(ChartAnnotation(
            time_utc=_as_utc(flares[0].get("max_time"), ctx.now_utc),
            label=f"{cls} 耀斑", severity="warning" if cls.startswith(("M", "X")) else "watch",
        ))

    chart_id = f"orbit.decay.{sat['satellite_id']}"
    if clean:
        if points:
            t_min, t_max = clean[0].time_utc, clean[-1].time_utc
            annotations = [a for a in annotations if t_min <= a.time_utc <= t_max]
        title = f"{sat['name']} 半长轴高度演化"
        subtitle = "历史 TLE 快照 · 高度=a−6378.137 km" + (" · 示例数据" if demo else "")
        y_label = "半长轴高度"
        series_label = "半长轴高度"
        return ChartSpec(
            chart_id=chart_id, title=title, subtitle=subtitle,
            y_axis=YAxis(label=y_label, unit="km"),
            series=[ChartSeries(id="altitude_km", label=series_label, type="line", points=clean)],
            thresholds=[], annotations=annotations,
        )

    # 无历史衰减序列（如 MEO 主星 01A/01B）：用 SGP4 做未来 N 天高度外推
    horizon = int(days if days is not None else (cfg.get("screening", {}) or {}).get("horizon_days", 7))
    pred = _prediction_points(cfg, sat, ctx, horizon)
    subtitle = (
        f"外推窗口 {horizon} 天 · 高度=地心距−6378.137 km · SGP4(WGS-72 TEME)"
        + (" · 示例数据" if demo else "")
    )
    values = [p.value for p in pred if p.value is not None]
    if values:
        subtitle += f" · 高度范围 {min(values):.0f}–{max(values):.0f} km"
    return ChartSpec(
        chart_id=chart_id,
        title=f"{sat['name']} 未来{horizon}天轨道高度外推（SGP4）",
        subtitle=subtitle,
        y_axis=YAxis(label="轨道高度", unit="km"),
        series=[ChartSeries(id="altitude_km", label="轨道高度", type="line", points=pred)],
        thresholds=[], annotations=[],
    )


def _filter_events(cfg: dict[str, Any], snapshot: dict[str, Any], ctx: PlatformContext,
                   window_days: int, satellite_id: str | None = None) -> list[dict[str, Any]]:
    events = (snapshot.get("screening", {}) or {}).get("events", []) or []
    start = ctx.now_utc
    end = start + timedelta(days=window_days)
    out = []
    for e in events:
        tca = _as_utc(e.get("tca_utc"), start)
        if not (start <= tca <= end):
            continue
        if satellite_id is not None and str(e.get("primary", {}).get("norad")) != str(satellite_id):
            continue
        out.append(e)
    rank = {"red": 0, "orange": 1, "yellow": 2, "blue": 3}
    out.sort(key=lambda e: (rank.get(e.get("level", "blue"), 9), _as_utc(e.get("tca_utc"), start)))
    return out


def _event_to_schema(cfg: dict[str, Any], snapshot: dict[str, Any], ev: dict[str, Any]) -> schemas.ConjunctionEvent:
    demo = bool(snapshot.get("demo_mode"))
    as_of = _as_utc(snapshot.get("as_of_utc"), datetime(2000, 1, 1, tzinfo=timezone.utc))
    p, s = ev["primary"], ev["secondary"]
    sat_id = str(p["norad"])
    primary_cfg = next((x for x in _satellites(cfg) if x["satellite_id"] == sat_id), None)
    pc = ev.get("pc_demo_foster_2d")
    pc_val = float(pc) if isinstance(pc, (int, float)) and math.isfinite(float(pc)) else None
    return schemas.ConjunctionEvent(
        event_id=str(ev["event_id"]), satellite_id=sat_id,
        primary=schemas.TargetRef(
            name=str(p.get("name") or sat_id), norad_id=int(p["norad"]),
            cospar_id=primary_cfg.get("cospar_id") if primary_cfg else None,
            role="primary", satellite_id=sat_id),
        secondary=schemas.TargetRef(
            name=" ".join(str(s.get("name") or s["norad"]).split()), norad_id=int(s["norad"]),
            cospar_id=s.get("object_id"), object_group=s.get("group"), role="secondary"),
        tca_utc=_as_utc(ev.get("tca_utc"), as_of),
        miss_distance_km=round(float(ev["miss_distance_km"]), 4),
        relative_speed_km_s=round(float(ev.get("relative_speed_kms", 0.0)), 4),
        level=ev.get("level", "blue"), severity=_severity_for_level(cfg, ev.get("level", "blue")),
        filter_stage="高度壳层过滤(±壳层余量)+60s网格粗筛+精确下界剪枝+TCA bounded精筛",
        data_source="示例数据" if demo else "CelesTrak GP/OMM + SGP4(WGS-72 TEME)",
        data_as_of_utc=as_of, pc_demo=pc_val, pc_basis=ev.get("pc_basis"),
        threshold_km=float(ev.get("threshold_km", 5.0)),
    )


def _event_detail(cfg: dict[str, Any], snapshot: dict[str, Any], ev: dict[str, Any]) -> schemas.ConjunctionDetail:
    base = _event_to_schema(cfg, snapshot, ev)
    demo = bool(snapshot.get("demo_mode"))
    levels = cfg.get("screening", {}).get("levels_km", {})
    window = {
        "start_utc": snapshot.get("as_of_utc"), "end_utc": snapshot.get("as_of_utc"),
        "step_seconds": cfg.get("screening", {}).get("step_seconds", 60),
        "levels_km": levels,
        "watch_radius_km": cfg.get("screening", {}).get("watch_radius_km", 25.0),
    }
    disclaimer = str((snapshot.get("screening", {}) or {}).get(
        "disclaimer", "基于公开 TLE/SGP4 的接近事件初筛，非碰撞概率预警。"))
    md = cw_briefing.build_event_briefing_md(ev, window, disclaimer + " " + _pc_disclaimer(cfg))
    if demo:
        md = md.replace("# 接近事件简报", "# 接近事件简报（示例数据）", 1)
    rp = ev.get("relative_position_teme_km") or []
    return schemas.ConjunctionDetail(
        **base.model_dump(),
        primary_altitude_km=ev.get("primary_altitude_km"),
        secondary_altitude_km=ev.get("secondary_altitude_km"),
        primary_epoch_age_days=ev.get("primary_epoch_age_days"),
        secondary_epoch_age_days=ev.get("secondary_epoch_age_days"),
        relative_position_teme_km=[float(x) for x in rp[:3]],
        pc_disclaimer=_pc_disclaimer(cfg),
        briefing_markdown=md, disclaimer=disclaimer,
    )


# --------------------------------------------------------------------------
# 对外服务函数（router 调用）
# --------------------------------------------------------------------------

def get_overview(ctx: PlatformContext, window_days: int | None = None,
                 satellite_id: str | None = None) -> schemas.OrbitOverview:
    cfg = load_orbit_config()
    days = _validate_window_days(_default_window_days(cfg) if window_days is None else int(window_days), cfg)
    sat = _resolve_satellite(cfg, satellite_id)
    snapshot, stale = get_snapshot(ctx)
    if ctx.demo_mode:
        _write_artifact(ctx, snapshot)

    demo = bool(snapshot.get("demo_mode"))
    start = ctx.now_utc
    window = TimeWindow(start_utc=start, end_utc=start + timedelta(days=days))
    panel = _space_weather_panel(cfg, snapshot, ctx)
    # 选中主星时，KPI/计数/最小距离与事件表都按该主星过滤（01A/01B 数据一致）
    sat_filter = sat["satellite_id"] if sat["role"] == "primary" else None
    events = _filter_events(cfg, snapshot, ctx, days, sat_filter)
    alert_n = sum(1 for e in events if e.get("level") != "blue")
    monitor_n = len(events) - alert_n
    min_miss = min((float(e["miss_distance_km"]) for e in events), default=None)
    counts = {lvl: sum(1 for e in events if e.get("level") == lvl) for lvl in ("red", "orange", "yellow", "blue")}
    alert_sev: Severity = ("critical" if counts["red"] else "warning" if counts["orange"]
                           else "watch" if counts["yellow"] else "info")
    cur = snapshot.get("space_weather", {}).get("current", {}) or {}
    th = cfg.get("space_weather", {}).get("thresholds", {}) or {}
    kp = cur.get("kp")
    kp_sev: Severity = ("critical" if isinstance(kp, (int, float)) and kp >= float(th.get("kp_critical", 7))
                        else "warning" if isinstance(kp, (int, float)) and kp >= float(th.get("kp_warning", 6))
                        else "watch" if isinstance(kp, (int, float)) and kp >= float(th.get("kp_watch", 5))
                        else "info")
    kpis = [
        KpiItem(key="kp", label="Kp 指数", value=_round_num(kp, 2), unit=None, severity=kp_sev,
                hint=f"关注≥{th.get('kp_watch', 5)} · 警告≥{th.get('kp_warning', 6)} · 严重≥{th.get('kp_critical', 7)}"),
        KpiItem(key="dst", label="Dst", value=_round_num(cur.get("dst_nt"), 1), unit="nT",
                severity=panel.indices[1].severity if len(panel.indices) > 1 else "info",
                hint=f"扰动≤{th.get('dst_watch_nt', -30)} nT"),
        KpiItem(key="f107", label="F10.7 射电通量", value=_round_num(cur.get("f107_sfu"), 1), unit="sfu", severity="info",
                hint="太阳活动参考量"),
        KpiItem(key="proton", label="≥10 MeV 质子通量", value=_round_num(cur.get("proton_flux_gt10mev_pfu"), 3), unit="pfu",
                severity=panel.indices[4].severity if len(panel.indices) > 4 else "info",
                hint=f"警告≥{th.get('proton_warning_pfu', 10)} pfu"),
        KpiItem(key="alert_events", label="告警事件（≤阈值）", value=alert_n, unit="起", severity=alert_sev,
                hint=f"距离阈值 {cfg.get('screening', {}).get('threshold_km', 5.0)} km；严重 {counts['red']} / 警告 {counts['orange']} / 关注 {counts['yellow']}"),
        KpiItem(key="min_miss_distance", label="最小接近距离", value=round(min_miss, 3) if min_miss is not None else None,
                unit="km", severity=alert_sev if alert_n else "info",
                hint=("示例数据" if demo else f"未来 {days} 天窗口")),
    ]
    return schemas.OrbitOverview(
        generated_at_utc=_as_utc(snapshot.get("generated_at_utc"), start),
        as_of_utc=_as_utc(snapshot.get("as_of_utc"), start),
        window=window, horizon_days=days, demo_mode=demo, stale=stale,
        kpis=kpis, space_weather=panel,
        satellites=_satellite_options(cfg, snapshot),
        selected_satellite_id=sat["satellite_id"],
        decay_chart=_decay_chart(cfg, snapshot, sat, ctx, days=days),
        alert_event_count=alert_n, monitor_event_count=monitor_n,
        min_miss_distance_km=round(min_miss, 4) if min_miss is not None else None,
        sources=_source_refs(ctx, cfg, snapshot),
        notes=("示例数据：源自 2026-12-17/18 历史运行示例并平移至演示基准时刻，非实时预报" if demo
               else ("结果已陈旧，显示上次计算" if stale else None)),
    )


def get_decay_chart(ctx: PlatformContext, satellite_id: str | None = None) -> ChartSpec:
    cfg = load_orbit_config()
    sat = _resolve_satellite(cfg, satellite_id)
    snapshot, _stale = get_snapshot(ctx)
    return _decay_chart(cfg, snapshot, sat, ctx)


def get_conjunctions(ctx: PlatformContext, window_days: int | None = None,
                     satellite_id: str | None = None) -> schemas.ConjunctionList:
    cfg = load_orbit_config()
    days = _validate_window_days(_default_window_days(cfg) if window_days is None else int(window_days), cfg)
    sat_filter: str | None = None
    if satellite_id is not None and satellite_id != "":
        sat = _resolve_satellite(cfg, satellite_id)
        sat_filter = sat["satellite_id"] if sat["role"] == "primary" else "__none__"
    snapshot, _stale = get_snapshot(ctx)
    demo = bool(snapshot.get("demo_mode"))
    start = ctx.now_utc
    events = [] if sat_filter == "__none__" else _filter_events(cfg, snapshot, ctx, days, sat_filter)
    items = [_event_to_schema(cfg, snapshot, e) for e in events]
    return schemas.ConjunctionList(
        items=items, total=len(items),
        generated_at_utc=_as_utc(snapshot.get("generated_at_utc"), start),
        as_of_utc=_as_utc(snapshot.get("as_of_utc"), start),
        window=TimeWindow(start_utc=start, end_utc=start + timedelta(days=days)),
        demo_mode=demo, threshold_km=float(cfg.get("screening", {}).get("threshold_km", 5.0)),
        notes=("示例数据，非实时预报" if demo else None),
    )


def get_conjunction_detail(ctx: PlatformContext, event_id: str) -> schemas.ConjunctionDetail:
    cfg = load_orbit_config()
    snapshot, _stale = get_snapshot(ctx)
    all_events = (snapshot.get("screening", {}) or {}).get("events", []) or []
    for ev in all_events:
        if str(ev.get("event_id")) == str(event_id):
            return _event_detail(cfg, snapshot, ev)
    raise AppError("NOT_FOUND", 404, "事件不存在", f"未找到接近事件 {event_id}")


# --------------------------------------------------------------------------
# 摘要 / 告警（只读缓存/fixture）
# --------------------------------------------------------------------------

def _summary_kpis(cfg: dict[str, Any], snapshot: dict[str, Any], ctx: PlatformContext,
                  days: int) -> tuple[list[KpiItem], int, int, float | None, dict[str, int]]:
    cur = snapshot.get("space_weather", {}).get("current", {}) or {}
    th = cfg.get("space_weather", {}).get("thresholds", {}) or {}
    events = _filter_events(cfg, snapshot, ctx, days)
    counts = {lvl: sum(1 for e in events if e.get("level") == lvl) for lvl in ("red", "orange", "yellow", "blue")}
    alert_n = sum(1 for e in events if e.get("level") != "blue")
    monitor_n = len(events) - alert_n
    min_miss = min((float(e["miss_distance_km"]) for e in events), default=None)
    kp = cur.get("kp")
    alert_sev: Severity = ("critical" if counts["red"] else "warning" if counts["orange"]
                           else "watch" if counts["yellow"] else "info")
    kpis = [
        KpiItem(key="kp", label="Kp 指数", value=_round_num(kp, 2), unit=None,
                severity=("critical" if isinstance(kp, (int, float)) and kp >= float(th.get("kp_critical", 7))
                          else "warning" if isinstance(kp, (int, float)) and kp >= float(th.get("kp_warning", 6))
                          else "watch" if isinstance(kp, (int, float)) and kp >= float(th.get("kp_watch", 5))
                          else "info"),
                hint="太阳/地磁活动指数"),
        KpiItem(key="f107", label="F10.7", value=_round_num(cur.get("f107_sfu"), 1), unit="sfu", severity="info"),
        KpiItem(key="alert_events", label="交会告警事件", value=alert_n, unit="起", severity=alert_sev,
                hint=f"距离阈值 {cfg.get('screening', {}).get('threshold_km', 5.0)} km"),
        KpiItem(key="monitor_events", label="监测事件", value=monitor_n, unit="起", severity="info",
                hint="5–25 km 监测级"),
        KpiItem(key="min_miss_distance", label="最小接近距离",
                value=round(min_miss, 3) if min_miss is not None else None, unit="km", severity="info"),
    ]
    return kpis, alert_n, monitor_n, min_miss, counts


def build_summary_for_ctx(ctx: PlatformContext) -> SituationSummary:
    cfg = load_orbit_config()
    cached = get_cached_snapshot(ctx)
    if cached is None:
        return SituationSummary.unavailable(
            module_id=MODULE_ID, module_title=MODULE_TITLE, as_of_utc=ctx.now_utc,
            reason="尚无轨道预警计算结果",
        )
    snapshot, stale = cached
    _write_artifact(ctx, snapshot)
    demo = bool(snapshot.get("demo_mode"))
    days = _default_window_days(cfg)
    start = ctx.now_utc
    window = TimeWindow(start_utc=start, end_utc=start + timedelta(days=days))
    kpis, alert_n, monitor_n, min_miss, counts = _summary_kpis(cfg, snapshot, ctx, days)
    prefix = "示例数据：" if demo else ""
    has_alerts = alert_n > 0
    if has_alerts:
        headline = f"{prefix}未来{days}天接近告警{alert_n}起，最小距离{min_miss:.2f}km"
    else:
        headline = (f"{prefix}未来{days}天无≤{cfg.get('screening', {}).get('threshold_km', 5.0):g}km交会告警，"
                    f"监测{monitor_n}起")
        if min_miss is not None:
            headline += f"，最小{min_miss:.2f}km"
    if len(headline) > 80:
        headline = headline[:79] + "…"
    events = _filter_events(cfg, snapshot, ctx, days)
    max_sev = "info"
    for e in events:
        sev = _severity_for_level(cfg, e.get("level", "blue"))
        if _SEVERITY_ORDER.get(sev, 0) > _SEVERITY_ORDER.get(max_sev, 0):
            max_sev = sev
    panel = _space_weather_panel(cfg, snapshot, ctx)
    for idx in panel.indices:
        if _SEVERITY_ORDER.get(idx.severity, 0) > _SEVERITY_ORDER.get(max_sev, 0):
            max_sev = idx.severity
    findings: list[Finding] = []
    if events:
        # 最小距离事件 + 计数
        nearest = min(events, key=lambda e: float(e["miss_distance_km"]))
        findings.append(Finding(
            text=(f"{prefix}最小接近：{nearest['primary'].get('name')} 与 {nearest['secondary'].get('name')} "
                  f"相距 {float(nearest['miss_distance_km']):.3f} km（TCA {nearest['tca_utc']}）"),
            severity=_severity_for_level(cfg, nearest.get("level", "blue")),
            refs=[EntityRef(type="satellite", id=str(nearest["primary"]["norad"]))],
        ))
    if panel.indices:
        kp_i = panel.indices[0]
        findings.append(Finding(
            text=f"{prefix}空间天气：Kp={kp_i.value if kp_i.value is not None else '—'}，"
                 f"F10.7={next((i.value for i in panel.indices if i.key == 'f107'), '—')} sfu",
            severity=kp_i.severity, refs=[],
        ))
    if len(findings) < 5:
        findings.append(Finding(
            text=f"{prefix}7 天内共 {alert_n + monitor_n} 起接近事件（告警 {alert_n} / 监测 {monitor_n}）",
            severity="info", refs=[],
        ))
    recs = [
        Recommendation(text="告警事件请以业务定轨/精密星历与 CDM 协方差复核；TLE 初筛结果不可直接用于避碰决策。",
                       priority="high" if has_alerts else "low",
                       refs=[EntityRef(type="satellite", id="59705")]),
        Recommendation(text="主星为 MEO 轨道，大气阻力衰减可忽略；低轨衰减曲线为 LEO 参考样本。",
                       priority="low", refs=[]),
    ]
    status = "degraded" if (stale or panel.degraded) else "ok"
    return SituationSummary(
        module_id=MODULE_ID, module_title=MODULE_TITLE, status=status,
        generated_at_utc=_as_utc(snapshot.get("generated_at_utc"), ctx.now_utc),
        as_of_utc=_as_utc(snapshot.get("as_of_utc"), ctx.now_utc),
        window=window, headline=headline, headline_severity=max_sev,  # type: ignore[arg-type]
        kpis=kpis, findings=findings, recommendations=recs,
        sources=_source_refs(ctx, cfg, snapshot),
        notes=(_demo_note(cfg) if demo else ("结果已陈旧" if stale else None)),
    )


def build_alerts_for_ctx(ctx: PlatformContext) -> list[Alert]:
    cfg = load_orbit_config()
    cached = get_cached_snapshot(ctx)
    if cached is None:
        return []
    snapshot, _stale = cached
    demo = bool(snapshot.get("demo_mode"))
    days = _default_window_days(cfg)
    start = ctx.now_utc
    end = start + timedelta(days=days)
    as_of = _as_utc(snapshot.get("as_of_utc"), start)
    sources = _source_refs(ctx, cfg, snapshot)
    alerts: list[Alert] = []
    for e in _filter_events(cfg, snapshot, ctx, days):
        sev = _severity_for_level(cfg, e.get("level", "blue"))
        p, s = e["primary"], e["secondary"]
        sat_id = str(p["norad"])
        tca = _as_utc(e.get("tca_utc"), start)
        valid_from = start
        valid_to = max(tca + timedelta(hours=1), start + timedelta(hours=1))
        brief_txt = ("（示例数据）" if demo else "")
        metrics = {
            "miss_distance_km": float(e["miss_distance_km"]),
            "relative_speed_km_s": float(e.get("relative_speed_kms", 0.0)),
            "threshold_km": float(e.get("threshold_km", 5.0)),
        }
        pc = e.get("pc_demo_foster_2d")
        if isinstance(pc, (int, float)) and math.isfinite(float(pc)):
            metrics["pc_demo"] = float(pc)
        alerts.append(Alert(
            id=f"orbit:conjunction:{e['event_id']}", module_id=MODULE_ID, severity=sev,
            title=f"{e.get('level_label', e.get('level'))}：{p.get('name')} 接近 {s.get('name')}{brief_txt}"[:120],
            description=(f"预计最小距离 {float(e['miss_distance_km']):.3f} km（阈值 {float(e.get('threshold_km', 5.0)):g} km），"
                         f"相对速度 {float(e.get('relative_speed_kms', 0.0)):.3f} km/s，TCA {e.get('tca_utc')}。"
                         "基于公开 TLE/SGP4 距离初筛，非碰撞概率预警。"),
            raised_at_utc=as_of, valid_from_utc=valid_from, valid_to_utc=valid_to,
            entities=[EntityRef(type="satellite", id=sat_id),
                      EntityRef(type="other", id=str(s["norad"]))],
            metrics=metrics, sources=sources,
            deep_link=(f"/m/orbit?satellite_id={sat_id}&start_utc={to_utc_z(start)}"
                       f"&end_utc={to_utc_z(end)}&event_id={e['event_id']}"),
        ))
    # 空间天气 Kp 告警（达到关注阈值时）
    cur = snapshot.get("space_weather", {}).get("current", {}) or {}
    kp = cur.get("kp")
    th = cfg.get("space_weather", {}).get("thresholds", {}) or {}
    if isinstance(kp, (int, float)):
        if kp >= float(th.get("kp_critical", 7.0)):
            sev = "critical"
        elif kp >= float(th.get("kp_warning", 6.0)):
            sev = "warning"
        elif kp >= float(th.get("kp_watch", 5.0)):
            sev = "watch"
        else:
            sev = None
        if sev is not None:
            alerts.append(Alert(
                id="orbit:space-weather:geomagnetic", module_id=MODULE_ID, severity=sev,
                title=f"地磁活动达到 Kp={kp}（示例数据）" if demo else f"地磁活动达到 Kp={kp}",
                description=f"当前 Kp={kp}，超过关注阈值 {th.get('kp_watch', 5)}，关注低轨衰减与高能粒子环境。",
                raised_at_utc=as_of, valid_from_utc=start, valid_to_utc=end,
                entities=[EntityRef(type="other", id="space-weather")],
                metrics={"kp": float(kp)}, sources=sources,
                deep_link=f"/m/orbit?start_utc={to_utc_z(start)}&end_utc={to_utc_z(end)}",
            ))
    return alerts
