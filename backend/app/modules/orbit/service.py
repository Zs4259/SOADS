"""orbit 模块 service：演示模式读确定性 fixture；真实模式经 httpx/curl 调上游并缓存到 data_dir/orbit。

业务时间只使用 ctx.now_utc；summary/alerts 只读最近缓存，不触发全量算法。
主星最新 GP 优先取 Space-Track（1 小时缓存）→ CelesTrak → 本地 TLE 文件（离线回退）；
编目 = CelesTrak 公开群组 + Space-Track MEO 壳层编目（含残骸/火箭体）。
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

import numpy as np

from app.contracts.alert import Alert
from app.contracts.common import EntityRef, KpiItem, Severity, SourceRef, TimeWindow
from app.contracts.summary import Finding, Recommendation, SituationSummary
from app.contracts.visual import ChartAnnotation, ChartPoint, ChartSeries, ChartSpec, ChartThreshold, YAxis
from app.core import env_data
from app.core.artifacts import artifact_store
from app.core.config import REPO_ROOT, load_yaml
from app.core.errors import AppError
from app.core.module import PlatformContext
from app.core.timeutil import parse_utc as strict_parse_utc, to_utc_z

from . import schemas
from .cw import advisories as cw_advisories
from .cw import briefing as cw_briefing
from .cw import decay as cw_decay
from .cw import ephemeris as cw_ephemeris
from .cw import propagate as cw_propagate
from .cw import screening as cw_screening
from .cw import space_weather as cw_sw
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
_RAW_DATE_KEYS = {"date", "start_date", "end_date", "peak_Ap_day", "first_day", "last_day"}
_SEVERITY_ORDER: dict[str, int] = {"info": 0, "watch": 1, "warning": 2, "critical": 3}
_OBJECT_KIND_SHORT = {"DEBRIS": "残骸", "ROCKET BODY": "火箭残骸", "UNKNOWN": "未知目标", "TBA": "待确认目标"}
_GP_SOURCE_LABELS = {"space-track": "Space-Track GP", "space-track-stale": "Space-Track GP（旧缓存）",
                     "celestrak": "CelesTrak GP", "tle_file": "本地 TLE 文件"}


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
    vals = cfg.get("window_presets_days", [1, 3, 5, 7, 14])
    return [int(x) for x in vals]


def _default_window_days(cfg: dict[str, Any]) -> int:
    return int(cfg.get("default_window_days", 7))


def _window_bounds(cfg: dict[str, Any]) -> tuple[int, int]:
    return int(cfg.get("window_min_days", 1)), int(cfg.get("window_max_days", 14))


def _validate_window_days(window_days: int, cfg: dict[str, Any]) -> int:
    lo, hi = _window_bounds(cfg)
    if window_days < lo or window_days > hi:
        raise AppError(
            "BAD_REQUEST", 400, "时间窗不合法",
            f"window_days 支持 {lo}–{hi} 天，收到 {window_days}",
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


def _spacetrack_creds(ctx: PlatformContext) -> tuple[str, str] | None:
    if ctx.config.spacetrack_user.strip() and ctx.config.spacetrack_password:
        return ctx.config.spacetrack_user.strip(), ctx.config.spacetrack_password
    return None


def _primary_omm(ctx: PlatformContext, p: dict[str, Any], cache_dir: Path, cfg: dict[str, Any],
                 creds: tuple[str, str] | None, force: bool = False) -> tuple[dict[str, Any], str]:
    """主星最新 GP：Space-Track 优先 → CelesTrak → 本地 TLE 文件（离线回退）。"""
    tle_path = (MODULE_DIR / str(p["tle_file"])) if p.get("tle_file") else None
    if ctx.demo_mode:
        if tle_path and tle_path.is_file():
            return cw_ephemeris.load_tle_file(tle_path), "tle_file"
        raise UpstreamError(f"演示模式缺少主星 TLE：{p.get('norad_id')}")
    st = cfg.get("spacetrack", {}) or {}
    gp_hours = float(st.get("gp_cache_minutes", 60.0)) / 60.0
    if force:
        gp_hours = float(st.get("manual_refresh_min_minutes", 5.0)) / 60.0
    rec, source = cw_ephemeris.fetch_latest_gp(
        int(p["norad_id"]), cache_dir,
        cache_hours=gp_hours,
        timeout=int(st.get("timeout_s", 60)),
        spacetrack_creds=creds,
        tle_file=tle_path,
    )
    return rec, source


def compute_real_snapshot(ctx: PlatformContext, force: bool = False) -> dict[str, Any]:
    """真实模式：空间天气适配器 + GFZ/NOAA + CelesTrak/Space-Track 编目并运行算法。

    force=True（手动刷新）：放宽快照/GP/壳层编目缓存至较短节流窗口，尽量拉取最新 TLE 与空间天气。
    """
    cfg = load_orbit_config()
    now = ctx.now_utc
    cache_dir = _result_dir(ctx) / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    spacetrack_creds = _spacetrack_creds(ctx)
    primaries: list[dict[str, Any]] = []
    for p in (cfg.get("satellites", {}) or {}).get("primaries", []) or []:
        o, source = _primary_omm(ctx, p, cache_dir, cfg, spacetrack_creds, force=force)
        o = dict(o)
        o["_label"] = p.get("label", "")
        o["_gp_source"] = source
        primaries.append(o)
    if not primaries:
        raise UpstreamError("未配置主星")

    sw_cfg = dict(cfg.get("space_weather", {}) or {})
    sw_cfg["donki_api_key"] = ctx.config.donki_api_key
    space = env_data.get_env_service(ctx.config).space_current_and_events(limit=20, wait_fresh=True)
    space_override = {
        "source_name": "进程内空间天气适配器（SWPC/DONKI）",
        "current": {"data": space.get("current"), "meta": space.get("meta") or {}},
        "events": space.get("events") or [],
        "history": [],
    }
    sw_bundle = cw_sw.run(sw_cfg, cache_dir, "", now, gateway_override=space_override)
    try:
        # 预热预警播报缓存（供总览告警与 /advisories 页面同步使用；失败不影响快照计算）
        cw_advisories.run(
            cfg.get("advisories", {}) or {}, cache_dir, now, donki_api_key=ctx.config.donki_api_key,
            force=force,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("预热空间天气预警播报缓存失败：%s", type(exc).__name__)

    catalog_cfg = dict(cfg.get("catalog", {}) or {})
    catalog, statuses = cw_ephemeris.load_catalog(
        catalog_cfg, cache_dir, spacetrack_creds=spacetrack_creds, force=force,
        primaries=primaries,
    )
    if not catalog:
        raise UpstreamError("轨道编目为空")

    screen_cfg = {
        "screening": cfg.get("screening", {}),
        "catalog": catalog_cfg,
        "pc_demo": cfg.get("pc_demo", {}),
    }
    conj = cw_screening.run(screen_cfg, primaries, catalog, statuses, now=now)

    decay_res = cw_decay.run(
        cfg.get("decay", {}), sw_bundle.get("daily_all", []), cache_dir, now,
        spacetrack_creds=spacetrack_creds,
        primaries=[{"norad": int(o["NORAD_CAT_ID"]), "name": o.get("OBJECT_NAME"), "omm": dict(o)} for o in primaries],
    )

    snapshot = {
        "generated_at_utc": to_utc_z(now),
        "as_of_utc": to_utc_z(now),
        "demo_mode": False,
        "space_weather": {k: v for k, v in sw_bundle.items() if k != "daily_all"},
        "decay": decay_res,
        "screening": conj,
    }
    return snapshot


def _write_json_file(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def _event_for_briefing(cfg: dict[str, Any], snapshot: dict[str, Any], ev: dict[str, Any]) -> dict[str, Any]:
    """补齐简报需要的等级阈值与双方历元时间（不修改原事件）。"""
    out = dict(ev)
    sc = cfg.get("screening", {}) or {}
    out["levels_km"] = sc.get("levels_km", {})
    out["watch_radius_km"] = sc.get("watch_radius_km", 25.0)
    out["speed_escalation"] = sc.get("speed_escalation", {})
    pp = (snapshot.get("screening", {}) or {}).get("primary_prediction", {}).get("satellites", []) or []
    p_meta = next((x for x in pp if str(x.get("norad")) == str(ev.get("primary", {}).get("norad"))), None)
    out["primary_epoch_utc"] = p_meta.get("epoch_utc") if p_meta else None
    so = ev.get("_secondary_omm") or {}
    out["secondary_epoch_utc"] = so.get("EPOCH")
    return out


def _forecast_series(cfg: dict[str, Any], omm: dict[str, Any], now: datetime,
                     horizon_days: int, step_seconds: float | None = None) -> list[dict[str, Any]]:
    """SGP4 外推：返回 [{time_utc, altitude_km(地心距-RE), a_alt_km(密切半长轴-RE), mean_motion_rev_day}]。"""
    try:
        satrec, _epoch = cw_propagate.omm_to_satrec(omm)
    except Exception as exc:  # noqa: BLE001
        logger.warning("构造 SGP4 失败：%s", type(exc).__name__)
        return []
    step = float(step_seconds or (cfg.get("decay", {}) or {}).get("forecast_step_seconds", 3600))
    jd, fr = cw_propagate.make_grid(now, float(horizon_days * 24), step)
    period_s = 1440.0 / float(omm["MEAN_MOTION"]) * 60.0
    # 轨道周期平均：在每个输出时刻对 ±半个周期的密切半长轴取样平均，平滑 J2 短周期振荡，
    # 得到与 TLE 平均半长轴同口径的“平均半长轴高度”趋势（LEO 衰减/MEO 稳定性一目了然）
    samples = 9
    out: list[dict[str, Any]] = []
    for i in range(len(jd)):
        t = now + timedelta(seconds=step * i)
        rec: dict[str, Any] = {"time_utc": to_utc_z(t), "altitude_km": None,
                               "a_alt_km": None, "mean_motion_rev_day": None}
        try:
            err, r, v = cw_propagate.propagate_one(satrec, float(jd[i]), float(fr[i]))
            if err == 0 and np.isfinite(r).all():
                rec["altitude_km"] = round(cw_propagate.geocentric_alt_km(r), 2)
            a_vals: list[float] = []
            for k in range(samples):
                dt_k = t + timedelta(seconds=period_s * (k - (samples - 1) / 2.0) / samples)
                jdk, frk = cw_propagate.utc_to_jd(dt_k)
                ek, rk, vk = satrec.sgp4(jdk, frk)
                if ek == 0 and np.isfinite(rk).all():
                    a_vals.append(cw_propagate.osculating_a_km(rk, vk))
            if a_vals:
                a_mean = float(np.mean(a_vals))
                rec["a_alt_km"] = round(a_mean - cw_propagate.RE, 2)
                if a_mean > 0:
                    rec["mean_motion_rev_day"] = round(math.sqrt(cw_propagate.MU / a_mean ** 3) * 86400.0 / (2 * math.pi), 6)
        except Exception:  # noqa: BLE001 - 单点失败按缺测
            pass
        out.append(rec)
    return out


def _write_results(ctx: PlatformContext, snapshot: dict[str, Any]) -> None:
    """按模块 C 需求规格 §7 落盘结构化结果文件（data_dir/orbit/results/）。"""
    try:
        cfg = load_orbit_config()
        results = _result_dir(ctx) / "results"
        results.mkdir(parents=True, exist_ok=True)
        gen = snapshot.get("generated_at_utc")
        sw = snapshot.get("space_weather", {}) or {}
        decay = snapshot.get("decay", {}) or {}
        screening = snapshot.get("screening", {}) or {}
        _write_json_file(results / "space_weather.json",
                         {"schema_version": "1.0", "generated_at": gen, **sw})
        _write_json_file(results / "decay_series.json", {
            "schema_version": "1.0", "generated_at": gen,
            "method": decay.get("method"), "series": decay.get("series"),
            "history_daily": decay.get("history_daily"),
        })
        _write_json_file(results / "decay_correlation.json", {
            "schema_version": "1.0", "generated_at": gen,
            "correlation": decay.get("correlation"), "storm_cases": decay.get("storm_cases"),
            "daily_analysis": decay.get("daily_analysis"),
        })
        _write_json_file(results / "conjunction_events.json", {
            "schema_version": "1.0", "generated_at": gen,
            "window": screening.get("window"), "primary_satellites": screening.get("primary_satellites"),
            "catalog": screening.get("catalog"), "events": screening.get("events"),
            "disclaimer": screening.get("disclaimer"),
        })
        # 主星未来 7 天外推（1 小时步长）
        now = _as_utc(snapshot.get("as_of_utc"), ctx.now_utc)
        primaries = []
        pp = (screening.get("primary_prediction") or {}).get("satellites", []) or []
        omm_map = screening.get("primary_omm") or {}
        for meta in pp:
            norad = str(meta.get("norad"))
            omm = omm_map.get(norad)
            primaries.append({
                "norad_cat_id": int(meta.get("norad")), "name": meta.get("name"),
                "label": meta.get("label"), "epoch_utc": meta.get("epoch_utc"),
                "epoch_age_days_now": meta.get("epoch_age_days_now"),
                "epoch_stale": meta.get("epoch_stale"), "gp_source": meta.get("gp_source"),
                "forecast": _forecast_series(cfg, omm, now, 7) if omm else [],
            })
        _write_json_file(results / "orbit_forecast.json", {
            "schema_version": "1.0", "generated_at": gen,
            "horizon_days": 7, "step_seconds": 3600, "primary_satellites": primaries,
            "definition": "a_alt_km=轨道周期平均密切半长轴-6378.137 km（平滑 J2 短周期项）；altitude_km=地心距-6378.137 km；SGP4 WGS-72 TEME",
        })
        # 简报（告警级事件逐个生成，监测级按批处理不逐条生成）
        bdir = results / "briefings"
        bdir.mkdir(parents=True, exist_ok=True)
        for old in list(bdir.glob("*.json")) + list(bdir.glob("*.md")):
            old.unlink(missing_ok=True)
        disclaimer = str(screening.get("disclaimer", ""))
        for ev in screening.get("events", []) or []:
            if ev.get("level") == "blue":
                continue
            ev2 = _event_for_briefing(cfg, snapshot, ev)
            window = {**screening.get("window", {}),
                      "levels_km": cfg.get("screening", {}).get("levels_km", {}),
                      "watch_radius_km": cfg.get("screening", {}).get("watch_radius_km", 25.0),
                      "speed_escalation": cfg.get("screening", {}).get("speed_escalation", {})}
            md = cw_briefing.build_event_briefing_md(ev2, window, disclaimer + " " + _pc_disclaimer(cfg))
            (bdir / f"{ev['event_id']}.md").write_text(md, encoding="utf-8")
            payload = cw_briefing.build_event_briefing_json(ev2, str(gen), disclaimer + " " + _pc_disclaimer(cfg))
            _write_json_file(bdir / f"{ev['event_id']}.json", payload)
    except Exception as exc:  # noqa: BLE001 - 结果文件落盘失败不影响响应
        logger.warning("写入 orbit 结构化结果文件失败：%s", type(exc).__name__)


def _persist_snapshot(ctx: PlatformContext, snapshot: dict[str, Any]) -> None:
    path = _result_path(ctx)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        tmp.replace(path)
    except Exception as exc:  # noqa: BLE001 - 落盘失败不影响响应
        logger.warning("持久化 orbit 最近结果失败：%s", type(exc).__name__)
    _write_results(ctx, snapshot)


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


def _json_size(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False))


def _fit_list_data(data: dict[str, Any], list_key: str, limit: int = 2030) -> dict[str, Any]:
    """按底座约定把小体量产物 data 压到 ≤2048 字符：超长时从列表尾部逐条裁剪。"""
    while _json_size(data) > limit and data.get(list_key):
        data[list_key] = data[list_key][:-1]
    return data


def _fit_lists(data: dict[str, Any], keys: tuple[str, ...], limit: int = 2030) -> dict[str, Any]:
    """依次裁剪多个列表字段，直到 data JSON ≤ limit 字符。"""
    for key in keys:
        while _json_size(data) > limit and data.get(key):
            data[key] = data[key][:-1]
    return data


def _brief_event_row(ev: dict[str, Any]) -> dict[str, Any]:
    p, s = ev.get("primary", {}) or {}, ev.get("secondary", {}) or {}
    rtn = ev.get("components_rtn_km") or {}
    return {
        "id": ev.get("event_id"), "level": ev.get("level"), "tca_utc": ev.get("tca_utc"),
        "miss_km": _round_num(ev.get("miss_distance_km"), 3),
        "rel_speed_km_s": _round_num(ev.get("relative_speed_kms"), 3),
        "primary": p.get("name"), "primary_norad": p.get("norad"),
        "secondary": " ".join(str(s.get("name") or s.get("norad")).split()),
        "secondary_norad": s.get("norad"), "object_type": s.get("object_type") or "PAYLOAD",
        "rtn_km": [_round_num(rtn.get("radial"), 2), _round_num(rtn.get("in_track"), 2),
                   _round_num(rtn.get("cross_track"), 2)] if rtn else None,
    }


def _write_artifact(ctx: PlatformContext, snapshot: dict[str, Any]) -> None:
    """写轨道预警产物（供首页索引与 AI 助手上下文读取，随快照刷新覆盖，每份 data ≤2048 字符）。"""
    cfg = load_orbit_config()
    as_of = _as_utc(snapshot.get("as_of_utc"), ctx.now_utc)
    days = _default_window_days(cfg)
    events = _filter_events(cfg, snapshot, ctx, days)
    alert_n = sum(1 for e in events if e.get("level") != "blue")
    min_miss = min((float(e["miss_distance_km"]) for e in events), default=None)
    debris_n = sum(1 for e in events
                   if str(e.get("secondary", {}).get("object_type") or "") in ("DEBRIS", "ROCKET BODY"))
    counts = {lvl: sum(1 for e in events if e.get("level") == lvl) for lvl in ("red", "orange", "yellow", "blue")}
    stats = _screening_stats(snapshot)
    sw = snapshot.get("space_weather", {}) or {}
    cur = sw.get("current", {}) or {}
    panel = _space_weather_panel(cfg, snapshot, ctx)
    sources = _source_refs(ctx, cfg, snapshot)
    demo = bool(snapshot.get("demo_mode"))
    demo_suffix = "（示例）" if demo else ""
    pred = (snapshot.get("screening", {}) or {}).get("primary_prediction", {}) or {}
    primaries = []
    for x in pred.get("satellites", []) or []:
        primaries.append({
            "norad": x.get("norad"), "name": x.get("name"), "epoch_utc": x.get("epoch_utc"),
            "epoch_age_days": _round_num(x.get("epoch_age_days_now"), 2),
            "gp_source": x.get("gp_source"), "epoch_stale": bool(x.get("epoch_stale")),
            "period_min": x.get("period_min"), "inclination_deg": x.get("inclination_deg"),
            "perigee_alt_km": x.get("perigee_alt_km"), "apogee_alt_km": x.get("apogee_alt_km"),
            "pred_alt_range_km": [x.get("pred_alt_min_km"), x.get("pred_alt_max_km")],
        })
    sw_speed = cur.get("solar_wind_speed_kms")
    sw_density = cur.get("solar_wind_density_pcm3")
    sw_dynp = (
        round(1.6726e-6 * float(sw_density) * float(sw_speed) ** 2, 3)
        if isinstance(sw_density, (int, float)) and isinstance(sw_speed, (int, float))
        else None
    )
    sw_compact = {
        "kp": _round_num(cur.get("kp"), 2), "ap": next((i.value for i in panel.indices if i.key == "ap"), None),
        "dst_nt": _round_num(cur.get("dst_nt"), 1), "f107_sfu": _round_num(cur.get("f107_sfu"), 1),
        "f107_81d_sfu": _round_num(cur.get("f107_81d_mean"), 1),
        "xray_class": cur.get("xray_class"), "proton_pfu": _round_num(cur.get("proton_flux_gt10mev_pfu"), 3),
        "proton100_pfu": _round_num(cur.get("proton_flux_gt100mev_pfu"), 3),
        "electron_pfu": _round_num(cur.get("electron_flux_gt2mev_pfu"), 1),
        "solar_wind_kms": _round_num(sw_speed, 1),
        "solar_wind_density_pcm3": _round_num(sw_density, 3),
        "solar_wind_dynp_npa": sw_dynp,
        "bz_nt": _round_num(cur.get("bz_nt"), 2), "bt_nt": _round_num(cur.get("imf_bt_nt"), 2),
        "observed_at_utc": cur.get("observed_at"), "degraded": bool(cur.get("degraded")),
        "recent_events": [f"{e.kind}:{e.title}" for e in panel.events[:4]],
    }
    try:
        # 1) 总览产物：窗口统计 + 主星 GP + 空间天气 + 最近事件
        snap_data = {
            "window_days": days, "demo_mode": demo,
            "events": {"total": len(events), "alert": alert_n, "monitor": len(events) - alert_n,
                       "debris_like": debris_n, "counts": counts,
                       "min_miss_km": _round_num(min_miss, 3),
                       "alert_threshold_km": float(cfg.get("screening", {}).get("threshold_km", 5.0)),
                       "watch_radius_km": float(cfg.get("screening", {}).get("watch_radius_km", 25.0))},
            "catalog": {"total": stats.catalog_total, "shell_kept": stats.shell_kept,
                        "shell_debris_like": stats.shell_debris_like, "horizon_days": 14},
            "primaries": primaries,
            "space_weather": sw_compact,
        }
        artifact_store.write(MODULE_ID, "orbit_snapshot", {
            "title": "轨道预警总览与主星/空间天气态势" + demo_suffix,
            "as_of_utc": as_of,
            "summary": (f"{days} 天窗口告警 {alert_n} 起，监测 {len(events) - alert_n} 起，最小距离 "
                        + (f"{min_miss:.3f} km" if min_miss is not None else "—")
                        + f"；壳层残骸/火箭体 {stats.shell_debris_like} 个"),
            "data": snap_data, "sources": sources,
        })
        # 2) 交会事件明细产物：默认窗口内全部事件（紧凑字段），供残骸/接近问答
        def _compact_ev(e: dict[str, Any]) -> dict[str, Any]:
            s_ = e.get("secondary", {}) or {}
            rtn = e.get("components_rtn_km") or {}
            row: dict[str, Any] = {
                "tca_utc": e.get("tca_utc"), "level": e.get("level"),
                "miss_km": _round_num(e.get("miss_distance_km"), 3),
                "rel_speed_km_s": _round_num(e.get("relative_speed_kms"), 3),
                "secondary": " ".join(str(s_.get("name") or s_.get("norad")).split()),
                "norad": s_.get("norad"), "object_type": s_.get("object_type") or "PAYLOAD",
            }
            if rtn:
                row["rtn_km"] = [_round_num(rtn.get("radial"), 2), _round_num(rtn.get("in_track"), 2),
                                 _round_num(rtn.get("cross_track"), 2)]
            return row

        prim_names = "、".join(
            f"{p.get('name')}({p.get('norad')})" for p in ((snapshot.get("screening", {}) or {}).get("primary_satellites") or [])
        )[:120]
        conj_data = {
            "window_days": days, "demo_mode": demo, "primary": prim_names,
            "counts": counts, "alert_events": alert_n, "monitor_events": len(events) - alert_n,
            "debris_like_events": debris_n, "min_miss_km": _round_num(min_miss, 3),
            "events": [_compact_ev(e) for e in events],
        }
        conj_data = _fit_list_data(conj_data, "events")
        artifact_store.write(MODULE_ID, "orbit_conjunctions", {
            "title": "接近事件清单（含残骸/火箭体）与 RTN 分量" + demo_suffix,
            "as_of_utc": as_of,
            "summary": (f"{days} 天内 {len(events)} 起接近事件（告警 {alert_n} / 监测 {len(events) - alert_n}，"
                        f"残骸类 {debris_n}），最小距离 " + (f"{min_miss:.3f} km" if min_miss is not None else "—")),
            "data": conj_data, "sources": sources,
        })
        # 3) 衰减分析产物（逐日 gp_history 统计/相关性/滞后/磁暴/高度分组）
        decay = snapshot.get("decay", {}) or {}
        da = decay.get("daily_analysis", {}) or {}
        corr = da.get("correlation") or {}
        pooled = corr.get("pooled") or {}
        SHORT = {"ISS (ZARYA)": "ISS", "CSS (TIANHE-1)": "CSS", "SWARM A": "SwarmA", "HST": "HST",
                 "NOAA 20": "NOAA20", "S6 MICHAEL FREILICH": "Sentinel6A", "SWARM A ": "SwarmA"}

        def _short(n: str) -> str:
            return SHORT.get(n, n)

        targets_d = []
        for t in (da.get("targets") or {}).values():
            if not isinstance(t, dict):
                continue
            targets_d.append({
                "name": _short(str(t.get("name"))), "norad": t.get("norad"),
                "alt_km": _round_num(t.get("altitude_km"), 1), "maneuver_days": t.get("n_maneuver_days"),
                "mean_m_per_day": _round_num((t.get("mean_decay_rate_km_per_day") or 0) * 1000, 1)
                if t.get("mean_decay_rate_km_per_day") is not None else None,
                "median_m_per_day": _round_num((t.get("median_decay_rate_km_per_day") or 0) * 1000, 1)
                if t.get("median_decay_rate_km_per_day") is not None else None,
            })
        targets_d.sort(key=lambda x: -(x.get("mean_m_per_day") or -1e9))

        def _corr(c: dict[str, Any] | None) -> dict[str, Any] | None:
            if not isinstance(c, dict) or c.get("pearson_r") is None:
                return None
            return {"r": c.get("pearson_r"), "rho": c.get("spearman_rho"), "p": c.get("pearson_p"), "n": c.get("n")}

        corr_d = {"n_days_used": pooled.get("n_days_used")}
        for _k, _label in (("vs_f107_adj", "f107_adj"), ("vs_Ap", "Ap"), ("vs_kp_max", "kp_max")):
            _c = _corr(pooled.get(_k))
            if _c is not None:
                corr_d[_label] = {"r": _c["r"], "rho": _c["rho"], "p": _c["p"]}
        lag_d = {k: {"lag_days": v.get("lag_days"), "r": v.get("pearson_r"), "rho": v.get("spearman_rho")}
                 for k, v in (da.get("lag_best") or {}).items() if isinstance(v, dict)}
        daily_storms_d = []
        for st in sorted((da.get("daily_storm_cases") or []), key=lambda x: -(x.get("peak_kp") or 0))[:1]:
            ratios_txt = "；".join(
                f"{_short(str(n))} {v.get('ratio_to_quiet')}倍"
                for n, v in (st.get("per_target") or {}).items() if v.get("ratio_to_quiet") is not None)
            daily_storms_d.append({"start_utc": st.get("start_utc"), "end_utc": st.get("end_utc"),
                                   "peak_kp": _round_num(st.get("peak_kp"), 2), "scale": st.get("scale"),
                                   "ratios_vs_quiet": ratios_txt})
        interval_storms_d = []
        # 快照区间优先保留 2024-05（逐日 gp_history 未覆盖的早期强磁暴）
        _sc = list(decay.get("storm_cases") or [])
        _sc.sort(key=lambda x: (0 if str(x.get("start_date", "")).startswith("2024-05") else 1, -(x.get("peak_kp") or 0)))
        for st in _sc[:1]:
            ratios_txt = "；".join(
                f"{_short(str(n))} {v.get('ratio_to_quiet')}倍"
                for n, v in (st.get("per_target") or {}).items() if v.get("ratio_to_quiet") is not None)
            interval_storms_d.append({"start_date": st.get("start_date"), "end_date": st.get("end_date"),
                                      "peak_kp": _round_num(st.get("peak_kp"), 2), "scale": st.get("scale"),
                                      "ratios_vs_quiet": ratios_txt})
        se = da.get("superposed_epoch") or []
        se_vals = [p for p in se if p.get("mean_decay_rate_km_per_day") is not None]
        se_peak = max(se_vals, key=lambda p: p["mean_decay_rate_km_per_day"]) if se_vals else None
        se_pre = next((p for p in se_vals if p.get("offset_days") == -1), se_vals[0] if se_vals else None)
        alt_groups = [{"name": g.get("name"), "n_days": g.get("n_days"),
                       "mean_m_per_day": _round_num((g.get("mean_decay_rate_km_per_day") or 0) * 1000, 1)
                       if g.get("mean_decay_rate_km_per_day") is not None else None}
                      for g in (da.get("altitude_groups") or [])]
        hw = da.get("history_window") or {}
        decay_data = {
            "available": bool(da.get("available")), "demo_mode": demo,
            "history_start": (hw.get("start_utc") or "")[:10], "history_end": (hw.get("end_utc") or "")[:10],
            "targets": targets_d,
            "correlation_pooled": corr_d,
            "lag_best_0to10d": lag_d,
            "storms_daily_gp_history": daily_storms_d,
            "storms_snapshot_interval": interval_storms_d,
            "superposed_epoch": ({"peak_offset_days": se_peak.get("offset_days"),
                                  "peak_mean_m_per_day": _round_num((se_peak.get("mean_decay_rate_km_per_day") or 0) * 1000, 1),
                                  "pre_storm_offset_-1_m_per_day": _round_num((se_pre.get("mean_decay_rate_km_per_day") or 0) * 1000, 1)
                                  if se_pre else None, "offsets_range_days": [-3, 7]} if se_peak else None),
            "altitude_groups": alt_groups,
        }
        decay_data = _fit_lists(decay_data, (
            "altitude_groups", "storms_snapshot_interval", "storms_daily_gp_history", "targets"))
        artifact_store.write(MODULE_ID, "orbit_decay_analysis", {
            "title": "低轨衰减分析（逐日衰减率/相关性/滞后/磁暴倍数/高度分组）" + demo_suffix,
            "as_of_utc": as_of,
            "summary": ("逐日衰减统计与相关性/滞后/磁暴响应" if da.get("available")
                        else "演示/降级数据：无逐日 gp_history 分析，仅快照区间统计"),
            "data": decay_data, "sources": sources,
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
    sources = [
        SourceRef(name="空间天气实况（SWPC/DONKI）", updated_at_utc=obs, stale=bool(cur.get("gateway_stale"))),
        SourceRef(name="GFZ Kp/ap/F10.7 日值", updated_at_utc=as_of, stale=False),
    ]
    if ctx.config.spacetrack_configured:
        sources.append(SourceRef(name="Space-Track GP（主星/衰减/残骸编目）", updated_at_utc=as_of, stale=False))
    sources.append(SourceRef(name="CelesTrak GP/SGP4", updated_at_utc=as_of, stale=False))
    return sources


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
            epoch_age_days=float(m["epoch_age_days_now"]) if m and m.get("epoch_age_days_now") is not None else None,
            gp_source=m.get("gp_source") if m else None,
            period_minutes=float(m["period_min"]) if m and m.get("period_min") is not None else None,
        ))
    return out


def _kp_chart(cfg: dict[str, Any], sw: dict[str, Any], demo: bool, now: datetime) -> ChartSpec | None:
    """近 N 天 Kp 3 小时序列（GFZ 日值文件 8 段/日；标签取区间起点 UTC）。"""
    daily = sw.get("daily") or []
    days = int((cfg.get("space_weather", {}) or {}).get("kp_chart_days", 7))
    rows = daily[-days:]
    points: list[ChartPoint] = []
    for r in rows:
        vals = r.get("kp_3h")
        if not isinstance(vals, list) or len(vals) != 8:
            continue
        try:
            base = datetime.strptime(r["date"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except (ValueError, KeyError):
            continue
        for i, kp in enumerate(vals):
            if kp is None:
                continue
            points.append(ChartPoint(time_utc=base + timedelta(hours=3 * i), value=float(kp)))
    if len(points) < 2:
        return None
    th = (cfg.get("space_weather", {}) or {}).get("thresholds", {}) or {}
    thresholds = []
    for key, label, sev in (("kp_watch", "关注", "watch"), ("kp_warning", "警告", "warning"),
                            ("kp_critical", "严重", "critical")):
        if th.get(key) is not None:
            thresholds.append(ChartThreshold(value=float(th[key]), label=label, severity=sev))
    return ChartSpec(
        chart_id="orbit.sw.kp_recent",
        title=f"近 {len(rows)} 天 Kp 指数（3 小时）",
        subtitle="GFZ Kp 定值 · 时间标签取 3 小时区间起点 UTC" + (" · 示例数据" if demo else ""),
        y_axis=YAxis(label="Kp", unit=""),
        series=[ChartSeries(id="kp", label="Kp", type="line", points=points)],
        thresholds=thresholds, annotations=[],
    )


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
    proton100 = cur.get("proton_flux_gt100mev_pfu")
    electron = cur.get("electron_flux_gt2mev_pfu")
    bz = cur.get("bz_nt")
    bt = cur.get("imf_bt_nt")
    density = cur.get("solar_wind_density_pcm3")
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

    def proton100_sev(v):
        if v is None:
            return "info"
        if v >= float(th.get("proton100_warning_pfu", 10.0)):
            return "warning"
        if v >= float(th.get("proton100_watch_pfu", 1.0)):
            return "watch"
        return "info"

    def electron_sev(v):
        if v is None:
            return "info"
        if v >= float(th.get("electron_warning_pfu", 10000.0)):
            return "warning"
        if v >= float(th.get("electron_watch_pfu", 1000.0)):
            return "watch"
        return "info"

    def bz_sev(v):
        if v is None:
            return "info"
        if v <= float(th.get("bz_warning_nt", -20.0)):
            return "warning"
        if v <= float(th.get("bz_watch_nt", -10.0)):
            return "watch"
        return "info"

    # Ap 日值（GFZ 最近一个有值日）
    ap_val, ap_date = None, None
    for r in reversed(sw.get("daily") or []):
        if r.get("Ap") is not None:
            ap_val, ap_date = float(r["Ap"]), r.get("date")
            break
    xcls_s = str(xcls) if xcls else None
    xsev = "critical" if xcls_s and xcls_s.startswith("X") else "warning" if xcls_s and xcls_s.startswith("M") else "info"
    kp_obs = _as_utc(cur.get("kp_observed_at"), observed)
    indices = [
        schemas.SpaceWeatherIndex(key="kp", label="Kp 指数", value=_round_num(kp, 2), unit=None,
                                  severity=kp_sev(kp), observed_at_utc=kp_obs,
                                  hint=f"关注≥{th.get('kp_watch', 5)} / 警告≥{th.get('kp_warning', 6)} / 严重≥{th.get('kp_critical', 7)}"),
        schemas.SpaceWeatherIndex(key="ap", label="Ap 日值", value=_round_num(ap_val, 0), unit=None,
                                  severity="watch" if ap_val is not None and ap_val >= 50 else "info",
                                  observed_at_utc=_as_utc(ap_date, observed),
                                  hint="GFZ 日值（Ap≥50 表示强扰动）"),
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
        schemas.SpaceWeatherIndex(key="proton_100", label="≥100 MeV 质子通量", value=_round_num(proton100, 3), unit="pfu",
                                  severity=proton100_sev(proton100), observed_at_utc=observed,
                                  hint=f"高能质子 SEP · 关注≥{th.get('proton100_watch_pfu', 1)} pfu"),
        schemas.SpaceWeatherIndex(key="electron", label="≥2 MeV 电子通量", value=_round_num(electron, 1), unit="pfu",
                                  severity=electron_sev(electron), observed_at_utc=observed,
                                  hint=f"GEO/MEO 充电风险 · 关注≥{th.get('electron_watch_pfu', 1000):g} pfu"),
        schemas.SpaceWeatherIndex(key="solar_wind", label="太阳风速度", value=_round_num(cur.get("solar_wind_speed_kms"), 1),
                                  unit="km/s", severity="info", observed_at_utc=observed,
                                  hint=(
                                      f"质子密度 {density:g} p/cm³ · 动压 {1.6726e-6 * density * float(cur.get('solar_wind_speed_kms')) ** 2:.2f} nPa"
                                      if isinstance(density, (int, float)) and isinstance(cur.get("solar_wind_speed_kms"), (int, float))
                                      else f"质子密度 {density if density is not None else '—'} p/cm³"
                                  )),
        schemas.SpaceWeatherIndex(key="bz", label="行星际磁场 Bz", value=_round_num(bz, 2), unit="nT",
                                  severity=bz_sev(bz), observed_at_utc=observed,
                                  hint=f"Bt {bt if bt is not None else '—'} nT · 南向(负)持续易引发地磁暴"),
    ]

    events: list[schemas.SpaceWeatherEvent] = []
    ev = sw.get("events", {}) or {}
    sev_map = {"critical": "critical", "warning": "warning", "watch": "watch", "summary": "info",
               "info": "info", "alert": "warning"}
    for i, a in enumerate((ev.get("alerts") or [])[:4]):
        raw_title = str(a.get("summary") or "空间天气预警").replace("\n", " ").strip()
        title = cw_advisories.swpc_cn_title(raw_title) if not demo else raw_title
        cn_detail = cw_advisories.swpc_cn_summary(raw_title) if not demo and title != raw_title else None
        events.append(schemas.SpaceWeatherEvent(
            event_id=f"alert-{i}-{a.get('product_id', 'SW')}", kind="alert", title=title[:80],
            severity=sev_map.get(str(a.get("severity", "info")).lower(), "info"),
            start_utc=_as_utc(a.get("issued_at"), as_of),
            detail=(cn_detail or str(a.get("message") or ""))[:200] or None,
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
            title="日冕物质抛射" + (f"（{round(float(speed))} km/s）" if isinstance(speed, (int, float)) else ""),
            severity="info", start_utc=_as_utc(cme.get("start_time"), as_of),
            detail=(cme.get("source_location") or None), source_name="示例数据" if demo else "NASA DONKI",
        ))
    events.sort(key=lambda e: e.start_utc, reverse=True)
    return schemas.SpaceWeatherPanel(
        indices=indices, events=events[:30],
        kp_chart=_kp_chart(cfg, sw, demo, ctx.now_utc),
        sources=_source_refs(ctx, cfg, snapshot),
        stale=False, degraded=bool(cur.get("degraded") or cur.get("gateway_stale")),
        demo_mode=demo,
    )


def _module_omm(norad: int) -> dict[str, Any] | None:
    """模块自带离线 OMM 数据（仅演示/离线回退用，来源于公开 CelesTrak GP）。"""
    path = MODULE_DIR / "data" / f"omm_{int(norad)}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list) and data:
            return data[0]
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _satellite_omm(cfg: dict[str, Any], sat: dict[str, Any], ctx: PlatformContext,
                   snapshot: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """读取卫星 OMM：优先用快照内已获取的最新 GP（视图路径零网络）；其次模块离线 OMM/TLE；真实模式最后才拉取。"""
    norad = int(sat["norad_id"])
    if snapshot:
        sn = snapshot.get("screening", {}) or {}
        omm = (sn.get("primary_omm") or {}).get(str(norad))
        if not omm:
            omm = ((snapshot.get("decay", {}) or {}).get("latest_omm") or {}).get(str(norad))
        if isinstance(omm, dict) and omm.get("EPOCH"):
            return omm
    off = _module_omm(norad)
    if off is not None:
        return off
    tle_file = sat.get("tle_file")
    tle_path = (MODULE_DIR / str(tle_file)) if tle_file else None
    if tle_path and tle_path.is_file():
        try:
            return cw_ephemeris.load_tle_file(tle_path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取 %s 的 TLE 失败：%s", sat["satellite_id"], type(exc).__name__)
    if ctx.demo_mode or snapshot is not None:
        # 快照已携带最新 GP；视图路径不发起网络请求（避免慢上游阻塞页面）
        return None
    try:
        cache_dir = _result_dir(ctx) / "cache"
        st = cfg.get("spacetrack", {}) or {}
        omm, _source = cw_ephemeris.fetch_latest_gp(
            int(sat["norad_id"]), cache_dir,
            cache_hours=float(st.get("gp_cache_minutes", 60.0)) / 60.0,
            timeout=int(st.get("timeout_s", 60)),
            spacetrack_creds=_spacetrack_creds(ctx),
            tle_file=tle_path if tle_path and tle_path.is_file() else None,
        )
        return omm
    except Exception as exc:  # noqa: BLE001
        logger.warning("获取 %s 的 GP 失败：%s", sat["satellite_id"], type(exc).__name__)
        return None


def _history_points(cfg: dict[str, Any], snapshot: dict[str, Any], sat: dict[str, Any],
                    ctx: PlatformContext) -> tuple[list[ChartPoint], str | None]:
    decay = snapshot.get("decay", {}) or {}
    norad = int(sat["norad_id"])
    rows = (decay.get("history_daily") or {}).get(str(norad)) or []
    limit = int((cfg.get("decay", {}) or {}).get("chart_history_days", 180))
    pts: list[ChartPoint] = []
    src: str | None = None
    if rows:
        for r in rows[-limit:]:
            val = r.get("altitude_km")
            if val is None and r.get("a_km") is not None:
                val = float(r["a_km"]) - 6378.137
            pts.append(ChartPoint(time_utc=_as_utc(r.get("day_utc"), ctx.now_utc),
                                  value=round(float(val), 2) if val is not None else None))
        src = "Space-Track gp_history 逐日 GP"
    else:
        target = next((ser for ser in decay.get("series", []) or []
                       if int(ser.get("norad", -1)) == norad), None)
        if target:
            for s in target.get("snapshots", []) or []:
                val = s.get("altitude_km")
                if val is None and s.get("a_km") is not None:
                    val = float(s["a_km"]) - 6378.137
                pts.append(ChartPoint(time_utc=_as_utc(s.get("epoch_utc"), ctx.now_utc),
                                      value=round(float(val), 2) if val is not None else None))
            src = "历史 TLE 快照"
    pts.sort(key=lambda p: p.time_utc)
    clean: list[ChartPoint] = []
    for p in pts:
        if clean and p.time_utc <= clean[-1].time_utc:
            continue
        clean.append(p)
    return clean, src


def _forecast_points(cfg: dict[str, Any], sat: dict[str, Any], ctx: PlatformContext,
                     horizon_days: int, omm: dict[str, Any] | None = None,
                     snapshot: dict[str, Any] | None = None) -> list[ChartPoint]:
    """用 SGP4 对选中卫星做未来 N 天半长轴高度外推（默认 1 小时一点）。"""
    omm = omm if omm is not None else _satellite_omm(cfg, sat, ctx, snapshot)
    if omm is None:
        return []
    series = _forecast_series(cfg, omm, ctx.now_utc, horizon_days)
    return [ChartPoint(time_utc=_as_utc(r["time_utc"], ctx.now_utc), value=r["a_alt_km"]) for r in series]


def _decay_chart(cfg: dict[str, Any], snapshot: dict[str, Any], sat: dict[str, Any],
                 ctx: PlatformContext, days: int | None = None) -> ChartSpec:
    demo = bool(snapshot.get("demo_mode"))
    horizon = int(days if days is not None else (cfg.get("screening", {}) or {}).get("horizon_days", 7))
    history, hist_src = _history_points(cfg, snapshot, sat, ctx)
    forecast = _forecast_points(cfg, sat, ctx, horizon, snapshot=snapshot)

    annotations: list[ChartAnnotation] = []
    decay = snapshot.get("decay", {}) or {}
    for st in (decay.get("storm_cases", []) or [])[:6]:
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

    all_times = [p.time_utc for p in history] + [p.time_utc for p in forecast]
    if all_times:
        t_min, t_max = min(all_times), max(all_times)
        annotations = [a for a in annotations if t_min <= a.time_utc <= t_max]

    series: list[ChartSeries] = []
    if history:
        series.append(ChartSeries(id="history_altitude_km", label="历史实测（半长轴高度）", type="line", points=history))
    if forecast:
        series.append(ChartSeries(id="forecast_altitude_km", label=f"未来{horizon}天外推（SGP4）", type="line", points=forecast))

    vals = [p.value for p in history + forecast if p.value is not None]
    range_txt = f" · 高度范围 {min(vals):.0f}–{max(vals):.0f} km" if vals else ""
    src_txt = f"历史：{hist_src}；" if hist_src else ""
    subtitle = (f"{src_txt}外推：SGP4(WGS-72 TEME) {horizon} 天 · 高度=周期平均密切半长轴−6378.137 km"
                + range_txt + (" · 示例数据" if demo else ""))
    chart_id = f"orbit.decay.{sat['satellite_id']}"
    if series:
        title = (f"{sat['name']} 轨道高度：历史实测与未来{horizon}天外推"
                 if history else f"{sat['name']} 未来{horizon}天轨道高度外推（SGP4）")
        return ChartSpec(
            chart_id=chart_id, title=title, subtitle=subtitle,
            y_axis=YAxis(label="半长轴高度", unit="km"),
            series=series, thresholds=[], annotations=annotations,
        )
    # 无任何 GP 数据：返回空系列占位
    return ChartSpec(
        chart_id=chart_id, title=f"{sat['name']} 轨道高度（暂无星历数据）",
        subtitle="未获取到该卫星的 GP/TLE 数据" + (" · 示例数据" if demo else ""),
        y_axis=YAxis(label="半长轴高度", unit="km"), series=[], thresholds=[], annotations=[],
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
    rtn = ev.get("components_rtn_km")
    rtn_model = None
    if isinstance(rtn, dict):
        rtn_model = schemas.RtnComponents(
            radial_km=float(rtn.get("radial", 0.0)), in_track_km=float(rtn.get("in_track", 0.0)),
            cross_track_km=float(rtn.get("cross_track", 0.0)),
        )
    sec_omm = ev.get("_secondary_omm") or {}
    sec_type = s.get("object_type") or sec_omm.get("OBJECT_TYPE")
    return schemas.ConjunctionEvent(
        event_id=str(ev["event_id"]), satellite_id=sat_id,
        primary=schemas.TargetRef(
            name=str(p.get("name") or sat_id), norad_id=int(p["norad"]),
            cospar_id=primary_cfg.get("cospar_id") if primary_cfg else None,
            object_type="PAYLOAD", role="primary", satellite_id=sat_id),
        secondary=schemas.TargetRef(
            name=" ".join(str(s.get("name") or s["norad"]).split()), norad_id=int(s["norad"]),
            cospar_id=s.get("object_id"), object_group=s.get("group"),
            object_type=sec_type, role="secondary"),
        tca_utc=_as_utc(ev.get("tca_utc"), as_of),
        miss_distance_km=round(float(ev["miss_distance_km"]), 4),
        relative_speed_km_s=round(float(ev.get("relative_speed_kms", 0.0)), 4),
        components_rtn_km=rtn_model,
        primary_epoch_age_days=_round_num(ev.get("primary_epoch_age_days"), 3),
        secondary_epoch_age_days=_round_num(ev.get("secondary_epoch_age_days"), 3),
        primary_epoch_stale=bool(ev.get("primary_epoch_stale", False)),
        secondary_epoch_stale=bool(ev.get("secondary_epoch_stale", False)),
        fast_approach=bool(ev.get("fast_approach", False)),
        level=ev.get("level", "blue"), severity=_severity_for_level(cfg, ev.get("level", "blue")),
        filter_stage=("MEO 壳层过滤(±80 km) + Space-Track/CelesTrak 全编目 + 60s 网格粗筛 + 下界剪枝 + TCA 精筛"
                      if sec_type in ("DEBRIS", "ROCKET BODY") else
                      "高度壳层过滤(±壳层余量)+60s网格粗筛+精确下界剪枝+TCA bounded精筛"),
        data_source="示例数据" if demo else "Space-Track/CelesTrak GP/OMM + SGP4(WGS-72 TEME)",
        data_as_of_utc=as_of, pc_demo=pc_val, pc_basis=ev.get("pc_basis"),
        threshold_km=float(ev.get("threshold_km", 5.0)),
    )


def _event_detail(cfg: dict[str, Any], snapshot: dict[str, Any], ev: dict[str, Any]) -> schemas.ConjunctionDetail:
    base = _event_to_schema(cfg, snapshot, ev)
    demo = bool(snapshot.get("demo_mode"))
    sc = cfg.get("screening", {}) or {}
    levels = sc.get("levels_km", {})
    window = {
        "start_utc": snapshot.get("as_of_utc"), "end_utc": snapshot.get("as_of_utc"),
        "step_seconds": sc.get("step_seconds", 60),
        "levels_km": levels,
        "watch_radius_km": sc.get("watch_radius_km", 25.0),
        "speed_escalation": sc.get("speed_escalation", {}),
    }
    disclaimer = str((snapshot.get("screening", {}) or {}).get(
        "disclaimer", "基于公开 TLE/SGP4 的接近事件初筛，非碰撞概率预警。"))
    ev2 = _event_for_briefing(cfg, snapshot, ev)
    md = cw_briefing.build_event_briefing_md(ev2, window, disclaimer + " " + _pc_disclaimer(cfg))
    if demo:
        md = md.replace("# 接近事件简报", "# 接近事件简报（示例数据）", 1)
    rp = ev.get("relative_position_teme_km") or []
    return schemas.ConjunctionDetail(
        **base.model_dump(),
        primary_altitude_km=ev.get("primary_altitude_km"),
        secondary_altitude_km=ev.get("secondary_altitude_km"),
        relative_position_teme_km=[float(x) for x in rp[:3]],
        pc_disclaimer=_pc_disclaimer(cfg),
        briefing_markdown=md, disclaimer=disclaimer,
    )


def _screening_stats(snapshot: dict[str, Any]) -> schemas.ScreeningStats:
    screening = snapshot.get("screening", {}) or {}
    cat = (screening.get("catalog") or {}).get("stats", {}) or {}
    counts = cat.get("counts") or {}
    window = screening.get("window") or {}
    return schemas.ScreeningStats(
        catalog_total=int(cat.get("catalog_total", 0)),
        catalog_groups=int(sum(1 for s in ((screening.get("catalog") or {}).get("statuses") or [])
                               if s.get("count"))),
        shell_kept=int(cat.get("shell_kept", 0)),
        shell_debris_like=int(cat.get("shell_debris_like", 0)),
        candidate_pairs=int(cat.get("candidate_pairs", 0)),
        refine_calls=int(cat.get("refine_calls", 0)),
        events_total=int(cat.get("events_total", 0)),
        red=int(counts.get("red", 0)), orange=int(counts.get("orange", 0)),
        yellow=int(counts.get("yellow", 0)), blue=int(counts.get("blue", 0)),
        runtime_seconds=_round_num(screening.get("runtime_seconds"), 2),
        horizon_days=_round_num(window.get("horizon_days"), 1),
    )


def _primary_epoch_meta(snapshot: dict[str, Any], norad: str | None = None) -> dict[str, Any] | None:
    pred = (snapshot.get("screening", {}) or {}).get("primary_prediction", {}) or {}
    sats = pred.get("satellites", []) or []
    if not sats:
        return None
    if norad is not None:
        m = next((x for x in sats if str(x.get("norad")) == str(norad)), None)
        if m is not None:
            return m
    return sats[0]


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
    debris_n = sum(1 for e in events
                   if str(e.get("secondary", {}).get("object_type") or "") in ("DEBRIS", "ROCKET BODY"))
    alert_sev: Severity = ("critical" if counts["red"] else "warning" if counts["orange"]
                           else "watch" if counts["yellow"] else "info")
    stats = _screening_stats(snapshot)
    epoch_meta = _primary_epoch_meta(snapshot, sat["satellite_id"] if sat["role"] == "primary" else None)
    epoch_age = _round_num(epoch_meta.get("epoch_age_days_now"), 1) if epoch_meta else None
    epoch_stale = bool(epoch_meta.get("epoch_stale", False)) if epoch_meta else False
    gp_source = str(epoch_meta.get("gp_source") or "") if epoch_meta else ""
    debris_hint = f"含残骸/火箭体 {debris_n} 起" if debris_n else "当前窗口无残骸类接近事件"
    kpis = [
        KpiItem(key="alert_events", label=f"碰撞告警事件（≤{cfg.get('screening', {}).get('threshold_km', 5.0):g} km）",
                value=alert_n, unit="起", severity=alert_sev,
                hint=f"仅接近事件 · 严重{counts['red']}/警告{counts['orange']}/关注{counts['yellow']}"),
        KpiItem(key="monitor_events", label="监测事件（5–25 km）", value=monitor_n, unit="起", severity="info",
                hint=debris_hint),
        KpiItem(key="min_miss_distance", label="最小接近距离", value=round(min_miss, 3) if min_miss is not None else None,
                unit="km", severity=alert_sev if alert_n else "info",
                hint=("示例数据" if demo else f"未来 {days} 天窗口")),
        _space_weather_alert_kpi(cfg, snapshot, ctx),
        KpiItem(key="shell_kept", label="壳层内筛查目标", value=stats.shell_kept, unit="个", severity="info",
                hint=f"含残骸/火箭体 {stats.shell_debris_like} · 全编目 {stats.catalog_total}"),
        KpiItem(key="primary_epoch_age", label="主星历元年龄", value=epoch_age, unit="天",
                severity="warning" if epoch_stale else "info",
                hint=(f"{_GP_SOURCE_LABELS.get(gp_source, gp_source or '—')} · "
                      f"历元 {epoch_meta.get('epoch_utc') if epoch_meta else '—'}"
                      + (" · 已陈旧" if epoch_stale else ""))),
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
        screening_stats=stats,
        sources=_source_refs(ctx, cfg, snapshot),
        notes=("示例数据：源自 2026-12-17/18 历史运行示例并平移至演示基准时刻，非实时预报" if demo
               else ("结果已陈旧，显示上次计算" if stale else None)),
    )


def refresh_orbit(ctx: PlatformContext, window_days: int | None = None,
                  satellite_id: str | None = None) -> schemas.OrbitOverview:
    """手动刷新：跳过快照 TTL，尽量拉取最新 TLE（Space-Track/CelesTrak 按节流窗口）与空间天气后重算。"""
    cfg = load_orbit_config()
    days = _validate_window_days(_default_window_days(cfg) if window_days is None else int(window_days), cfg)
    sat = _resolve_satellite(cfg, satellite_id)
    if ctx.demo_mode:
        return get_overview(ctx, window_days=days, satellite_id=sat["satellite_id"])
    with _COMPUTE_LOCK:
        try:
            snap = compute_real_snapshot(ctx, force=True)
        except AppError:
            raise
        except UpstreamTimeout as exc:
            raise AppError("UPSTREAM_TIMEOUT", 504, "上游数据源超时", "轨道预警上游请求超时，请稍后重试", retryable=True) from exc
        except UpstreamError as exc:
            raise AppError("UPSTREAM_ERROR", 502, "上游数据源不可用", "轨道预警上游数据更新失败，请稍后重试", retryable=True) from exc
        except Exception as exc:  # noqa: BLE001
            logger.warning("orbit 手动刷新失败：%s", type(exc).__name__)
            raise AppError("UPSTREAM_ERROR", 502, "上游数据源不可用", "轨道预警更新失败，请稍后重试", retryable=True) from exc
        with _MEM_LOCK:
            global _mem_snapshot
            _mem_snapshot = snap
        _persist_snapshot(ctx, snap)
        _write_artifact(ctx, snap)
    return get_overview(ctx, window_days=days, satellite_id=sat["satellite_id"])


def get_decay_chart(ctx: PlatformContext, satellite_id: str | None = None,
                    window_days: int | None = None) -> ChartSpec:
    cfg = load_orbit_config()
    days = _validate_window_days(_default_window_days(cfg) if window_days is None else int(window_days), cfg)
    sat = _resolve_satellite(cfg, satellite_id)
    snapshot, _stale = get_snapshot(ctx)
    return _decay_chart(cfg, snapshot, sat, ctx, days=days)


def get_conjunctions(ctx: PlatformContext, window_days: int | None = None,
                     satellite_id: str | None = None) -> schemas.ConjunctionList:
    cfg = load_orbit_config()
    days = _validate_window_days(_default_window_days(cfg) if window_days is None else int(window_days), cfg)
    sat_filter: str | None = None
    if satellite_id is not None and satellite_id != "":
        sat = _resolve_satellite(cfg, satellite_id)
        sat_filter = sat["satellite_id"] if sat["role"] == "primary" else "__none__"
    snapshot, stale = get_snapshot(ctx)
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
        stale=stale, stats=_screening_stats(snapshot),
        sources=_source_refs(ctx, cfg, snapshot),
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


def _corr_block_model(d: dict[str, Any] | None) -> schemas.DailyCorrelationBlock | None:
    if not isinstance(d, dict):
        return None
    def cs(key: str):
        v = d.get(key)
        return schemas.CorrelationStats(**v) if isinstance(v, dict) else None
    return schemas.DailyCorrelationBlock(
        n_days_used=int(d.get("n_days_used", 0)),
        vs_f107_adj=cs("vs_f107_adj"), vs_f107_81d=cs("vs_f107_81d"),
        vs_Ap=cs("vs_Ap"), vs_kp_max=cs("vs_kp_max"), vs_SN=cs("vs_SN"),
    )


def _lag_point_model(d: dict[str, Any]) -> schemas.LagPoint:
    return schemas.LagPoint(
        lag_days=int(d.get("lag_days", 0)), n=int(d.get("n", 0)),
        pearson_r=d.get("pearson_r"), pearson_p=d.get("pearson_p"),
        spearman_rho=d.get("spearman_rho"), spearman_p=d.get("spearman_p"),
    )


def _daily_rate_chart(cfg: dict[str, Any], snapshot: dict[str, Any], sat: dict[str, Any],
                      ctx: PlatformContext) -> ChartSpec | None:
    """选中卫星逐日衰减率曲线（m/day）；疑似机动日以断点 + 竖线标注。"""
    rows = ((snapshot.get("decay", {}) or {}).get("history_daily") or {}).get(str(sat["norad_id"])) or []
    limit = int((cfg.get("decay", {}) or {}).get("chart_history_days", 180))
    points: list[ChartPoint] = []
    annotations: list[ChartAnnotation] = []
    for r in rows[-limit:]:
        t = _as_utc(r.get("day_utc"), ctx.now_utc)
        rate = r.get("decay_rate_km_per_day")
        maneuver = bool(r.get("maneuver_suspected"))
        val = None if (maneuver or rate is None) else round(float(rate) * 1000.0, 2)
        points.append(ChartPoint(time_utc=t, value=val))
        if maneuver and len(annotations) < 12:
            annotations.append(ChartAnnotation(time_utc=t, label="疑似机动", severity="watch"))
    if len(points) < 2:
        return None
    demo = bool(snapshot.get("demo_mode"))
    return ChartSpec(
        chart_id=f"orbit.decay_rate.{sat['satellite_id']}",
        title=f"{sat['name']} 逐日衰减率",
        subtitle=("decay_rate = −Δa/Δt（正值=高度衰减）· 剔除疑似机动日（断点 + 竖线）· "
                  "Space-Track gp_history 逐日 TLE" + (" · 示例数据" if demo else "")),
        y_axis=YAxis(label="日衰减率", unit="m/day"),
        series=[ChartSeries(id="decay_rate_m_per_day", label="日衰减率", type="line", points=points)],
        thresholds=[], annotations=annotations,
    )


def get_decay_analysis(ctx: PlatformContext, satellite_id: str | None = None,
                       ) -> schemas.DecayAnalysisResponse:
    cfg = load_orbit_config()
    snapshot, stale = get_snapshot(ctx)
    if satellite_id:
        chart_sat = _resolve_satellite(cfg, satellite_id)
    else:
        first_norad = int(((cfg.get("decay", {}) or {}).get("targets") or [{}])[0].get("norad", 0))
        chart_sat = next((s for s in _satellites(cfg) if int(s["norad_id"]) == first_norad), None) \
            or _resolve_satellite(cfg, None)
    daily_rate_chart = _daily_rate_chart(cfg, snapshot, chart_sat, ctx) if chart_sat else None
    demo = bool(snapshot.get("demo_mode"))
    start = ctx.now_utc
    as_of = _as_utc(snapshot.get("as_of_utc"), start)
    decay = snapshot.get("decay", {}) or {}
    da = decay.get("daily_analysis", {}) or {}
    corr = decay.get("correlation", {}) or {}

    interval_targets: list[schemas.IntervalTargetStat] = []
    for ser in decay.get("series", []) or []:
        ivs = ser.get("intervals", []) or []
        valid = [r for r in ivs if r.get("used_for_correlation") and (r.get("decay_rate_km_per_day") or 0) > 0]
        interval_targets.append(schemas.IntervalTargetStat(
            norad_id=int(ser.get("norad", 0)), name=str(ser.get("name") or ser.get("norad")),
            snapshots_count=len(ser.get("snapshots", []) or []),
            intervals_count=len(ivs), valid_intervals=len(valid),
            mean_decay_rate_km_per_day=(_round_num(float(np.mean([r["decay_rate_km_per_day"] for r in valid])), 4)
                                        if valid else None),
        ))

    interval_storm_cases: list[schemas.IntervalStormCase] = []
    for st in decay.get("storm_cases", []) or []:
        per = {}
        for name, v in (st.get("per_target") or {}).items():
            per[name] = schemas.IntervalStormTarget(
                decay_rate_km_per_day=v.get("decay_rate_km_per_day"),
                maneuver_suspected=bool(v.get("maneuver_suspected", False)),
                valid_decay_interval=bool(v.get("valid_decay_interval", False)),
                quiet_median_decay_km_per_day=v.get("quiet_median_decay_km_per_day"),
                ratio_to_quiet=v.get("ratio_to_quiet"),
            )
        interval_storm_cases.append(schemas.IntervalStormCase(
            start_utc=_as_utc(st.get("start_date"), start),
            end_utc=_as_utc(st.get("end_date"), start) + timedelta(days=1),
            peak_kp=float(st.get("peak_kp") or 0.0), scale=str(st.get("scale") or "G0"),
            per_target=per,
        ))

    targets: list[schemas.DecayTargetStat] = []
    for t in (da.get("targets") or {}).values():
        if not isinstance(t, dict):
            continue
        targets.append(schemas.DecayTargetStat(
            norad_id=int(t.get("norad", 0)), name=str(t.get("name") or t.get("norad")),
            altitude_km=t.get("altitude_km"), n_days=int(t.get("n_days", 0)),
            n_valid_days=int(t.get("n_valid_days", 0)), n_maneuver_days=int(t.get("n_maneuver_days", 0)),
            mean_decay_rate_km_per_day=t.get("mean_decay_rate_km_per_day"),
            median_decay_rate_km_per_day=t.get("median_decay_rate_km_per_day"),
            max_decay_rate_km_per_day=t.get("max_decay_rate_km_per_day"),
            min_decay_rate_km_per_day=t.get("min_decay_rate_km_per_day"),
            bstar_latest=t.get("bstar_latest"), bstar_mean=t.get("bstar_mean"),
            first_day_utc=_as_utc(t["first_day_utc"], start) if t.get("first_day_utc") else None,
            last_day_utc=_as_utc(t["last_day_utc"], start) if t.get("last_day_utc") else None,
            source=t.get("source"),
            maneuvers=[schemas.ManeuverFlag(
                day_utc=_as_utc(m.get("day_utc"), start),
                maneuver_da_km=m.get("maneuver_da_km"),
                decay_rate_km_per_day=m.get("decay_rate_km_per_day"),
            ) for m in (t.get("maneuvers") or [])][:30],
        ))
    targets.sort(key=lambda x: (-(x.altitude_km or 0.0)))

    lag_scan: dict[str, list[schemas.LagPoint]] = {}
    for key, pts in (da.get("lag_scan") or {}).items():
        lag_scan[str(key)] = [_lag_point_model(p) for p in pts or []]
    lag_best: dict[str, schemas.LagPoint] = {}
    for key, p in (da.get("lag_best") or {}).items():
        if isinstance(p, dict):
            lag_best[str(key)] = _lag_point_model(p)

    superposed = [schemas.SuperposedPoint(**p) for p in (da.get("superposed_epoch") or [])]
    storm_refs = [schemas.StormEventRef(
        start_utc=_as_utc(s.get("start_utc"), start), end_utc=_as_utc(s.get("end_utc"), start),
        peak_kp=float(s.get("peak_kp") or 0.0), scale=str(s.get("scale") or "G0"),
    ) for s in (da.get("storm_events_used") or [])]
    daily_cases: list[schemas.DailyStormCase] = []
    for st in da.get("daily_storm_cases") or []:
        per = {}
        for name, v in (st.get("per_target") or {}).items():
            per[name] = schemas.StormDailyTarget(**{k: v.get(k) for k in (
                "storm_mean_decay_km_per_day", "quiet_median_decay_km_per_day", "ratio_to_quiet",
                "n_storm_days", "n_quiet_days") if k in v})
        daily_cases.append(schemas.DailyStormCase(
            start_utc=_as_utc(st.get("start_utc"), start), end_utc=_as_utc(st.get("end_utc"), start),
            peak_kp=float(st.get("peak_kp") or 0.0), scale=str(st.get("scale") or "G0"), per_target=per,
        ))
    altitude_groups = [schemas.AltitudeGroupStat(**{k: g.get(k) for k in (
        "name", "targets", "n_days", "mean_decay_rate_km_per_day", "median_decay_rate_km_per_day") if k in g})
        for g in (da.get("altitude_groups") or [])]

    hw = da.get("history_window") or {}
    method = {str(k): str(v) for k, v in (decay.get("method") or {}).items()
              if not isinstance(v, (dict, list))}
    if da.get("method"):
        method["daily"] = str(da.get("method"))
    caveats = [str(x) for x in (corr.get("caveats") or [])] + [str(x) for x in (da.get("caveats") or [])]
    return schemas.DecayAnalysisResponse(
        generated_at_utc=_as_utc(snapshot.get("generated_at_utc"), start),
        as_of_utc=as_of, demo_mode=demo, stale=stale,
        available=bool(da.get("available", False)),
        daily_rate_chart=daily_rate_chart,
        history_window_start_utc=_as_utc(hw["start_utc"], start) if hw.get("start_utc") else None,
        history_window_end_utc=_as_utc(hw["end_utc"], start) if hw.get("end_utc") else None,
        targets=targets, interval_targets=interval_targets,
        pooled=_corr_block_model(da.get("correlation", {}).get("pooled") if da.get("correlation") else None),
        per_target={str(k): _corr_block_model(v) for k, v in ((da.get("correlation") or {}).get("per_target") or {}).items()
                    if v is not None},
        lag_scan=lag_scan, lag_best=lag_best, superposed_epoch=superposed,
        storm_events_used=storm_refs, daily_storm_cases=daily_cases,
        interval_storm_cases=interval_storm_cases, altitude_groups=altitude_groups,
        method=method, caveats=caveats,
        sources=_source_refs(ctx, cfg, snapshot),
        notes=("示例数据：演示模式，逐日 gp_history 分析不可用" if demo
               else ("结果已陈旧，显示上次计算" if stale else None)),
    )


def _prop_state(satrec, dt: datetime):
    jd, fr = cw_propagate.utc_to_jd(dt)
    err, r, v = satrec.sgp4(jd, fr)
    if err != 0 or not np.isfinite(r).all():
        return None, None, jd, fr
    return np.asarray(r, float), np.asarray(v, float), jd, fr


def _vec3(r: np.ndarray) -> schemas.Vec3:
    return schemas.Vec3(x_km=round(float(r[0]), 2), y_km=round(float(r[1]), 2),
                        z_km=round(float(r[2]), 2))


def _orbit_track(satrec, center: datetime, span_seconds: float, n_points: int) -> list[schemas.Vec3]:
    """惯性系（TEME）轨道轨迹：以一个完整轨道周期展示闭合椭圆（地球在三维场景中按 GMST 自转）。"""
    out: list[schemas.Vec3] = []
    if n_points < 2 or span_seconds <= 0:
        return out
    start = center - timedelta(seconds=span_seconds / 2.0)
    for i in range(n_points):
        t = start + timedelta(seconds=span_seconds * i / (n_points - 1))
        r, _v, _jd, _fr = _prop_state(satrec, t)
        if r is None:
            continue
        out.append(_vec3(r))
    return out


def _geodetic_at_teme(r_teme: np.ndarray, jd: float, fr: float) -> tuple[float, float, float]:
    """TEME 位置在该时刻的 WGS-84 经纬高（用该时刻 GMST 旋转到 ECEF 后求大地坐标）。"""
    r_ecef = cw_propagate.teme_to_ecef(r_teme, jd, fr)
    lat, lon, alt = cw_propagate.ecef_to_geodetic(r_ecef)
    return round(lat, 3), round(lon, 3), round(alt, 2)


def get_globe(ctx: PlatformContext, window_days: int | None = None,
              satellite_id: str | None = None) -> schemas.GlobeResponse:
    """3D 空间态势数据：主星与接近目标/残骸的 TEME（准惯性系）轨道与 TCA 位置；真实 SGP4 外推。

    采用惯性系展示：主星/次星各自一个完整轨道周期为闭合椭圆，地球按当前时刻 GMST 自转显示；
    经纬高为对应时刻的 ECEF 大地坐标（仅用于文字/副点信息）。
    """
    cfg = load_orbit_config()
    days = _validate_window_days(_default_window_days(cfg) if window_days is None else int(window_days), cfg)
    sat = _resolve_satellite(cfg, satellite_id)
    if sat["role"] != "primary":
        sat = next((s for s in _satellites(cfg) if s["role"] == "primary"), sat)
    snapshot, stale = get_snapshot(ctx)
    demo = bool(snapshot.get("demo_mode"))
    start = ctx.now_utc
    screening = snapshot.get("screening", {}) or {}
    events = _filter_events(cfg, snapshot, ctx, days, sat["satellite_id"])[:24]

    primary_omm = (screening.get("primary_omm") or {}).get(str(sat["norad_id"]))
    if not primary_omm:
        primary_omm = _satellite_omm(cfg, sat, ctx, snapshot)
    if not primary_omm:
        raise AppError("UPSTREAM_ERROR", 502, "上游数据源不可用", f"未获取到主星 {sat['norad_id']} 的 GP 数据", retryable=True)
    try:
        p_satrec, _ = cw_propagate.omm_to_satrec(primary_omm)
    except Exception as exc:  # noqa: BLE001
        raise AppError("UPSTREAM_ERROR", 502, "上游数据源不可用", "主星星历无法用于 SGP4 外推", retryable=True) from exc
    period_s = 1440.0 / float(primary_omm["MEAN_MOTION"]) * 60.0
    p_r, _v, p_jd, p_fr = _prop_state(p_satrec, start)
    if p_r is None:
        raise AppError("UPSTREAM_ERROR", 502, "上游数据源不可用", "主星在筛选时刻无法外推", retryable=True)
    lat, lon, alt = _geodetic_at_teme(p_r, p_jd, p_fr)
    start_jd, start_fr = cw_propagate.utc_to_jd(start)
    gmst = cw_propagate.gmst_rad(start_jd, start_fr)
    primary_target = schemas.GlobeTarget(
        id=f"primary-{sat['norad_id']}", role="primary", name=sat["name"],
        norad_id=int(sat["norad_id"]), object_type="PAYLOAD", severity="info",
        position_teme=_vec3(p_r), lat_deg=lat, lon_deg=lon, alt_km=alt,
        track_teme=_orbit_track(p_satrec, start, period_s, 121),
    )

    secondaries: list[schemas.GlobeTarget] = []
    globe_events: list[schemas.GlobeEvent] = []
    sec_cache: dict[int, dict[str, Any] | None] = {}
    for ev in events:
        s = ev.get("secondary", {}) or {}
        norad_s = int(s.get("norad", 0))
        if norad_s in sec_cache:
            s_omm = sec_cache[norad_s]
        else:
            s_omm = ev.get("_secondary_omm") or (_module_omm(norad_s) if demo else None)
            if s_omm is None and not demo:
                s_omm = (screening.get("secondary_omm") or {}).get(str(norad_s))
            sec_cache[norad_s] = s_omm
        tca = _as_utc(ev.get("tca_utc"), start)
        pr, _pv, pjd, pfr = _prop_state(p_satrec, tca)
        if pr is None:
            continue
        sec_r = None
        sec_jd, sec_fr = pjd, pfr
        sec_track: list[schemas.Vec3] = []
        if s_omm:
            try:
                s_satrec, _ = cw_propagate.omm_to_satrec(s_omm)
                sr, _sv, sjd, sfr = _prop_state(s_satrec, tca)
                if sr is not None:
                    sec_r, sec_jd, sec_fr = sr, sjd, sfr
                    s_period_s = 1440.0 / float(s_omm["MEAN_MOTION"]) * 60.0
                    sec_track = _orbit_track(s_satrec, tca, s_period_s, 73)
            except Exception:  # noqa: BLE001 - 单个次星外推失败跳过
                sec_r = None
        if sec_r is None:
            # 无次星 GP（如离线演示缺数据）：用 TCA 处相对位置近似（TEME），保证 3D 几何可见
            drel = ev.get("relative_position_teme_km") or [0.0, 0.0, 0.0]
            sec_r = pr - np.asarray(drel, float)
        slat, slon, salt = _geodetic_at_teme(sec_r, sec_jd, sec_fr)
        sec_type = s.get("object_type")
        sev = _severity_for_level(cfg, ev.get("level", "blue"))
        tid = f"event-{ev['event_id']}"
        secondaries.append(schemas.GlobeTarget(
            id=tid, role="secondary", name=" ".join(str(s.get("name") or norad_s).split()),
            norad_id=norad_s, object_type=sec_type, severity=sev, level=ev.get("level"),
            event_id=str(ev["event_id"]), tca_utc=tca,
            miss_distance_km=ev.get("miss_distance_km"),
            relative_speed_km_s=ev.get("relative_speed_kms"),
            position_teme=_vec3(sec_r), lat_deg=slat, lon_deg=slon, alt_km=salt,
            track_teme=sec_track,
        ))
        globe_events.append(schemas.GlobeEvent(
            event_id=str(ev["event_id"]), severity=sev, level=ev.get("level", "blue"),
            tca_utc=tca, miss_distance_km=float(ev.get("miss_distance_km", 0.0)),
            relative_speed_km_s=float(ev.get("relative_speed_kms", 0.0)),
            primary_position_teme=_vec3(pr), secondary_position_teme=_vec3(sec_r),
            secondary_target_id=tid, secondary_name=" ".join(str(s.get("name") or norad_s).split()),
            secondary_norad_id=norad_s, secondary_object_type=sec_type,
            fast_approach=bool(ev.get("fast_approach", False)),
        ))

    return schemas.GlobeResponse(
        generated_at_utc=_as_utc(snapshot.get("generated_at_utc"), start),
        as_of_utc=_as_utc(snapshot.get("as_of_utc"), start),
        window=TimeWindow(start_utc=start, end_utc=start + timedelta(days=days)),
        demo_mode=demo, stale=stale, earth_radius_km=6378.137, frame="TEME",
        earth_gmst_rad=round(float(gmst), 6),
        primary=primary_target, secondaries=secondaries, events=globe_events,
        notes=("示例数据，非实时预报；次星轨道为演示星历 SGP4 外推（TEME 惯性系）" if demo
               else ("结果已陈旧，显示上次计算" if stale else None)),
    )


def _demo_advisories(ctx: PlatformContext, cfg: dict[str, Any]) -> schemas.AdvisoriesResponse:
    """演示模式：把演示快照中的空间天气事件映射为播报条目（示例数据，不访问网络）。"""
    snapshot = build_demo_snapshot(ctx)
    as_of = _as_utc(snapshot.get("as_of_utc"), ctx.now_utc)
    sw = snapshot.get("space_weather", {}) or {}
    events = (sw.get("events", {}) or {})
    kind_category = {"storm": "geomagnetic", "flare": "solar_flare", "cme": "cme", "alert": "other"}
    items: list[schemas.AdvisoryItem] = []
    for ev in events.get("geomagnetic_storms_gfz_1y", []) or []:
        scale = str(ev.get("scale", "G0"))
        items.append(schemas.AdvisoryItem(
            id=f"demo:storm:{ev.get('id', ev.get('start_date'))}", source_key="demo", source_name="示例数据",
            category="geomagnetic", category_label=cw_advisories._CATEGORY_LABELS["geomagnetic"],
            action_label="事件", title=f"{scale} 地磁暴（峰值 Kp {ev.get('peak_kp')}）",
            summary="GFZ Kp 派生（示例数据）", severity="watch" if scale == "G1" else "warning",
            issued_at_utc=_as_utc(ev.get("start_date"), as_of),
            valid_to_utc=_as_utc(ev.get("end_date"), as_of) + timedelta(days=1) if ev.get("end_date") else None,
            noaa_scale=scale if scale.startswith("G") and scale != "G0" else None,
            orbit_impact=cw_advisories._ORBIT_IMPACT["geomagnetic"], is_active=False,
        ))
    for i, fl in enumerate(events.get("flares_goes_7d", []) or []):
        cls = str(fl.get("max_class") or "")
        items.append(schemas.AdvisoryItem(
            id=f"demo:flare:{i}", source_key="demo", source_name="示例数据",
            category="solar_flare", category_label=cw_advisories._CATEGORY_LABELS["solar_flare"],
            action_label="事件", title=f"{cls or '耀斑'} 耀斑", summary="NOAA SWPC GOES（示例数据）",
            severity="critical" if cls.startswith("X") else "warning" if cls.startswith("M") else "info",
            issued_at_utc=_as_utc(fl.get("max_time"), as_of),
            orbit_impact=cw_advisories._ORBIT_IMPACT["solar_flare"], is_active=False,
        ))
    for i, a in enumerate(events.get("alerts", []) or []):
        items.append(schemas.AdvisoryItem(
            id=f"demo:alert:{i}", source_key="demo", source_name="示例数据",
            category="other", category_label=cw_advisories._CATEGORY_LABELS["other"],
            action_label="预警", title=str(a.get("summary") or "空间天气预警")[:120],
            summary=str(a.get("message") or "")[:200] or None, severity="warning",
            issued_at_utc=_as_utc(a.get("issued_at"), as_of),
            orbit_impact=cw_advisories._ORBIT_IMPACT["other"], is_active=False,
        ))
    items.sort(key=lambda x: x.issued_at_utc, reverse=True)
    return schemas.AdvisoriesResponse(
        generated_at_utc=ctx.now_utc, as_of_utc=as_of, demo_mode=True, stale=False, degraded=False,
        scales=[], items=items[:60], polar=None, kp_forecast=[], kp_forecast_chart=None,
        forecast_text=None, forecast_issued_at_utc=None,
        sources=[SourceRef(name="示例数据", updated_at_utc=as_of, stale=False)],
        source_statuses=[schemas.AdvisorySourceStatus(key="demo", name="示例数据", status="ok", fetched_at_utc=as_of)],
        notes="示例数据：演示模式不加载在线空间天气预警播报",
    )


def _kp_forecast_chart(cfg: dict[str, Any], points: list[schemas.KpForecastPoint],
                       now: datetime, demo: bool) -> ChartSpec | None:
    start = now - timedelta(hours=12)
    end = now + timedelta(days=4)
    clean: list[ChartPoint] = []
    for p in points:
        if start <= p.time_utc <= end and (not clean or p.time_utc > clean[-1].time_utc):
            clean.append(ChartPoint(time_utc=p.time_utc, value=p.kp))
    if len(clean) < 2:
        return None
    th = (cfg.get("space_weather", {}) or {}).get("thresholds", {}) or {}
    thresholds = []
    for key, label, sev in (("kp_watch", "关注", "watch"), ("kp_warning", "警告", "warning"),
                            ("kp_critical", "严重", "critical")):
        if th.get(key) is not None:
            thresholds.append(ChartThreshold(value=float(th[key]), label=label, severity=sev))
    return ChartSpec(
        chart_id="orbit.advisories.kp_forecast",
        title="Kp 指数：近期观测 + 未来 3 天预报",
        subtitle="NOAA SWPC 3 小时 Kp（observed/estimated/predicted）" + (" · 示例数据" if demo else ""),
        y_axis=YAxis(label="Kp", unit=""),
        series=[ChartSeries(id="kp", label="Kp", type="line", points=clean)],
        thresholds=thresholds, annotations=[],
    )


def get_advisories(ctx: PlatformContext, refresh: bool = False) -> schemas.AdvisoriesResponse:
    """空间天气预警播报页（NOAA SWPC / NASA DONKI / D-RAP 极区吸收 / OVATION 极光），独立于总览页。"""
    cfg = load_orbit_config()
    if ctx.demo_mode:
        return _demo_advisories(ctx, cfg)
    now = ctx.now_utc
    cache_dir = _result_dir(ctx) / "cache"
    try:
        raw = cw_advisories.run(
            cfg.get("advisories", {}) or {}, cache_dir, now, donki_api_key=ctx.config.donki_api_key,
            force=refresh,
        )
    except UpstreamTimeout as exc:
        raise AppError("UPSTREAM_TIMEOUT", 504, "上游数据源超时", "空间天气预警上游请求超时，请稍后重试", retryable=True) from exc
    except UpstreamError as exc:
        raise AppError("UPSTREAM_ERROR", 502, "上游数据源不可用", "空间天气预警来源不可用，请稍后重试", retryable=True) from exc
    except Exception as exc:  # noqa: BLE001
        logger.warning("空间天气预警计算失败：%s", type(exc).__name__)
        raise AppError("UPSTREAM_ERROR", 502, "上游数据源不可用", "空间天气预警处理失败，请稍后重试", retryable=True) from exc

    scales = [schemas.ScaleDay(**s) for s in raw.get("scales", [])]
    items = [schemas.AdvisoryItem(**it) for it in raw.get("items", [])]
    polar_raw = raw.get("polar")
    polar = schemas.PolarActivity(**{k: polar_raw.get(k) for k in schemas.PolarActivity.model_fields
                                     if k in (polar_raw or {})}) if isinstance(polar_raw, dict) else None
    kp_points = [schemas.KpForecastPoint(**p) for p in raw.get("kp_forecast", [])]
    chart = _kp_forecast_chart(cfg, kp_points, now, False)
    statuses = [schemas.AdvisorySourceStatus(**st) for st in raw.get("source_statuses", [])]
    sources = [
        SourceRef(
            name=st.name, updated_at_utc=_as_utc(st.fetched_at_utc, now) if st.fetched_at_utc else now,
            stale=st.status == "stale_cache",
        )
        for st in statuses if st.status in ("ok", "cache", "stale_cache")
    ]
    failed = [st.name for st in statuses if st.status == "failed"]
    stale = any(st.status == "stale_cache" for st in statuses)
    degraded = bool(failed or stale)
    notes_parts = []
    if failed:
        notes_parts.append("部分来源不可用：" + "、".join(failed))
    if stale:
        notes_parts.append("部分来源显示旧缓存")
    return schemas.AdvisoriesResponse(
        generated_at_utc=now, as_of_utc=now, demo_mode=False, stale=stale, degraded=degraded,
        scales=scales, items=items, polar=polar, kp_forecast=kp_points, kp_forecast_chart=chart,
        forecast_text=raw.get("forecast_text"), forecast_issued_at_utc=raw.get("forecast_issued_at_utc"),
        sources=sources, source_statuses=statuses,
        notes="；".join(notes_parts) if notes_parts else None,
    )


# --------------------------------------------------------------------------
# 摘要 / 告警（只读缓存/fixture）
# --------------------------------------------------------------------------

def _summary_kpis(cfg: dict[str, Any], snapshot: dict[str, Any], ctx: PlatformContext,
                  days: int) -> tuple[list[KpiItem], int, int, float | None, dict[str, int], int]:
    cur = snapshot.get("space_weather", {}).get("current", {}) or {}
    th = cfg.get("space_weather", {}).get("thresholds", {}) or {}
    events = _filter_events(cfg, snapshot, ctx, days)
    counts = {lvl: sum(1 for e in events if e.get("level") == lvl) for lvl in ("red", "orange", "yellow", "blue")}
    alert_n = sum(1 for e in events if e.get("level") != "blue")
    monitor_n = len(events) - alert_n
    debris_n = sum(1 for e in events
                   if str(e.get("secondary", {}).get("object_type") or "") in ("DEBRIS", "ROCKET BODY"))
    min_miss = min((float(e["miss_distance_km"]) for e in events), default=None)
    alert_sev: Severity = ("critical" if counts["red"] else "warning" if counts["orange"]
                           else "watch" if counts["yellow"] else "info")
    stats = _screening_stats(snapshot)
    epoch_meta = _primary_epoch_meta(snapshot)
    epoch_age = _round_num(epoch_meta.get("epoch_age_days_now"), 1) if epoch_meta else None
    kp = cur.get("kp")
    kpis = [
        KpiItem(key="alert_events", label=f"碰撞告警事件（≤{cfg.get('screening', {}).get('threshold_km', 5.0):g} km）",
                value=alert_n, unit="起", severity=alert_sev,
                hint=f"仅接近事件 · 严重{counts['red']}/警告{counts['orange']}/关注{counts['yellow']}"),
        KpiItem(key="monitor_events", label="监测事件（5–25 km）", value=monitor_n, unit="起", severity="info",
                hint=f"含残骸/火箭体 {debris_n} 起"),
        KpiItem(key="min_miss_distance", label="最小接近距离",
                value=round(min_miss, 3) if min_miss is not None else None, unit="km", severity="info"),
        _space_weather_alert_kpi(cfg, snapshot, ctx),
        KpiItem(key="shell_kept", label="壳层内筛查目标", value=stats.shell_kept, unit="个", severity="info",
                hint=f"含残骸/火箭体 {stats.shell_debris_like}"),
        KpiItem(key="primary_epoch_age", label="主星历元年龄", value=epoch_age, unit="天",
                severity="warning" if (epoch_meta and epoch_meta.get("epoch_stale")) else "info",
                hint="Space-Track/CelesTrak/本地 TLE"),
    ]
    return kpis, alert_n, monitor_n, min_miss, counts, debris_n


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
    kpis, alert_n, monitor_n, min_miss, counts, debris_n = _summary_kpis(cfg, snapshot, ctx, days)
    prefix = "示例数据：" if demo else ""
    has_alerts = alert_n > 0
    if has_alerts:
        headline = f"{prefix}未来{days}天接近告警{alert_n}起，最小距离{min_miss:.2f}km"
    else:
        headline = (f"{prefix}未来{days}天无≤{cfg.get('screening', {}).get('threshold_km', 5.0):g}km交会告警，"
                    f"监测{monitor_n}起")
        if min_miss is not None:
            headline += f"，最小{min_miss:.2f}km"
    if debris_n:
        headline = headline[:70] + f"，含残骸{debris_n}起"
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
        nearest = min(events, key=lambda e: float(e["miss_distance_km"]))
        findings.append(Finding(
            text=(f"{prefix}最小接近：{nearest['primary'].get('name')} 与 {nearest['secondary'].get('name')} "
                  f"相距 {float(nearest['miss_distance_km']):.3f} km（TCA {nearest['tca_utc']}）"),
            severity=_severity_for_level(cfg, nearest.get("level", "blue")),
            refs=[EntityRef(type="satellite", id=str(nearest["primary"]["norad"]))],
        ))
    if debris_n:
        debris_nearest = min((e for e in events if str(e.get("secondary", {}).get("object_type") or "")
                              in ("DEBRIS", "ROCKET BODY")), key=lambda e: float(e["miss_distance_km"]))
        findings.append(Finding(
            text=(f"{prefix}残骸/火箭体接近 {debris_n} 起，最近：{debris_nearest['secondary'].get('name')} "
                  f"（{float(debris_nearest['miss_distance_km']):.3f} km，TCA {debris_nearest['tca_utc']}）"),
            severity=_severity_for_level(cfg, debris_nearest.get("level", "blue")),
            refs=[EntityRef(type="satellite", id=str(debris_nearest["primary"]["norad"]))],
        ))
    if panel.indices:
        kp_i = panel.indices[0]
        f107_i = next((i for i in panel.indices if i.key == "f107"), None)
        findings.append(Finding(
            text=f"{prefix}空间天气：Kp={kp_i.value if kp_i.value is not None else '—'}，"
                 f"F10.7={f107_i.value if f107_i and f107_i.value is not None else '—'} sfu",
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
        Recommendation(text="主星为 MEO 轨道，大气阻力衰减可忽略；低轨衰减分析基于 LEO 样本星（含残骸编目 shell 筛查）。",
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


def _object_kind(s: dict[str, Any]) -> str | None:
    value = str(s.get("object_type") or "").upper()
    return _OBJECT_KIND_SHORT.get(value, value or None)


def _official_swpc_alerts(ctx: PlatformContext, cfg: dict[str, Any], demo: bool) -> list[dict[str, Any]]:
    """与告警中心同一口径：读取预警播报缓存中 NOAA SWPC 官方生效中的警报/预警/关注（去重最多 6 条）。"""
    if demo:
        return []
    cached_adv: dict[str, Any] = {}
    try:
        cached_adv = cw_advisories.load_cached(_result_dir(ctx) / "cache", ctx.now_utc, cfg.get("advisories", {}) or {})
    except Exception as exc:  # noqa: BLE001 - 缓存不可读不影响页面
        logger.warning("读取预警播报缓存失败：%s", type(exc).__name__)
        return []
    seen: set[tuple[Any, ...]] = set()
    picked: list[dict[str, Any]] = []
    for it in cached_adv.get("items", []) or []:
        if it.get("source_key") != "noaa_swpc":
            continue
        if not it.get("is_active") or it.get("severity") not in ("watch", "warning", "critical"):
            continue
        key = (it.get("category"), it.get("noaa_scale"), it.get("title"))
        if key in seen:
            continue
        seen.add(key)
        picked.append(it)
        if len(picked) >= 6:
            break
    return picked


def _space_weather_alert_kpi(cfg: dict[str, Any], snapshot: dict[str, Any], ctx: PlatformContext) -> KpiItem:
    demo = bool(snapshot.get("demo_mode"))
    picked = _official_swpc_alerts(ctx, cfg, demo)
    c = {s: sum(1 for it in picked if it.get("severity") == s) for s in ("critical", "warning", "watch")}
    sev: Severity = ("critical" if c["critical"] else "warning" if c["warning"]
                     else "watch" if c["watch"] else "info")
    hint = ("示例数据" if demo else
            f"官方 SWPC · 警告{c['warning']}/关注{c['watch']}/严重{c['critical']}" if picked else
            "官方 SWPC 当前无生效中预警")
    return KpiItem(key="space_weather_alerts", label="空间天气预警（官方生效中）", value=len(picked),
                   unit="起", severity=sev, hint=hint)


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
    events = _filter_events(cfg, snapshot, ctx, days)
    brief_txt = "（示例数据）" if demo else ""
    monitor_by_primary: dict[str, list[dict[str, Any]]] = {}
    for e in events:
        p, s = e["primary"], e["secondary"]
        sat_id = str(p["norad"])
        tca = _as_utc(e.get("tca_utc"), start)
        valid_from = start
        valid_to = max(tca + timedelta(hours=1), start + timedelta(hours=1))
        if e.get("level") == "blue":
            monitor_by_primary.setdefault(sat_id, []).append(e)
            continue
        sev = _severity_for_level(cfg, e.get("level", "blue"))
        kind = _object_kind(s)
        kind_txt = f"[{kind}] " if kind else ""
        rtn = e.get("components_rtn_km") or {}
        metrics: dict[str, float] = {
            "miss_distance_km": float(e["miss_distance_km"]),
            "relative_speed_km_s": float(e.get("relative_speed_kms", 0.0)),
            "threshold_km": float(e.get("threshold_km", 5.0)),
        }
        pc = e.get("pc_demo_foster_2d")
        if isinstance(pc, (int, float)) and math.isfinite(float(pc)):
            metrics["pc_demo"] = float(pc)
        for key in ("radial", "in_track", "cross_track"):
            if isinstance(rtn.get(key), (int, float)) and math.isfinite(float(rtn[key])):
                metrics[f"rtn_{key}_km"] = float(rtn[key])
        desc = (f"预计最小距离 {float(e['miss_distance_km']):.3f} km（阈值 {float(e.get('threshold_km', 5.0)):g} km），"
                f"相对速度 {float(e.get('relative_speed_kms', 0.0)):.3f} km/s，TCA {e.get('tca_utc')}"
                + (f"；RTN 分量 径向 {float(rtn.get('radial', 0.0)):.2f} / 沿迹 {float(rtn.get('in_track', 0.0)):.2f} / "
                   f"法向 {float(rtn.get('cross_track', 0.0)):.2f} km" if rtn else "")
                + f"；次星类型 {kind or '—'}，历元年龄 {float(e.get('secondary_epoch_age_days', 0.0)):.1f} 天。"
                + "基于公开 TLE/SGP4 距离初筛，非碰撞概率预警。")
        alerts.append(Alert(
            id=f"orbit:conjunction:{e['event_id']}", module_id=MODULE_ID, severity=sev,
            title=f"{e.get('level_label', e.get('level'))}：{kind_txt}{p.get('name')} 接近 {s.get('name')}{brief_txt}"[:120],
            description=desc,
            raised_at_utc=as_of, valid_from_utc=valid_from, valid_to_utc=valid_to,
            entities=[EntityRef(type="satellite", id=sat_id),
                      EntityRef(type="other", id=str(s["norad"]))],
            metrics=metrics, sources=sources,
            deep_link=(f"/m/orbit?satellite_id={sat_id}&start_utc={to_utc_z(start)}"
                       f"&end_utc={to_utc_z(end)}&event_id={e['event_id']}"),
        ))
    # 监测级（蓝）按主星汇总为单条提示，避免告警中心被大量 info 淹没
    for sat_id, evs in monitor_by_primary.items():
        nearest = min(evs, key=lambda x: float(x["miss_distance_km"]))
        s = nearest["secondary"]
        debris_n = sum(1 for x in evs if str(x.get("secondary", {}).get("object_type") or "")
                       in ("DEBRIS", "ROCKET BODY"))
        alerts.append(Alert(
            id=f"orbit:monitoring:{sat_id}", module_id=MODULE_ID, severity="info",
            title=f"监测：未来{days}天 {len(evs)} 起接近事件（最近 {float(nearest['miss_distance_km']):.2f} km）{brief_txt}"[:120],
            description=(f"主星 {nearest['primary'].get('name')} 在未来 {days} 天有 {len(evs)} 起 5–25 km 监测级接近事件"
                         f"（其中残骸/火箭体 {debris_n} 起）；最近为 {s.get('name')}（NORAD {s['norad']}），"
                         f"最小距离 {float(nearest['miss_distance_km']):.3f} km，TCA {nearest.get('tca_utc')}。"
                         "基于公开 TLE/SGP4 距离初筛。"),
            raised_at_utc=as_of, valid_from_utc=start, valid_to_utc=end,
            entities=[EntityRef(type="satellite", id=sat_id), EntityRef(type="other", id=str(s["norad"]))],
            metrics={"events": len(evs), "debris_events": debris_n,
                     "min_miss_distance_km": float(nearest["miss_distance_km"]),
                     "watch_radius_km": float(cfg.get("screening", {}).get("watch_radius_km", 25.0))},
            sources=sources,
            deep_link=(f"/m/orbit/conjunctions?satellite_id={sat_id}&start_utc={to_utc_z(start)}"
                       f"&end_utc={to_utc_z(end)}"),
        ))
    # 主星星历陈旧告警（> epoch_stale_days）
    pred = (snapshot.get("screening", {}) or {}).get("primary_prediction", {}) or {}
    for meta in pred.get("satellites", []) or []:
        if meta.get("epoch_stale"):
            sat_id = str(meta.get("norad"))
            age = float(meta.get("epoch_age_days_now") or 0.0)
            alerts.append(Alert(
                id=f"orbit:ephemeris-stale:{sat_id}", module_id=MODULE_ID, severity="watch",
                title=f"星历陈旧：{meta.get('name')} GP 历元已 {age:.1f} 天{brief_txt}"[:120],
                description=(f"主星 {meta.get('name')}（NORAD {sat_id}）当前 GP 历元 {meta.get('epoch_utc')}，"
                             f"距筛选时刻 {age:.1f} 天（阈值 {cfg.get('screening', {}).get('epoch_stale_days', 7)} 天），"
                             "接近预报误差增大，请检查 Space-Track/CelesTrak 更新。"),
                raised_at_utc=as_of, valid_from_utc=start, valid_to_utc=end,
                entities=[EntityRef(type="satellite", id=sat_id)],
                metrics={"epoch_age_days": age}, sources=sources,
                deep_link=f"/m/orbit?satellite_id={sat_id}&start_utc={to_utc_z(start)}&end_utc={to_utc_z(end)}",
            ))
    # 空间天气告警：只收录 NOAA SWPC 官方生效中的警报/预警/关注（与总览 KPI 同一口径、只读磁盘缓存）
    demo_tag = "（示例数据）" if demo else ""
    picked_adv = _official_swpc_alerts(ctx, cfg, demo)
    for it in picked_adv:
        issued = it.get("issued_at_utc")
        valid_to = it.get("valid_to_utc")
        if not isinstance(valid_to, datetime):
            valid_to = _as_utc(valid_to, start) if valid_to else None
        if valid_to is None or valid_to <= start:
            valid_to = start + timedelta(hours=6)
        valid_from = issued if isinstance(issued, datetime) and issued <= start else start
        scale_txt = str(it.get("noaa_scale") or "")
        metrics: dict[str, float] = {}
        if len(scale_txt) == 2 and scale_txt[1].isdigit():
            metrics["noaa_scale_level"] = float(int(scale_txt[1]))
        desc = str(it.get("summary") or "")[:300]
        if it.get("orbit_impact"):
            desc = ((desc + " " if desc else "") + "【系统整理的影响提示】" + str(it["orbit_impact"]))
        alerts.append(Alert(
            id=f"orbit:advisory:{it['id']}", module_id=MODULE_ID, severity=it["severity"],
            title=f"{it['category_label']}：{it.get('action_label') or '通报'} {it['title']}{demo_tag}"[:120],
            description=desc or "空间天气预警通报",
            raised_at_utc=as_of, valid_from_utc=valid_from, valid_to_utc=valid_to,
            entities=[EntityRef(type="other", id="space-weather")],
            metrics=metrics, sources=sources, deep_link="/m/orbit/advisories",
        ))

    return alerts
