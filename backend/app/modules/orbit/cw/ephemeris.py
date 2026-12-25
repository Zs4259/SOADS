"""星历获取：CelesTrak OMM/GP、历史 TLE 快照、TLE→OMM 转换。

上游调用采用 curl（CelesTrak 在本机对 Python TLS 客户端会重置握手），
缓存写入调用方传入的 cache_dir（SOADS 运行期 data_dir，不写源码目录）。
"""
from __future__ import annotations

import gzip
import json
import math
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import spacetrack
from .propagate import MU, RE, parse_epoch
from .util import UpstreamError, cache_fresh, curl_get, curl_request, iso_z

logger = logging.getLogger("soads.orbit")

CELESTRAK_GP = "https://celestrak.org/NORAD/elements/gp.php"
TLE_ARCHIVE = "https://raw.githubusercontent.com/Bill-Gray/tles/master/old_tles"


def tle_to_omm(l1: str, l2: str, name: str | None = None) -> dict:
    """两行 TLE → OMM/GP 字段字典（与 CelesTrak OMM 字段一致）。"""
    l1, l2 = l1.rstrip(), l2.rstrip()
    if not (l1.startswith("1 ") and l2.startswith("2 ")) or l1[2:7].strip() != l2[2:7].strip():
        raise ValueError("invalid TLE line pair")
    yy = int(l1[18:20])
    year = 2000 + yy if yy < 57 else 1900 + yy
    doy = float(l1[20:32])
    epoch = datetime(year, 1, 1, tzinfo=timezone.utc) + timedelta(days=doy - 1.0)
    return {
        "OBJECT_NAME": (name or "").strip() or f"NORAD {int(l1[2:7])}",
        "OBJECT_ID": l1[9:17].strip(),
        "EPOCH": epoch.isoformat(timespec="microseconds"),
        "NORAD_CAT_ID": int(l1[2:7]),
        "CLASSIFICATION_TYPE": l1[7] or "U",
        "ELEMENT_SET_NO": int(l1[64:68] or 0),
        "EPHEMERIS_TYPE": int(l1[62] or 0),
        "MEAN_MOTION": float(l2[52:63]),
        "ECCENTRICITY": float("0." + l2[26:33].strip().replace(" ", "0")),
        "INCLINATION": float(l2[8:16]),
        "RA_OF_ASC_NODE": float(l2[17:25]),
        "ARG_OF_PERICENTER": float(l2[34:42]),
        "MEAN_ANOMALY": float(l2[43:51]),
        "REV_AT_EPOCH": int(l2[63:68]),
        "BSTAR": float(l1[53] + "." + l1[54:59]) * (10.0 ** int(l1[59:61])),
        "MEAN_MOTION_DOT": float(l1[33:43]),
        "MEAN_MOTION_DDOT": float(l1[44] + "." + l1[45:50]) * (10.0 ** int(l1[50:52])),
    }


def load_tle_file(path: Path) -> dict:
    lines = [x.strip() for x in Path(path).read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    for i in range(len(lines) - 1):
        if lines[i].startswith("1 ") and lines[i + 1].startswith("2 "):
            name = lines[i - 1] if i > 0 and not lines[i - 1].startswith(("1 ", "2 ")) else None
            return tle_to_omm(lines[i], lines[i + 1], name)
    raise ValueError(f"未在 {path} 中找到有效两行 TLE")


def _read_catnr_cache(path: Path, cache_hours: float | None = None) -> dict | None:
    if cache_hours is not None and not cache_fresh(path, cache_hours):
        return None
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else None


def _write_catnr_cache(path: Path, data: list) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        logger.warning("写入 GP 缓存失败 file=%s error=%s", path.name, type(exc).__name__)


def _fetch_celestrak_catnr(norad: int, cache_dir: Path, cache_hours: float, timeout: int) -> dict:
    path = Path(cache_dir) / "celestrak" / f"catnr_{norad}.json"
    cached = _read_catnr_cache(path, cache_hours)
    if cached is not None:
        return cached
    try:
        r = curl_get(CELESTRAK_GP, params={"CATNR": str(norad), "FORMAT": "json"}, timeout=timeout)
        data = r.json()
        if not isinstance(data, list) or not data:
            raise UpstreamError(f"CelesTrak CATNR={norad} 无 GP 数据")
    except Exception:
        stale = _read_catnr_cache(path)
        if stale is not None:
            return stale
        raise
    _write_catnr_cache(path, data)
    return data[0]


def fetch_omm_catnr(
    norad: int,
    cache_dir: Path,
    cache_hours: float = 2.0,
    timeout: int = 40,
    spacetrack_creds: tuple[str, str] | None = None,
) -> dict:
    """单星 GP/OMM：配置了 Space-Track 凭据时优先走 Space-Track（独立缓存），失败回退 CelesTrak。"""
    if spacetrack_creds and spacetrack_creds[0] and spacetrack_creds[1]:
        st_path = Path(cache_dir) / "spacetrack" / f"catnr_{norad}.json"
        cached = _read_catnr_cache(st_path, cache_hours)
        if cached is not None:
            return cached
        try:
            record = spacetrack.fetch_gp_catnr(
                int(norad), user=spacetrack_creds[0], password=spacetrack_creds[1], timeout=timeout
            )
            _write_catnr_cache(st_path, [record])
            return record
        except Exception as exc:  # noqa: BLE001 - Space-Track 失败时回退 CelesTrak
            logger.warning(
                "Space-Track 查询失败，回退 CelesTrak CATNR=%s error=%s", norad, type(exc).__name__
            )
            stale_st = _read_catnr_cache(st_path)
            if stale_st is not None:
                return stale_st
    return _fetch_celestrak_catnr(norad, Path(cache_dir), cache_hours, timeout)


def fetch_latest_gp(
    norad: int,
    cache_dir: Path,
    *,
    cache_hours: float = 1.0,
    timeout: int = 40,
    spacetrack_creds: tuple[str, str] | None = None,
    tle_file: Path | None = None,
) -> tuple[dict, str]:
    """目标最新 GP：Space-Track 优先（缓存默认 1h，遵守 GP 类 1 次/小时限流）→ CelesTrak → 本地 TLE 文件。

    返回 (omm_record, source)，source ∈ {"space-track", "space-track-stale", "celestrak", "tle_file"}。
    """
    stale_st = None
    if spacetrack_creds and spacetrack_creds[0] and spacetrack_creds[1]:
        st_path = Path(cache_dir) / "spacetrack" / f"catnr_{norad}.json"
        cached = _read_catnr_cache(st_path, cache_hours)
        if cached is not None:
            return cached, "space-track"
        try:
            record = spacetrack.fetch_gp_catnr(
                int(norad), user=spacetrack_creds[0], password=spacetrack_creds[1], timeout=timeout
            )
            _write_catnr_cache(st_path, [record])
            return record, "space-track"
        except Exception as exc:  # noqa: BLE001 - Space-Track 失败时按 CelesTrak → 本地 TLE 回退
            logger.warning("Space-Track 最新 GP 获取失败 CATNR=%s error=%s", norad, type(exc).__name__)
            stale_st = _read_catnr_cache(st_path)
    try:
        return _fetch_celestrak_catnr(norad, Path(cache_dir), cache_hours, timeout), "celestrak"
    except Exception as exc:  # noqa: BLE001
        if tle_file is not None and Path(tle_file).is_file():
            return load_tle_file(Path(tle_file)), "tle_file"
        if stale_st is not None:
            return stale_st, "space-track-stale"
        raise exc


def fetch_gp_history_cached(
    norad: int,
    cache_dir: Path,
    start_date: str,
    end_date: str,
    cache_hours: float = 168.0,
    timeout: int = 120,
    spacetrack_creds: tuple[str, str] | None = None,
) -> tuple[list[dict], str]:
    """Space-Track gp_history（按星本地持久化，默认 7 天不重复拉取）；返回 (rows, status)。"""
    path = Path(cache_dir) / "spacetrack" / f"history_{int(norad)}.json"
    if cache_fresh(path, cache_hours):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return data, "cache"
        except (OSError, json.JSONDecodeError):
            pass
    if not (spacetrack_creds and spacetrack_creds[0] and spacetrack_creds[1]):
        stale = _read_list_cache(path)
        if stale:
            return stale, "stale_cache"
        raise UpstreamError("未配置 Space-Track 凭据")
    try:
        rows = spacetrack.fetch_gp_history(
            int(norad), start_date, end_date,
            user=spacetrack_creds[0], password=spacetrack_creds[1], timeout=timeout,
        )
        if not rows:
            raise UpstreamError(f"Space-Track gp_history CATNR={norad} 无数据")
        _write_catnr_cache(path, rows)
        return rows, "downloaded"
    except Exception as exc:
        logger.warning("Space-Track gp_history 失败 CATNR=%s error=%s", norad, type(exc).__name__)
        stale = _read_list_cache(path)
        if stale:
            return stale, "stale_cache"
        raise


def _read_list_cache(path: Path) -> list | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, list) and data else None
    except (OSError, json.JSONDecodeError):
        return None


def _shell_bounds(primaries: list[dict] | None, catalog_cfg: dict, shell_cfg: dict) -> tuple[int, int]:
    """由主星平均近/远地点 ± (壳层余量 + 安全余量) 动态计算 Space-Track 包络查询边界，取整到 100 km。"""
    margin = float(catalog_cfg.get("shell_margin_km", 80.0)) + float(shell_cfg.get("query_margin_km", 200.0))
    peris: list[float] = []
    apos: list[float] = []
    for o in primaries or []:
        try:
            me = pg.mean_elements(o)
            peris.append(float(me["perigee_alt_km"]))
            apos.append(float(me["apogee_alt_km"]))
        except Exception:  # noqa: BLE001
            continue
    if peris and apos:
        peri_max = math.ceil((max(apos) + margin) / 100.0) * 100
        apo_min = math.floor((min(peris) - margin) / 100.0) * 100
    else:
        peri_max = int(shell_cfg.get("periapsis_max_km", 20600))
        apo_min = int(shell_cfg.get("apoapsis_min_km", 19800))
    return max(0, int(apo_min)), int(peri_max)


def fetch_catalog_shell(cache_dir: Path, shell_cfg: dict,
                        spacetrack_creds: tuple[str, str] | None = None,
                        force: bool = False, primaries: list[dict] | None = None,
                        catalog_cfg: dict | None = None) -> tuple[list[dict], dict]:
    """Space-Track GP 包络编目：近地点≤主星远地点+余量 且 远地点≥主星近地点-余量（全目标类型），本地缓存。"""
    catalog_cfg = catalog_cfg or {}
    apo_min, peri_max = _shell_bounds(primaries, catalog_cfg, shell_cfg)
    cache_hours = float(shell_cfg.get("cache_hours", 12.0))
    if force:
        cache_hours = min(cache_hours, float(catalog_cfg.get("manual_refresh_shell_minutes", 15.0)) / 60.0)
    path = Path(cache_dir) / "spacetrack" / f"envelope_peri{peri_max}_apo{apo_min}.json"
    meta = {"group": "space-track-shell", "range": {"apoapsis_min_km": apo_min, "periapsis_max_km": peri_max}}
    if cache_fresh(path, cache_hours):
        data = _read_list_cache(path)
        if data:
            return data, {**meta, "status": "cache", "count": len(data)}
    if not (spacetrack_creds and spacetrack_creds[0] and spacetrack_creds[1]):
        return [], {**meta, "status": "disabled", "count": 0}
    try:
        rows = spacetrack.fetch_gp_envelope(
            peri_max, apo_min, user=spacetrack_creds[0], password=spacetrack_creds[1],
            timeout=float(shell_cfg.get("timeout_s", 120.0)),
        )
        _write_catnr_cache(path, rows)
        return rows, {**meta, "status": "downloaded", "count": len(rows)}
    except Exception as exc:  # noqa: BLE001 - 失败回退旧缓存
        logger.warning("Space-Track 包络编目获取失败：%s", type(exc).__name__)
        stale = _read_list_cache(path)
        if stale:
            return stale, {**meta, "status": "stale_cache", "count": len(stale),
                           "warning": type(exc).__name__}
        return [], {**meta, "status": "failed", "count": 0, "warning": type(exc).__name__}


def fetch_group(group: str, cache_dir: Path, cache_hours: float = 2.0) -> tuple[list[dict], dict]:
    path = Path(cache_dir) / "celestrak" / f"group_{group}.json"
    if cache_fresh(path, cache_hours):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return data, {"group": group, "status": "cache", "count": len(data)}
        except json.JSONDecodeError:
            pass
    try:
        r = curl_get(CELESTRAK_GP, params={"GROUP": group, "FORMAT": "json"}, timeout=60)
        data = r.json()
        if not isinstance(data, list):
            raise UpstreamError("CelesTrak 返回非列表 JSON")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data, {"group": group, "status": "downloaded", "count": len(data)}
    except Exception as exc:
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, list) and data:
                    return data, {"group": group, "status": "stale_cache",
                                  "count": len(data), "warning": str(exc)[:160]}
            except json.JSONDecodeError:
                pass
        return [], {"group": group, "status": "failed", "error": str(exc)[:200]}


def load_catalog(catalog_cfg: dict, cache_dir: Path,
                 spacetrack_creds: tuple[str, str] | None = None,
                 force: bool = False, primaries: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    """合并 CelesTrak 群组 + Space-Track 包络编目（含残骸/火箭体/高偏心目标）；同 NORAD 取较新 EPOCH。"""
    seen: dict[int, dict] = {}
    seen_epoch: dict[int, datetime] = {}
    statuses: list[dict] = []
    cache_hours = float(catalog_cfg.get("cache_hours", 2.0))
    if force:
        # 手动刷新：CelesTrak 每 2 小时才更新，最多放宽到 2 小时缓存，避免重复下载与 403
        cache_hours = min(cache_hours, 2.0)
    for g in catalog_cfg.get("groups", []):
        rows, meta = fetch_group(g, cache_dir, cache_hours)
        statuses.append(meta)
        for o in rows:
            try:
                nid = int(o["NORAD_CAT_ID"])
                ep_dt = parse_epoch(o.get("EPOCH", ""))
            except (KeyError, TypeError, ValueError):
                continue
            if nid in seen and ep_dt <= seen_epoch[nid]:
                continue
            rec = dict(o)
            rec["_group"] = g
            rec["_object_type"] = rec.get("OBJECT_TYPE") or "PAYLOAD"
            seen[nid] = rec
            seen_epoch[nid] = ep_dt
    shell_cfg = catalog_cfg.get("spacetrack_shell") or {}
    if shell_cfg.get("enabled", True):
        rows, meta = fetch_catalog_shell(
            Path(cache_dir), shell_cfg, spacetrack_creds, force=force, primaries=primaries,
            catalog_cfg=catalog_cfg,
        )
        statuses.append(meta)
        for o in rows:
            try:
                nid = int(o["NORAD_CAT_ID"])
                ep_dt = parse_epoch(o.get("EPOCH", ""))
            except (KeyError, TypeError, ValueError):
                continue
            obj_type = str(o.get("OBJECT_TYPE") or "UNKNOWN")
            if nid in seen:
                seen[nid].setdefault("_object_type", obj_type)
                if ep_dt <= seen_epoch[nid]:
                    continue
            rec = dict(o)
            rec["_group"] = "space-track"
            rec["_object_type"] = obj_type
            seen[nid] = rec
            seen_epoch[nid] = ep_dt
    return list(seen.values()), statuses


def fetch_snapshot_text(cache_dir: Path, date_str: str, timeout: int = 8) -> tuple[str, str]:
    """加载/下载全编目历史 TLE 快照（Bill-Gray/tles 公开镜像）。"""
    d = Path(cache_dir) / "tle_archive"
    d.mkdir(parents=True, exist_ok=True)
    for ext in (".tle", ".tle.gz"):
        p = d / f"{date_str}{ext}"
        if p.exists() and p.stat().st_size > 100_000:
            raw = p.read_bytes()
            if ext.endswith(".gz") or raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return raw.decode("utf-8", errors="replace"), str(p.name)
    last = ""
    for ext in (".tle", ".tle.gz"):
        url = f"{TLE_ARCHIVE}/{date_str}{ext}"
        try:
            r = curl_request(url, timeout=timeout)
            if r.status_code != 200:
                raise UpstreamError(f"HTTP {r.status_code}")
            if ext.endswith(".gz") or r.content[:2] == b"\x1f\x8b":
                text = gzip.decompress(r.content).decode("utf-8", errors="replace")
            else:
                text = r.content.decode("utf-8", errors="replace")
            if "1 " not in text[:5000]:
                raise UpstreamError("快照内容异常")
            (d / f"{date_str}{ext}").write_bytes(r.content)
            return text, url
        except Exception as exc:
            last = str(exc)[:160]
    raise UpstreamError(f"历史 TLE 快照 {date_str} 获取失败：{last}")


def parse_tle_lines(l1: str, l2: str) -> dict | None:
    try:
        satnum = l1[2:7].strip()
        if not satnum.isdigit():
            return None
        norad = int(satnum)
        yy = int(l1[18:20])
        year = 2000 + yy if yy < 57 else 1900 + yy
        doy = float(l1[20:32])
        epoch = datetime(year, 1, 1, tzinfo=timezone.utc) + timedelta(days=doy - 1.0)
        mm = float(l2[52:63])
        ecc = float("0." + l2[26:33].strip().replace(" ", "0"))
        inc = float(l2[8:16])
        raan = float(l2[17:25])
        argp = float(l2[34:42])
        ma = float(l2[43:51])
    except (ValueError, IndexError):
        return None
    n = mm * 2.0 * 3.141592653589793 / 86400.0
    a = (MU / (n * n)) ** (1.0 / 3.0)
    return {
        "norad": norad, "epoch": epoch, "epoch_utc": iso_z(epoch),
        "mean_motion_rev_day": mm, "eccentricity": ecc, "inclination_deg": inc,
        "raan_deg": raan, "argp_deg": argp, "mean_anomaly_deg": ma,
        "a_km": round(a, 4),
        "perigee_alt_km": round(a * (1 - ecc) - RE, 3),
        "apogee_alt_km": round(a * (1 + ecc) - RE, 3),
    }


def parse_snapshot_for_targets(text: str, targets: set[int]) -> dict[int, dict]:
    lines = text.splitlines()
    out: dict[int, dict] = {}
    i, n = 0, len(lines)
    while i < n - 1:
        l1 = lines[i]
        if l1.startswith("1 ") and lines[i + 1].startswith("2 "):
            try:
                norad = int(l1[2:7])
            except ValueError:
                norad = None
            if norad in targets and norad not in out:
                rec = parse_tle_lines(l1, lines[i + 1])
                if rec:
                    out[norad] = rec
            i += 2
        else:
            i += 1
    return out
