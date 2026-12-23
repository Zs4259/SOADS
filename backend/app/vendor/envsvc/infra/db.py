"""SQLite：缓存、历史样本、源健康度。"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..domain.types import now_utc, parse_utc, to_utc_z

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    source TEXT NOT NULL,
    product TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS weather_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    product TEXT NOT NULL,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    observed_at TEXT,
    fetched_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    latency_ms REAL,
    http_status INTEGER
);

CREATE INDEX IF NOT EXISTS idx_samples_loc_time
    ON weather_samples(lat, lon, fetched_at);

CREATE TABLE IF NOT EXISTS source_health (
    source TEXT PRIMARY KEY,
    last_ok_at TEXT,
    last_error_at TEXT,
    last_error TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    total_success INTEGER NOT NULL DEFAULT 0,
    total_failure INTEGER NOT NULL DEFAULT 0,
    last_latency_ms REAL
);

CREATE TABLE IF NOT EXISTS upstream_calls (
    source TEXT NOT NULL,
    day TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (source, day)
);

CREATE TABLE IF NOT EXISTS probe_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at TEXT NOT NULL,
    source TEXT NOT NULL,
    product TEXT NOT NULL,
    point_id TEXT,
    lat REAL,
    lon REAL,
    status TEXT NOT NULL,
    error TEXT,
    latency_ms REAL
);

CREATE INDEX IF NOT EXISTS idx_probe_runs_time
    ON probe_runs(source, product, run_at);

CREATE TABLE IF NOT EXISTS truth_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    point_id TEXT NOT NULL,
    station_id TEXT,
    observed_at TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    raw TEXT,
    UNIQUE(source, point_id, observed_at)
);

CREATE INDEX IF NOT EXISTS idx_truth_time
    ON truth_samples(source, observed_at);

CREATE TABLE IF NOT EXISTS space_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    product TEXT NOT NULL,
    observed_at TEXT,
    fetched_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    latency_ms REAL
);

CREATE INDEX IF NOT EXISTS idx_space_time
    ON space_samples(product, fetched_at);

CREATE TABLE IF NOT EXISTS nmc_alerts (
    alertid TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    issuer TEXT,
    region TEXT,
    province TEXT,
    alert_type TEXT,
    color TEXT,
    level_rank INTEGER,
    issued_at_utc TEXT,
    issued_local TEXT,
    url TEXT,
    fetched_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_nmc_alerts_time
    ON nmc_alerts(issued_at_utc);
"""


class Database:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    # ------------------------------------------------------------------
    # 缓存
    # ------------------------------------------------------------------
    def get_cache(self, key: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT key, payload, source, product, created_at, expires_at "
                "FROM cache WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        return {
            "key": row["key"],
            "payload": json.loads(row["payload"]),
            "source": row["source"],
            "product": row["product"],
            "created_at": parse_utc(row["created_at"]),
            "expires_at": parse_utc(row["expires_at"]),
        }

    def set_cache(
        self,
        key: str,
        payload: dict[str, Any],
        source: str,
        product: str,
        ttl_s: float,
    ) -> None:
        created = now_utc()
        expires = created + timedelta(seconds=max(0.0, float(ttl_s)))
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO cache(key, payload, source, product, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET "
                "payload=excluded.payload, source=excluded.source, product=excluded.product, "
                "created_at=excluded.created_at, expires_at=excluded.expires_at",
                (
                    key,
                    json.dumps(payload, ensure_ascii=False),
                    source,
                    product,
                    to_utc_z(created),
                    to_utc_z(expires),
                ),
            )

    def delete_expired_cache(self, older_than_s: float = 86400) -> int:
        cutoff = to_utc_z(now_utc() - timedelta(seconds=older_than_s))
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM cache WHERE expires_at < ?", (cutoff,))
            return cur.rowcount

    # ------------------------------------------------------------------
    # 历史样本
    # ------------------------------------------------------------------
    def record_sample(
        self,
        *,
        source: str,
        product: str,
        lat: float,
        lon: float,
        observed_at: datetime | None,
        fetched_at: datetime,
        payload: dict[str, Any],
        latency_ms: float | None = None,
        http_status: int | None = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO weather_samples("
                "source, product, lat, lon, observed_at, fetched_at, payload, latency_ms, http_status"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    source,
                    product,
                    float(lat),
                    float(lon),
                    to_utc_z(observed_at) if observed_at else None,
                    to_utc_z(fetched_at),
                    json.dumps(payload, ensure_ascii=False),
                    latency_ms,
                    http_status,
                ),
            )

    def list_samples(
        self,
        *,
        lat: float,
        lon: float,
        start: datetime | None,
        end: datetime | None,
        product: str = "current",
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses = ["product = ?", "lat = ?", "lon = ?"]
        params: list[Any] = [product, round(float(lat), 3), round(float(lon), 3)]
        if start is not None:
            clauses.append("fetched_at >= ?")
            params.append(to_utc_z(start))
        if end is not None:
            clauses.append("fetched_at <= ?")
            params.append(to_utc_z(end))
        sql = (
            "SELECT source, product, observed_at, fetched_at, payload "
            "FROM weather_samples WHERE " + " AND ".join(clauses) +
            " ORDER BY fetched_at ASC LIMIT ?"
        )
        params.append(max(1, min(int(limit), 5000)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {
                "source": row["source"],
                "product": row["product"],
                "observed_at": parse_utc(row["observed_at"]),
                "fetched_at": parse_utc(row["fetched_at"]),
                "data": json.loads(row["payload"]),
            }
            for row in rows
        ]

    def point_overviews(
        self,
        points: list[dict[str, Any]],
        *,
        product: str = "current",
    ) -> list[dict[str, Any]]:
        """每个配置点的最新 current 快照、最新真值和拨测计数。

        坐标按 3 位小数匹配 weather_samples（写入时也是这个精度）；
        只查本地库，不触发上游请求，供数据面板做全点总览。
        """
        result: list[dict[str, Any]] = []
        with self._lock, self._connect() as conn:
            for point in points:
                lat = round(float(point["lat"]), 3)
                lon = round(float(point["lon"]), 3)
                point_id = str(point["id"])

                sample = conn.execute(
                    "SELECT source, observed_at, fetched_at, payload, latency_ms "
                    "FROM weather_samples WHERE product = ? AND lat = ? AND lon = ? "
                    "ORDER BY fetched_at DESC, id DESC LIMIT 1",
                    (product, lat, lon),
                ).fetchone()
                truth = conn.execute(
                    "SELECT source, station_id, observed_at, payload "
                    "FROM truth_samples WHERE point_id = ? "
                    "ORDER BY observed_at DESC LIMIT 1",
                    (point_id,),
                ).fetchone()
                runs = conn.execute(
                    "SELECT count(*) AS n, "
                    "sum(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) AS ok, "
                    "max(run_at) AS last_run_at "
                    "FROM probe_runs WHERE point_id = ?",
                    (point_id,),
                ).fetchone()

                latest_current = None
                if sample is not None:
                    try:
                        payload = json.loads(sample["payload"])
                    except (TypeError, ValueError):
                        payload = {}
                    latest_current = {
                        "source": sample["source"],
                        "observed_at": sample["observed_at"],
                        "fetched_at": sample["fetched_at"],
                        "latency_ms": sample["latency_ms"],
                        "payload": payload,
                    }

                latest_truth = None
                if truth is not None:
                    try:
                        payload = json.loads(truth["payload"])
                    except (TypeError, ValueError):
                        payload = {}
                    latest_truth = {
                        "source": truth["source"],
                        "station_id": truth["station_id"],
                        "observed_at": truth["observed_at"],
                        "payload": payload,
                    }

                result.append(
                    {
                        **point,
                        "latest_current": latest_current,
                        "latest_truth": latest_truth,
                        "runs": {
                            "count": int(runs["n"] or 0) if runs else 0,
                            "ok": int(runs["ok"] or 0) if runs else 0,
                            "last_run_at": runs["last_run_at"] if runs else None,
                        },
                    }
                )
        return result

    def list_probe_runs(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        source: str | None = None,
        product: str | None = None,
        point_id: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start is not None:
            clauses.append("run_at >= ?")
            params.append(to_utc_z(start))
        if end is not None:
            clauses.append("run_at <= ?")
            params.append(to_utc_z(end))
        if source:
            clauses.append("source = ?")
            params.append(source)
        if product:
            clauses.append("product = ?")
            params.append(product)
        if point_id:
            clauses.append("point_id = ?")
            params.append(point_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            "SELECT id, run_at, source, product, point_id, lat, lon, status, error, latency_ms "
            "FROM probe_runs" + where +
            " ORDER BY run_at DESC, id DESC LIMIT ? OFFSET ?"
        )
        params.extend([max(1, min(int(limit), 100000)), max(0, int(offset))])
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def list_weather_samples(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        source: str | None = None,
        product: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start is not None:
            clauses.append("fetched_at >= ?")
            params.append(to_utc_z(start))
        if end is not None:
            clauses.append("fetched_at <= ?")
            params.append(to_utc_z(end))
        if source:
            clauses.append("source = ?")
            params.append(source)
        if product:
            clauses.append("product = ?")
            params.append(product)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            "SELECT id, source, product, lat, lon, observed_at, fetched_at, "
            "payload, latency_ms, http_status FROM weather_samples" + where +
            " ORDER BY fetched_at DESC, id DESC LIMIT ? OFFSET ?"
        )
        params.extend([max(1, min(int(limit), 100000)), max(0, int(offset))])
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["payload"] = json.loads(item["payload"])
            except (TypeError, ValueError):
                item["payload"] = {}
            result.append(item)
        return result

    def record_space_sample(
        self,
        *,
        source: str,
        product: str,
        observed_at: datetime | None,
        fetched_at: datetime,
        payload: dict[str, Any],
        latency_ms: float | None = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO space_samples("
                "source, product, observed_at, fetched_at, payload, latency_ms"
                ") VALUES (?, ?, ?, ?, ?, ?)",
                (
                    source,
                    product,
                    to_utc_z(observed_at) if observed_at else None,
                    to_utc_z(fetched_at),
                    json.dumps(payload, ensure_ascii=False),
                    latency_ms,
                ),
            )

    def list_space_samples(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        source: str | None = None,
        product: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start is not None:
            clauses.append("fetched_at >= ?")
            params.append(to_utc_z(start))
        if end is not None:
            clauses.append("fetched_at <= ?")
            params.append(to_utc_z(end))
        if source:
            clauses.append("source = ?")
            params.append(source)
        if product:
            clauses.append("product = ?")
            params.append(product)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            "SELECT id, source, product, observed_at, fetched_at, payload, latency_ms "
            "FROM space_samples" + where +
            " ORDER BY fetched_at DESC, id DESC LIMIT ? OFFSET ?"
        )
        params.extend([max(1, min(int(limit), 100000)), max(0, int(offset))])
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["payload"] = json.loads(item["payload"])
            except (TypeError, ValueError):
                item["payload"] = {}
            result.append(item)
        return result

    def space_counts(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            current = conn.execute(
                "SELECT count(*) AS n, min(fetched_at) AS first, max(fetched_at) AS last "
                "FROM space_samples WHERE product = 'current'"
            ).fetchone()
            events = conn.execute(
                "SELECT count(*) AS n, min(fetched_at) AS first, max(fetched_at) AS last "
                "FROM space_samples WHERE product = 'events'"
            ).fetchone()
        return {
            "current": {"count": current["n"], "first": current["first"], "last": current["last"]},
            "events": {"count": events["n"], "first": events["first"], "last": events["last"]},
        }

    def probe_counts(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            runs = conn.execute(
                "SELECT count(*) AS n, min(run_at) AS first, max(run_at) AS last "
                "FROM probe_runs"
            ).fetchone()
            current = conn.execute(
                "SELECT count(*) AS n, min(fetched_at) AS first, max(fetched_at) AS last "
                "FROM weather_samples WHERE product = 'current'"
            ).fetchone()
            forecast = conn.execute(
                "SELECT count(*) AS n, min(fetched_at) AS first, max(fetched_at) AS last "
                "FROM weather_samples WHERE product = 'forecast'"
            ).fetchone()
            truth = conn.execute(
                "SELECT count(*) AS n, min(observed_at) AS first, max(observed_at) AS last "
                "FROM truth_samples"
            ).fetchone()
        return {
            "runs": {"count": runs["n"], "first": runs["first"], "last": runs["last"]},
            "current": {"count": current["n"], "first": current["first"], "last": current["last"]},
            "forecast": {"count": forecast["n"], "first": forecast["first"], "last": forecast["last"]},
            "truth": {"count": truth["n"], "first": truth["first"], "last": truth["last"]},
            "space": self.space_counts(),
        }

    # ------------------------------------------------------------------
    # 独立真值（CMA/METAR/GPM 导入）
    # ------------------------------------------------------------------
    def upsert_truth_sample(
        self,
        *,
        source: str,
        point_id: str,
        station_id: str | None,
        observed_at: datetime,
        payload: dict[str, Any],
        raw: dict[str, Any] | None = None,
        imported_at: datetime | None = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO truth_samples("
                "source, point_id, station_id, observed_at, imported_at, payload, raw"
                ") VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(source, point_id, observed_at) DO UPDATE SET "
                "station_id=excluded.station_id, imported_at=excluded.imported_at, "
                "payload=excluded.payload, raw=excluded.raw",
                (
                    source,
                    point_id,
                    station_id,
                    to_utc_z(observed_at),
                    to_utc_z(imported_at or now_utc()),
                    json.dumps(payload, ensure_ascii=False),
                    json.dumps(raw, ensure_ascii=False) if raw else None,
                ),
            )

    def list_weather_samples_for_point(
        self,
        *,
        lat: float,
        lon: float,
        start: datetime,
        end: datetime,
        source: str | None = None,
        product: str = "current",
        limit: int = 5000,
    ) -> list[dict[str, Any]]:
        clauses = ["product = ?", "lat = ?", "lon = ?", "fetched_at >= ?", "fetched_at <= ?"]
        params: list[Any] = [
            product,
            round(float(lat), 3),
            round(float(lon), 3),
            to_utc_z(start),
            to_utc_z(end),
        ]
        if source:
            clauses.append("source = ?")
            params.append(source)
        sql = (
            "SELECT source, observed_at, fetched_at, latency_ms, payload "
            "FROM weather_samples WHERE " + " AND ".join(clauses) +
            " ORDER BY fetched_at ASC LIMIT ?"
        )
        params.append(max(1, min(int(limit), 50000)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            try:
                payload = json.loads(row["payload"])
            except (TypeError, ValueError):
                payload = {}
            result.append(
                {
                    "source": row["source"],
                    "observed_at": row["observed_at"],
                    "fetched_at": row["fetched_at"],
                    "latency_ms": row["latency_ms"],
                    "payload": payload,
                }
            )
        return result

    def list_truth_samples_for_point(
        self,
        *,
        point_id: str,
        start: datetime,
        end: datetime,
        source: str | None = None,
        limit: int = 5000,
    ) -> list[dict[str, Any]]:
        clauses = ["point_id = ?", "observed_at >= ?", "observed_at <= ?"]
        params: list[Any] = [point_id, to_utc_z(start), to_utc_z(end)]
        if source:
            clauses.append("source = ?")
            params.append(source)
        sql = (
            "SELECT source, station_id, observed_at, imported_at, payload "
            "FROM truth_samples WHERE " + " AND ".join(clauses) +
            " ORDER BY observed_at ASC LIMIT ?"
        )
        params.append(max(1, min(int(limit), 50000)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            try:
                payload = json.loads(row["payload"])
            except (TypeError, ValueError):
                payload = {}
            result.append(
                {
                    "source": row["source"],
                    "station_id": row["station_id"],
                    "observed_at": row["observed_at"],
                    "imported_at": row["imported_at"],
                    "payload": payload,
                }
            )
        return result

    def truth_source_summary(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT source, count(*) AS n, min(observed_at) AS first, "
                "max(observed_at) AS last FROM truth_samples "
                "GROUP BY source ORDER BY source"
            ).fetchall()
        return [
            {
                "source": row["source"],
                "count": int(row["n"] or 0),
                "first": row["first"],
                "last": row["last"],
            }
            for row in rows
        ]

    def list_truth_samples(
        self,
        *,
        start: datetime,
        end: datetime,
        source: str | None = None,
        limit: int = 100000,
    ) -> list[dict[str, Any]]:
        clauses = ["observed_at >= ?", "observed_at <= ?"]
        params: list[Any] = [to_utc_z(start), to_utc_z(end)]
        if source:
            clauses.append("source = ?")
            params.append(source)
        sql = (
            "SELECT source, point_id, station_id, observed_at, imported_at, payload "
            "FROM truth_samples WHERE " + " AND ".join(clauses) +
            " ORDER BY observed_at ASC LIMIT ?"
        )
        params.append(max(1, min(int(limit), 500000)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {
                "source": row["source"],
                "point_id": row["point_id"],
                "station_id": row["station_id"],
                "observed_at": parse_utc(row["observed_at"]),
                "imported_at": parse_utc(row["imported_at"]),
                "payload": json.loads(row["payload"]),
            }
            for row in rows
        ]

    # ------------------------------------------------------------------
    # 源健康度
    # ------------------------------------------------------------------
    def record_success(self, source: str, latency_ms: float | None = None) -> None:
        now = to_utc_z(now_utc())
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO source_health(source, last_ok_at, consecutive_failures, "
                "total_success, total_failure, last_latency_ms) "
                "VALUES (?, ?, 0, 1, 0, ?) "
                "ON CONFLICT(source) DO UPDATE SET "
                "last_ok_at=excluded.last_ok_at, consecutive_failures=0, "
                "total_success=source_health.total_success + 1, "
                "last_latency_ms=excluded.last_latency_ms",
                (source, now, latency_ms),
            )

    def record_failure(
        self,
        source: str,
        error: str,
        latency_ms: float | None = None,
    ) -> None:
        now = to_utc_z(now_utc())
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO source_health(source, last_error_at, last_error, "
                "consecutive_failures, total_success, total_failure, last_latency_ms) "
                "VALUES (?, ?, ?, 1, 0, 1, ?) "
                "ON CONFLICT(source) DO UPDATE SET "
                "last_error_at=excluded.last_error_at, last_error=excluded.last_error, "
                "consecutive_failures=source_health.consecutive_failures + 1, "
                "total_failure=source_health.total_failure + 1, "
                "last_latency_ms=excluded.last_latency_ms",
                (source, now, error, latency_ms),
            )

    # ------------------------------------------------------------------
    # 上游每日调用计数（配额守卫）
    # ------------------------------------------------------------------
    def increment_upstream_call(self, source: str, day: str) -> int:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO upstream_calls(source, day, count) VALUES (?, ?, 1) "
                "ON CONFLICT(source, day) DO UPDATE SET count = upstream_calls.count + 1",
                (source, day),
            )
            row = conn.execute(
                "SELECT count FROM upstream_calls WHERE source = ? AND day = ?",
                (source, day),
            ).fetchone()
        return int(row["count"]) if row else 0

    def get_upstream_calls(self, source: str, day: str) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT count FROM upstream_calls WHERE source = ? AND day = ?",
                (source, day),
            ).fetchone()
        return int(row["count"]) if row else 0

    def record_probe_run(
        self,
        *,
        run_at: datetime,
        source: str,
        product: str,
        point_id: str | None,
        lat: float | None,
        lon: float | None,
        status: str,
        error: str | None = None,
        latency_ms: float | None = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO probe_runs("
                "run_at, source, product, point_id, lat, lon, status, error, latency_ms"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    to_utc_z(run_at),
                    source,
                    product,
                    point_id,
                    lat,
                    lon,
                    status,
                    error,
                    latency_ms,
                ),
            )

    def count_probe_runs(
        self,
        *,
        source: str | None = None,
        product: str | None = None,
        status: str | None = None,
    ) -> int:
        clauses = []
        params: list[Any] = []
        if source:
            clauses.append("source = ?")
            params.append(source)
        if product:
            clauses.append("product = ?")
            params.append(product)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM probe_runs" + where, params
            ).fetchone()
        return int(row["n"]) if row else 0

    def get_health(self, source: str | None = None) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if source is None:
                rows = conn.execute("SELECT * FROM source_health").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM source_health WHERE source = ?", (source,)
                ).fetchall()
        return [
            {
                "source": row["source"],
                "last_ok_at": parse_utc(row["last_ok_at"]),
                "last_error_at": parse_utc(row["last_error_at"]),
                "last_error": row["last_error"],
                "consecutive_failures": row["consecutive_failures"],
                "total_success": row["total_success"],
                "total_failure": row["total_failure"],
                "last_latency_ms": row["last_latency_ms"],
            }
            for row in rows
        ]
