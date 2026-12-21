"""星历获取：CelesTrak OMM/GP、历史 TLE 快照、TLE→OMM 转换。

上游调用采用 curl（CelesTrak 在本机对 Python TLS 客户端会重置握手），
缓存写入调用方传入的 cache_dir（SOADS 运行期 data_dir，不写源码目录）。
"""
from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .propagate import MU, RE, parse_epoch
from .util import UpstreamError, cache_fresh, curl_get, curl_request, iso_z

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


def fetch_omm_catnr(norad: int, cache_dir: Path, cache_hours: float = 2.0, timeout: int = 40) -> dict:
    path = Path(cache_dir) / "celestrak" / f"catnr_{norad}.json"
    if cache_fresh(path, cache_hours):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list) and data:
            return data[0]
    try:
        r = curl_get(CELESTRAK_GP, params={"CATNR": str(norad), "FORMAT": "json"}, timeout=timeout)
        data = r.json()
        if not isinstance(data, list) or not data:
            raise UpstreamError(f"CelesTrak CATNR={norad} 无 GP 数据")
    except Exception:
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, list) and data:
                    return data[0]
            except json.JSONDecodeError:
                pass
        raise
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data[0]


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
        r = curl_get(CELESTRAK_GP, params={"GROUP": group, "FORMAT": "json"}, timeout=300)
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


def load_catalog(catalog_cfg: dict, cache_dir: Path) -> tuple[list[dict], list[dict]]:
    """合并 CelesTrak 群组；同 NORAD 取较新 EPOCH。"""
    seen: dict[int, dict] = {}
    seen_epoch: dict[int, datetime] = {}
    statuses: list[dict] = []
    cache_hours = float(catalog_cfg.get("cache_hours", 2.0))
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
            seen[nid] = rec
            seen_epoch[nid] = ep_dt
    return list(seen.values()), statuses


def fetch_snapshot_text(cache_dir: Path, date_str: str, timeout: int = 60) -> tuple[str, str]:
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
