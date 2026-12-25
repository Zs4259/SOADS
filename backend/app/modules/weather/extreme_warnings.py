"""极端天气预警：抓取中央气象台 NMC 预警信号公开列表，按配置的地区与类型白名单筛选显示。

数据来源（与 ENV Gateway / ORBITAL 环境页同源）：http://www.nmc.cn/rest/findAlarm
只输出配置中“关注地区”且属于极端天气类型白名单的生效预警；其余地区/类型不展示。
真实模式带内存 + 磁盘缓存与失败降级；演示模式使用确定性示例数据（标注示例数据）。
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from app.contracts.common import KpiItem, Severity, SourceRef
from app.core.artifacts import artifact_store
from app.core.errors import AppError
from app.core.module import PlatformContext
from app.core.timeutil import to_utc_z

from . import schemas

logger = logging.getLogger("soads.weather")

UA = "soads-weather/0.1 (satellite operations prototype)"
_CST = timezone(timedelta(hours=8))
_TITLE_RE = re.compile(
    r"^(?P<issuer>.+?气象台)发布(?P<atype>.+?)(?P<color>红色|橙色|黄色|蓝色)预警(?:信号)?$"
)
_TITLE_FALLBACK_RE = re.compile(
    r"^(?P<issuer>.+?)发布(?P<atype>.+?)(?P<color>红色|橙色|黄色|蓝色)预警(?:信号)?$"
)
_COLOR_SEVERITY: dict[str, Severity] = {
    "红色": "critical", "橙色": "warning", "黄色": "watch", "蓝色": "info",
}
_SEVERITY_RANK: dict[str, int] = {"critical": 0, "warning": 1, "watch": 2, "info": 3}

_LOCK = threading.Lock()
_MEM_CACHE: dict[str, tuple[float, float, list[dict[str, Any]]]] = {}  # data_dir -> (monotonic, fetched_epoch, raw)


def _section(cfg: dict[str, Any]) -> dict[str, Any]:
    sec = cfg.get("extreme_warnings", {}) if isinstance(cfg, dict) else {}
    return sec if isinstance(sec, dict) else {}


def _cache_path(ctx: PlatformContext) -> Path:
    return Path(ctx.config.data_dir) / "weather" / "extreme_warnings_cache.json"


def _load_disk(ctx: PlatformContext) -> tuple[float, list[dict[str, Any]]] | None:
    path = _cache_path(ctx)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        items = payload.get("items")
        fetched = float(payload.get("fetched_at") or path.stat().st_mtime)
        if isinstance(items, list):
            return fetched, items
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        pass
    return None


def _save_disk(ctx: PlatformContext, fetched_at: float, items: list[dict[str, Any]]) -> None:
    try:
        path = _cache_path(ctx)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"fetched_at": fetched_at, "items": items}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception as exc:  # noqa: BLE001 - 缓存写失败不影响响应
        logger.warning("极端天气预警缓存写入失败：%s", type(exc).__name__)


def _parse_issue(value: Any) -> datetime | None:
    if not value:
        return None
    s = str(value).strip()
    for fmt in ("%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=_CST).astimezone(timezone.utc)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _parse_title(title: str) -> tuple[str, str, str] | None:
    m = _TITLE_RE.match(title) or _TITLE_FALLBACK_RE.match(title)
    if not m:
        return None
    return m.group("issuer").strip(), m.group("atype").strip(), m.group("color")


def parse_nmc_record(rec: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any] | None:
    """把 NMC 一条预警解析为统一结构（未做地区/类型过滤）；无法解析返回 None。"""
    if not isinstance(rec, dict):
        return None
    title = str(rec.get("title") or "").strip()
    parsed = _parse_title(title)
    issued_dt = _parse_issue(rec.get("issuetime"))
    if not parsed or issued_dt is None:
        return None
    issuer, alert_type, color = parsed
    sec = _section(cfg)
    public_base = str(sec.get("public_base_url") or "http://www.nmc.cn").rstrip("/")
    url = str(rec.get("url") or "").strip()
    source_url = f"{public_base}{url}" if url.startswith("/") else (url or None)
    region = re.sub(r"气象台$", "", issuer)
    return {
        "id": str(rec.get("alertid") or f"{issuer}:{rec.get('issuetime')}:{alert_type}"),
        "title": title,
        "alert_type": alert_type,
        "color": color,
        "severity": _COLOR_SEVERITY.get(color, "info"),
        "issued_at_utc": issued_dt,
        "issued_local": str(rec.get("issuetime") or "") or None,
        "issuer": issuer,
        "region": region,
        "source_name": str(sec.get("source_name") or "中央气象台 NMC"),
        "source_url": source_url,
    }


def _match_region(title: str, issuer: str, regions: list[dict[str, Any]]) -> dict[str, Any] | None:
    text = f"{issuer} {title}"
    for reg in regions:
        aliases = reg.get("aliases") or [reg.get("name")]
        for alias in aliases:
            if alias and str(alias) in text:
                return reg
    return None


def filter_items(raw: list[dict[str, Any]], cfg: dict[str, Any]) -> tuple[list[dict[str, Any]], int, dict[str, int]]:
    """返回 (筛选后预警, 被过滤数量, 各关注地区命中数量)。"""
    sec = _section(cfg)
    regions = [r for r in (sec.get("regions") or []) if isinstance(r, dict)]
    allowed_types = {str(t).strip() for t in (sec.get("types") or []) if str(t).strip()}
    matched: list[dict[str, Any]] = []
    region_counts: dict[str, int] = {str(r.get("key") or r.get("name")): 0 for r in regions}
    excluded = 0
    for rec in raw:
        item = parse_nmc_record(rec, cfg)
        if item is None:
            excluded += 1
            continue
        if allowed_types and item["alert_type"] not in allowed_types:
            excluded += 1
            continue
        reg = _match_region(item["title"], item["issuer"], regions)
        if reg is None:
            excluded += 1
            continue
        key = str(reg.get("key") or reg.get("name"))
        item["matched_region_key"] = key
        item["matched_region_name"] = str(reg.get("name") or key)
        item["station_id"] = reg.get("station_id")
        region_counts[key] = region_counts.get(key, 0) + 1
        matched.append(item)
    matched.sort(key=lambda it: (_SEVERITY_RANK.get(it["severity"], 9),
                                 -it["issued_at_utc"].timestamp(), it["id"]))
    return matched, excluded, region_counts


def fetch_nmc_raw(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """抓取 NMC 当前生效预警列表（分页，只保留字段 id/时间/URL/标题）。"""
    sec = _section(cfg)
    api_url = str(sec.get("api_url") or "http://www.nmc.cn/rest/findAlarm")
    timeout = float(sec.get("timeout_s", 15.0))
    page_size = max(1, min(1000, int(sec.get("page_size", 1000))))
    max_pages = max(1, min(10, int(sec.get("max_pages", 3))))
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    total: int | None = None
    headers = {"User-Agent": UA, "Accept": "application/json"}
    with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers, trust_env=False) as client:
        for page in range(1, max_pages + 1):
            resp = client.get(api_url, params={"pageNo": page, "pageSize": page_size})
            resp.raise_for_status()
            payload = resp.json()
            page_data = ((payload.get("data") or {}).get("page") or {}) if isinstance(payload, dict) else {}
            records = page_data.get("list") or []
            if total is None:
                try:
                    total = int(page_data.get("count") or len(records))
                except (TypeError, ValueError):
                    total = len(records)
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                aid = str(rec.get("alertid") or "")
                if aid and aid in seen:
                    continue
                if aid:
                    seen.add(aid)
                out.append({
                    "alertid": rec.get("alertid"),
                    "issuetime": rec.get("issuetime"),
                    "url": rec.get("url"),
                    "title": rec.get("title"),
                })
            if not records or len(records) < page_size or len(out) >= total:
                break
    return out


def _demo_raw(now: datetime, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    def local(hours_ago: float) -> str:
        dt = (now - timedelta(hours=hours_ago)).astimezone(_CST)
        return dt.strftime("%Y/%m/%d %H:%M")

    return [
        {"alertid": "demo-hn-typhoon", "issuetime": local(1), "url": "",
         "title": "海南省气象台发布台风橙色预警信号"},
        {"alertid": "demo-sh-rain", "issuetime": local(2), "url": "",
         "title": "上海市浦东新区气象台发布暴雨黄色预警信号"},
        {"alertid": "demo-jms-snow", "issuetime": local(4), "url": "",
         "title": "黑龙江省佳木斯市气象台发布暴雪蓝色预警信号"},
        {"alertid": "demo-ksh-wind", "issuetime": local(5), "url": "",
         "title": "新疆维吾尔自治区喀什地区气象台发布大风黄色预警信号"},
        # 不在关注地区/白名单内：演示过滤效果（不会显示）
        {"alertid": "demo-other-rain", "issuetime": local(1), "url": "",
         "title": "广东省广州市气象台发布暴雨红色预警信号"},
        {"alertid": "demo-other-geology", "issuetime": local(6), "url": "",
         "title": "四川省雅安市气象台发布地质灾害黄色预警信号"},
    ]


def _kpis(items: list[dict[str, Any]], source_total: int, excluded: int,
          regions: list[dict[str, Any]], region_counts: dict[str, int],
          types: list[str], demo: bool) -> list[KpiItem]:
    counts = {s: sum(1 for it in items if it["severity"] == s) for s in ("critical", "warning", "watch", "info")}
    max_sev: Severity = ("critical" if counts["critical"] else "warning" if counts["warning"]
                         else "watch" if counts["watch"] else "info")
    hit_regions = sum(1 for r in regions if region_counts.get(str(r.get("key") or r.get("name")), 0) > 0)
    high = counts["critical"] + counts["warning"]
    return [
        KpiItem(key="extreme_warnings", label="关注地区生效预警", value=len(items), unit="条",
                severity=max_sev if items else "info",
                hint=(f"来源共 {source_total} 条 · 已隐藏 {excluded} 条不相关" if not demo else "示例数据")),
        KpiItem(key="extreme_high", label="警告及以上（红/橙）", value=high, unit="条",
                severity="critical" if counts["critical"] else ("warning" if counts["warning"] else "info"),
                hint=f"红色 {counts['critical']} / 橙色 {counts['warning']}"),
        KpiItem(key="extreme_watch", label="关注级（黄色）", value=counts["watch"], unit="条",
                severity="watch" if counts["watch"] else "info",
                hint=f"提示级（蓝色）{counts['info']} 条"),
        KpiItem(key="extreme_regions", label="命中关注地区", value=f"{hit_regions}/{len(regions)}", unit="个",
                severity="info",
                hint=" / ".join(str(r.get("name") or r.get("key")) for r in regions)[:60]),
    ]


def _build_response(ctx: PlatformContext, cfg: dict[str, Any], raw: list[dict[str, Any]],
                    fetched_at: datetime, stale: bool, stale_note: str | None = None) -> schemas.ExtremeWarningsResponse:
    sec = _section(cfg)
    demo = bool(ctx.demo_mode)
    regions_cfg = [r for r in (sec.get("regions") or []) if isinstance(r, dict)]
    types = [str(t) for t in (sec.get("types") or []) if str(t).strip()]
    items, excluded, region_counts = filter_items(raw, cfg)
    public_items = [schemas.ExtremeWeatherWarning(**it) for it in items]
    counts = {s: sum(1 for it in public_items if it.severity == s) for s in ("critical", "warning", "watch", "info")}
    region_models = [
        schemas.ExtremeRegion(key=str(r.get("key") or r.get("name")), name=str(r.get("name") or r.get("key")),
                              station_id=r.get("station_id"),
                              match_count=region_counts.get(str(r.get("key") or r.get("name")), 0))
        for r in regions_cfg
    ]
    kpis = _kpis(items, len(raw), excluded, regions_cfg, region_counts, types, demo)
    sources = ([SourceRef(name="示例数据", updated_at_utc=fetched_at, stale=False)] if demo else
               [SourceRef(name=str(sec.get("source_name") or "中央气象台 NMC") + " 预警信号公开列表",
                          updated_at_utc=fetched_at, stale=stale)])
    notes = ("示例数据：演示模式使用确定性极端天气预警示例，非实时预报；仅显示配置的关注地区与类型白名单。"
             if demo else
             (f"仅显示配置的关注地区（{'、'.join(str(r.get('name')) for r in regions_cfg)}）与极端天气类型白名单；"
              f"其余不相关预警不展示。来源共 {len(raw)} 条，命中 {len(items)} 条，隐藏 {excluded} 条。"))
    if stale_note:
        notes = f"{notes}；{stale_note}"
    return schemas.ExtremeWarningsResponse(
        generated_at_utc=ctx.now_utc, as_of_utc=fetched_at, demo_mode=demo, stale=stale,
        degraded=stale, items=public_items, total=len(public_items), source_total=len(raw),
        excluded_count=excluded, critical_count=counts["critical"], warning_count=counts["warning"],
        watch_count=counts["watch"], info_count=counts["info"],
        kpis=kpis, regions=region_models, types=types, sources=sources, notes=notes,
    )




def _artifact_data(resp: schemas.ExtremeWarningsResponse) -> dict[str, Any] | None:
    """紧凑产物数据（≤2048 字符）：含预聚合的地区/类型计数与全部命中条目，便于小模型稳定引用而不自行重数。"""
    latest_by_region: dict[str, datetime] = {}
    by_type_region: dict[str, dict[str, int]] = {}
    for it in resp.items:
        prev = latest_by_region.get(it.matched_region_name)
        if prev is None or it.issued_at_utc > prev:
            latest_by_region[it.matched_region_name] = it.issued_at_utc
        bucket = by_type_region.setdefault(it.matched_region_name, {})
        bucket[it.alert_type] = bucket.get(it.alert_type, 0) + 1
    regions = [
        {
            "name": r.name, "match_count": r.match_count,
            "by_type": by_type_region.get(r.name, {}),
            "latest_issued_at_utc": (
                to_utc_z(latest_by_region[r.name]) if r.name in latest_by_region else None
            ),
        }
        for r in resp.regions
    ]
    region_parts = []
    for r in regions:
        if r["match_count"]:
            detail = "、".join(f"{k}{v}条" for k, v in r["by_type"].items())
            region_parts.append(f"{r['name']}{r['match_count']}条（{detail}）")
        else:
            region_parts.append(f"{r['name']}0条")
    overview = (
        "关注地区生效极端天气预警共%d条（来源共%d条，已隐藏%d条不相关）：%s；均为中央气象台 NMC 官方预警，"
        "仅保留关注地区与极端类型白名单。" % (resp.total, resp.source_total, resp.excluded_count, "；".join(region_parts))
    )
    base: dict[str, Any] = {
        "demo_mode": resp.demo_mode,
        "overview": overview,
        "total": resp.total,
        "source_total": resp.source_total,
        "excluded_count": resp.excluded_count,
        "counts": {
            "critical": resp.critical_count, "warning": resp.warning_count,
            "watch": resp.watch_count, "info": resp.info_count,
        },
        "regions": regions,
    }
    items = [
        {
            "region": it.matched_region_name, "type": it.alert_type, "severity": it.severity,
            "issuer": it.issuer or it.region or it.title,
        }
        for it in resp.items
    ]
    for n in range(len(items), -1, -1):
        data = {**base, "items": items[:n]}
        if n < len(items):
            data["items_shown"] = n
            data["items_total"] = len(items)
        blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        if len(blob) <= 1980:
            return data
    return None


def write_artifact(ctx: PlatformContext, cfg: dict[str, Any],
                   response: schemas.ExtremeWarningsResponse | None = None) -> None:
    """写 weather/extreme_warnings 产物（供 AI 助手/首页索引读取）；response=None 时从磁盘缓存重建，不访问网络。"""
    try:
        if response is None:
            if ctx.demo_mode:
                raw = _demo_raw(ctx.now_utc, cfg)
                response = _build_response(ctx, cfg, raw, ctx.now_utc, stale=False)
            else:
                disk = _load_disk(ctx)
                if disk is None:
                    return
                fetched = datetime.fromtimestamp(disk[0], timezone.utc)
                response = _build_response(ctx, cfg, disk[1], fetched, stale=False)
        data = _artifact_data(response)
        if data is None:
            return
        summary = (f"关注地区生效极端天气预警 {response.total} 条（来源共 {response.source_total} 条，"
                   f"隐藏 {response.excluded_count} 条）；" +
                   "、".join(f"{r.name}{r.match_count}条" for r in response.regions))
        artifact_store.write("weather", "extreme_warnings", {
            "title": "极端天气预警（中央气象台 NMC，按关注地区与极端类型过滤）" + ("（示例）" if response.demo_mode else ""),
            "as_of_utc": response.as_of_utc,
            "summary": summary[:160],
            "data": data,
            "sources": response.sources,
        })
    except Exception as exc:  # noqa: BLE001 - 写产物失败不影响接口
        logger.warning("写入 weather/extreme_warnings 产物失败：%s", type(exc).__name__)

def get_extreme_warnings(ctx: PlatformContext, cfg: dict[str, Any], force: bool = False) -> schemas.ExtremeWarningsResponse:
    sec = _section(cfg)
    if ctx.demo_mode:
        raw = _demo_raw(ctx.now_utc, cfg)
        resp = _build_response(ctx, cfg, raw, ctx.now_utc, stale=False)
        write_artifact(ctx, cfg, resp)
        return resp
    if not bool(sec.get("enabled", True)):
        raise AppError("MODULE_UNAVAILABLE", 503, "极端天气预警未启用", "配置中 extreme_warnings.enabled 为 false")
    ttl = float(sec.get("cache_ttl_s", 600))
    stale_after = float(sec.get("stale_after_s", 3600))
    now_epoch = time.time()
    key = str(Path(ctx.config.data_dir))
    with _LOCK:
        entry = _MEM_CACHE.get(key)
    fetched_epoch: float | None = None
    raw: list[dict[str, Any]] | None = None
    stale = False
    stale_note: str | None = None
    if not force and entry is not None and (time.monotonic() - entry[0]) <= ttl:
        fetched_epoch, raw = entry[1], entry[2]
    if raw is None and not force:
        disk = _load_disk(ctx)
        if disk is not None and (now_epoch - disk[0]) <= ttl:
            fetched_epoch, raw = disk
            with _LOCK:
                _MEM_CACHE[key] = (time.monotonic(), fetched_epoch, raw)
    if raw is None:
        try:
            raw = fetch_nmc_raw(cfg)
            fetched_epoch = now_epoch
            with _LOCK:
                _MEM_CACHE[key] = (time.monotonic(), fetched_epoch, raw)
            _save_disk(ctx, fetched_epoch, raw)
        except Exception as exc:  # noqa: BLE001 - 失败回退旧缓存
            fallback: tuple[float, list[dict[str, Any]]] | None = None
            with _LOCK:
                mem = _MEM_CACHE.get(key)
                if mem is not None:
                    fallback = (mem[1], mem[2])
            if fallback is None:
                fallback = _load_disk(ctx)
            if fallback is not None:
                fetched_epoch, raw = fallback
                stale = True
                stale_note = "上游暂不可达，当前显示上次抓取的缓存结果"
                logger.warning("极端天气预警上游失败，回退缓存：%s", type(exc).__name__)
            elif isinstance(exc, httpx.TimeoutException):
                raise AppError("UPSTREAM_TIMEOUT", 504, "上游数据源超时",
                               "中央气象台 NMC 预警列表请求超时，请稍后重试", retryable=True) from exc
            else:
                raise AppError("UPSTREAM_ERROR", 502, "上游数据源不可用",
                               "中央气象台 NMC 预警列表获取失败，请稍后重试", retryable=True) from exc
    assert raw is not None and fetched_epoch is not None
    fetched_dt = datetime.fromtimestamp(fetched_epoch, timezone.utc)
    if not stale and (now_epoch - fetched_epoch) > stale_after:
        stale = True
        stale_note = "数据抓取已超过陈旧阈值"
    resp = _build_response(ctx, cfg, raw, fetched_dt, stale=stale, stale_note=stale_note)
    write_artifact(ctx, cfg, resp)
    return resp
