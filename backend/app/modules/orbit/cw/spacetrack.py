"""Space-Track GP 适配器：单星最新 GP、MEO 壳层全编目（含残骸/火箭体）、历史 gp_history。

登录使用表单 POST ``/ajaxauth/login``（identity/password），复用会话 Cookie；
凭据只从配置（.env 的 SPACETRACK_USER / SPACETRACK_PASSWORD）传入，不写日志。
返回字段与 CelesTrak GP JSON 一致（OMM 大写字段），可直接交给 propagate.omm_to_satrec。
"""
from __future__ import annotations

import threading
import time
from typing import Any

import httpx

from .util import UA, UpstreamError, UpstreamTimeout

BASE_URL = "https://www.space-track.org"
LOGIN_URL = f"{BASE_URL}/ajaxauth/login"
GP_CATNR_URL = BASE_URL + "/basicspacedata/query/class/gp/NORAD_CAT_ID/{norad}/format/json"
GP_SHELL_URL = (BASE_URL + "/basicspacedata/query/class/gp/MEAN_MOTION/{mm_min}--{mm_max}"
                "/orderby/NORAD_CAT_ID/format/json")
# 按近地点/远地点包络筛选：覆盖所有可能穿越目标高度带的目标（含 GTO/HEO/高偏心碎片等）
GP_ENVELOPE_URL = (BASE_URL + "/basicspacedata/query/class/gp/PERIAPSIS/0--{peri_max}"
                   "/APOAPSIS/{apo_min}--{apo_max}/orderby/NORAD_CAT_ID/format/json")
GP_HISTORY_URL = (BASE_URL + "/basicspacedata/query/class/gp_history/NORAD_CAT_ID/{norad}"
                  "/EPOCH/{start}--{end}/orderby/EPOCH%20asc/format/json")
SESSION_TTL_S = 1500.0

# 只保留计算与展示需要的 OMM 字段（去掉 TLE_LINE* / COMMENT 等大字段，缓存与快照更小）
OMM_KEEP_KEYS = (
    "OBJECT_NAME", "OBJECT_ID", "OBJECT_TYPE", "EPOCH", "NORAD_CAT_ID", "EPHEMERIS_TYPE",
    "CLASSIFICATION_TYPE", "ELEMENT_SET_NO", "REV_AT_EPOCH", "MEAN_MOTION", "ECCENTRICITY",
    "INCLINATION", "RA_OF_ASC_NODE", "ARG_OF_PERICENTER", "MEAN_ANOMALY", "BSTAR",
    "MEAN_MOTION_DOT", "MEAN_MOTION_DDOT", "SEMIMAJOR_AXIS", "PERIOD", "APOAPSIS", "PERIAPSIS",
    "RCS_SIZE", "COUNTRY_CODE", "LAUNCH_DATE", "DECAY_DATE", "CREATION_DATE",
)

_lock = threading.Lock()
_session: dict[str, Any] | None = None  # {"key": (user, password), "client": httpx.Client, "created": monotonic}


def _slim(rec: dict) -> dict:
    return {k: rec[k] for k in OMM_KEEP_KEYS if k in rec}


def _close_session_locked() -> None:
    global _session
    if _session is not None:
        try:
            _session["client"].close()
        except Exception:  # noqa: BLE001 - 关闭失败忽略
            pass
    _session = None


def reset_session() -> None:
    """测试/切换账号用：清空缓存会话。"""
    with _lock:
        _close_session_locked()


def _login(client: httpx.Client, user: str, password: str, timeout: float) -> None:
    try:
        resp = client.post(
            LOGIN_URL,
            data={"identity": user, "password": password},
            headers={"User-Agent": UA},
            timeout=timeout,
        )
    except httpx.TimeoutException as exc:
        raise UpstreamTimeout(f"Space-Track 登录超时（{timeout:g}s）") from exc
    except httpx.HTTPError as exc:
        raise UpstreamError("Space-Track 连接失败") from exc
    body = (resp.text or "")[:300].lower()
    if resp.status_code != 200 or not client.cookies or "failed" in body or "invalid" in body:
        raise UpstreamError("Space-Track 登录失败，请检查 SPACETRACK_USER / SPACETRACK_PASSWORD")


def _ensure_client(user: str, password: str, timeout: float) -> httpx.Client:
    global _session
    with _lock:
        sess = _session
        if (
            sess is not None
            and sess["key"] == (user, password)
            and (time.monotonic() - sess["created"]) < SESSION_TTL_S
        ):
            return sess["client"]
        _close_session_locked()
        client = httpx.Client(timeout=timeout, follow_redirects=True, trust_env=False)
        try:
            _login(client, user, password, timeout)
        except Exception:
            client.close()
            raise
        _session = {"key": (user, password), "client": client, "created": time.monotonic()}
        return client


def _drop_client(client: httpx.Client) -> None:
    with _lock:
        if _session is not None and _session["client"] is client:
            _close_session_locked()


def _get_json(url: str, *, user: str, password: str, timeout: float, what: str) -> Any:
    """带 401/403 重登录一次与 429 识别的 Space-Track GET（JSON）。"""
    for attempt in range(2):
        client = _ensure_client(user, password, timeout)
        try:
            resp = client.get(url, headers={"User-Agent": UA}, timeout=timeout)
        except httpx.TimeoutException as exc:
            raise UpstreamTimeout(f"Space-Track {what}超时（{timeout:g}s）") from exc
        except httpx.HTTPError as exc:
            raise UpstreamError(f"Space-Track {what}请求失败") from exc
        if resp.status_code in (401, 403) and attempt == 0:
            _drop_client(client)
            continue
        if resp.status_code == 429:
            raise UpstreamError("Space-Track 请求限流（429）")
        if resp.status_code != 200:
            raise UpstreamError(f"Space-Track {what}返回 HTTP {resp.status_code}")
        try:
            return resp.json()
        except ValueError as exc:
            raise UpstreamError(f"Space-Track {what}返回非 JSON") from exc
    raise UpstreamError("Space-Track 认证失败")


def fetch_gp_catnr(norad: int, *, user: str, password: str, timeout: float = 30.0) -> dict:
    """查询单星最新 GP（OMM 字段）；401/403 时重建会话重试 1 次。"""
    url = GP_CATNR_URL.format(norad=int(norad))
    data = _get_json(url, user=user, password=password, timeout=timeout, what="GP")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise UpstreamError(f"Space-Track CATNR={norad} 无 GP 数据")
    return _slim(data[0])


def fetch_gp_envelope(periapsis_max_km: float, apoapsis_min_km: float, *,
                      apoapsis_max_km: float = 500000.0,
                      user: str, password: str, timeout: float = 120.0) -> list[dict]:
    """按近地点≤periapsis_max 且远地点≥apoapsis_min 查询全编目 GP（全目标类型）。

    比 MEAN_MOTION 区间更完整：高偏心 GTO/HEO/大椭圆目标即使平均运动不在 MEO 区间，
    只要其轨道穿过目标高度带（近地点/远地点包络重叠）就会被纳入。
    """
    url = GP_ENVELOPE_URL.format(
        peri_max=int(round(periapsis_max_km)), apo_min=int(round(apoapsis_min_km)),
        apo_max=int(round(apoapsis_max_km)),
    )
    data = _get_json(url, user=user, password=password, timeout=timeout, what="GP 包络编目")
    if not isinstance(data, list):
        raise UpstreamError("Space-Track 包络编目返回非列表")
    return [_slim(x) for x in data if isinstance(x, dict)]


def fetch_gp_shell(mm_min: float, mm_max: float, *, user: str, password: str,
                   timeout: float = 90.0) -> list[dict]:
    """按平均运动区间查询全编目 GP（含 PAYLOAD / DEBRIS / ROCKET BODY 等）。

    对 MEO 主星（约 2.0 rev/day）用 1.85–2.15 rev/day 即覆盖约 1.8–2.3 万 km 高度带；
    gp 类没有 PERIGEE 谓词，MEAN_MOTION 是稳定的高度带过滤器。
    """
    url = GP_SHELL_URL.format(mm_min=float(mm_min), mm_max=float(mm_max))
    data = _get_json(url, user=user, password=password, timeout=timeout, what="GP 壳层编目")
    if not isinstance(data, list):
        raise UpstreamError("Space-Track 壳层编目返回非列表")
    return [_slim(x) for x in data if isinstance(x, dict)]


def fetch_gp_history(norad: int, start_date: str, end_date: str, *, user: str, password: str,
                     timeout: float = 120.0) -> list[dict]:
    """历史 GP（gp_history 类），按历元升序；start/end 为 YYYY-MM-DD。"""
    url = GP_HISTORY_URL.format(norad=int(norad), start=start_date, end=end_date)
    data = _get_json(url, user=user, password=password, timeout=timeout, what="gp_history")
    if not isinstance(data, list):
        raise UpstreamError("Space-Track gp_history 返回非列表")
    return [_slim(x) for x in data if isinstance(x, dict)]
