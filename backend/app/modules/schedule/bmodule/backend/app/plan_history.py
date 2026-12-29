from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from typing import Any


class PlanHistoryError(RuntimeError):
    """The plan-history database could not complete a request."""


class PlanHistoryNotFoundError(PlanHistoryError):
    pass


BEIJING = timezone(timedelta(hours=8))


def _now_utc() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


_RETIRED = frozenset({
    "max_data_rate_mbps", "rate_profile", "rate_mbps", "avg_rate_mbps",
    "loss_db", "margin_db", "clear_sky_margin_db", "min_remaining_margin_db",
    "data_volume_gb", "total_data_volume_gb", "total_data_gb", "data_gb",
    "requested_data_gb", "executed_data_gb", "before_data_gb", "after_data_gb",
    "ka_data_mode", "data_volume",
})


def _read_legacy_object(row):
    for key in _RETIRED.intersection(row):
        del row[key]
    if "data" in row and "completion" in row and "priority" in row:
        del row["data"]
    return row



def _parse(value: str | None) -> Any:
    if not value:
        return None
    try:
        if any(marker in value for marker in ('_mbps"', '_gb"', 'margin_db"', 'loss_db"', '"data":')):
            return json.loads(value, object_hook=_read_legacy_object)
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _beijing_date(value: str | None) -> str:
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(BEIJING).date().isoformat()
    except (TypeError, ValueError):
        return value[:10]


class PlanHistoryStore:
    """SQLite-backed immutable plan versions with full input snapshots."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30.0, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS plan_families (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS plan_history (
                    id TEXT PRIMARY KEY,
                    family_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    plan_type TEXT NOT NULL,
                    parent_plan_id TEXT,
                    start_utc TEXT,
                    end_utc TEXT,
                    mode TEXT,
                    optimizer TEXT,
                    weather_applied INTEGER NOT NULL DEFAULT 0,
                    weights_json TEXT,
                    epsilon REAL,
                    trigger_event_json TEXT,
                    adjustments_json TEXT,
                    frozen_json TEXT,
                    result_json TEXT NOT NULL,
                    resource_snapshot_json TEXT NOT NULL,
                    task_snapshot_json TEXT NOT NULL,
                    tle_snapshot_json TEXT NOT NULL,
                    weather_snapshot_json TEXT,
                    UNIQUE (family_id, version),
                    FOREIGN KEY (family_id) REFERENCES plan_families(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_plan_history_family
                    ON plan_history(family_id, version);
                CREATE INDEX IF NOT EXISTS idx_plan_history_parent
                    ON plan_history(parent_plan_id);
                """
            )

    def _family_names(self, connection: sqlite3.Connection) -> set[str]:
        return {
            row["name"]
            for row in connection.execute("SELECT name FROM plan_families").fetchall()
        }

    def _default_family_name(self, connection: sqlite3.Connection, start_utc: str | None) -> str:
        date = _beijing_date(start_utc) or datetime.now(BEIJING).date().isoformat()
        month = int(date[5:7])
        day = int(date[8:10])
        base = f"{month}月{day}日计划"
        names = self._family_names(connection)
        if base not in names:
            return base
        suffix = 2
        while f"{base}（{suffix}）" in names:
            suffix += 1
        return f"{base}（{suffix}）"

    def _insert_family(
        self,
        connection: sqlite3.Connection,
        name: str,
        created_at_utc: str,
    ) -> str:
        family_id = "fam-" + uuid.uuid4().hex[:12]
        connection.execute(
            "INSERT INTO plan_families (id, name, created_at_utc) VALUES (?, ?, ?)",
            (family_id, name, created_at_utc),
        )
        return family_id

    def _insert_plan(
        self,
        connection: sqlite3.Connection,
        *,
        family_id: str,
        version: int,
        name: str,
        plan_type: str,
        parent_plan_id: str | None,
        plan: dict[str, Any],
        resource_snapshot: dict[str, Any],
        task_snapshot: list[dict[str, Any]],
        tle_snapshot: list[dict[str, Any]],
        weather_snapshot: dict[str, Any] | None,
        created_at_utc: str,
        trigger_event: dict[str, Any] | None = None,
        adjustments: Any = None,
        frozen: Any = None,
    ) -> dict[str, Any]:
        plan_id = "plan-" + uuid.uuid4().hex[:12]
        connection.execute(
            """
            INSERT INTO plan_history (
                id, family_id, version, name, created_at_utc, plan_type,
                parent_plan_id, start_utc, end_utc, mode, optimizer,
                weather_applied, weights_json, epsilon, trigger_event_json,
                adjustments_json, frozen_json, result_json,
                resource_snapshot_json, task_snapshot_json, tle_snapshot_json,
                weather_snapshot_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                plan_id,
                family_id,
                version,
                name,
                created_at_utc,
                plan_type,
                parent_plan_id,
                plan.get("start_utc"),
                plan.get("end_utc"),
                plan.get("mode") or ("weather" if plan.get("weather_applied") else "geometry"),
                plan.get("optimization_method"),
                1 if plan.get("weather_applied") else 0,
                _json(plan.get("optimization_weights")),
                plan.get("epsilon"),
                _json(trigger_event),
                _json(adjustments),
                _json(frozen),
                _json(plan),
                _json(resource_snapshot),
                _json(task_snapshot),
                _json(tle_snapshot),
                _json(weather_snapshot) if weather_snapshot is not None else None,
            ),
        )
        return {
            "plan_id": plan_id,
            "family_id": family_id,
            "version": version,
            "name": name,
            "plan_type": plan_type,
            "parent_plan_id": parent_plan_id,
            "created_at_utc": created_at_utc,
            "model": plan.get("model") or "legacy_task",
        }

    def save_initial(
        self,
        plan: dict[str, Any],
        resource_snapshot: dict[str, Any],
        task_snapshot: list[dict[str, Any]],
        tle_snapshot: list[dict[str, Any]],
        weather_snapshot: dict[str, Any] | None,
        *,
        name: str | None = None,
        family_name: str | None = None,
    ) -> dict[str, Any]:
        with self.lock, self._connect() as connection:
            created = _now_utc()
            family_name = family_name or self._default_family_name(connection, plan.get("start_utc"))
            family_id = self._insert_family(connection, family_name, created)
            metadata = self._insert_plan(
                connection,
                family_id=family_id,
                version=1,
                name=(name or "初始计划").strip() or "初始计划",
                plan_type="initial",
                parent_plan_id=None,
                plan=plan,
                resource_snapshot=resource_snapshot,
                task_snapshot=task_snapshot,
                tle_snapshot=tle_snapshot,
                weather_snapshot=weather_snapshot,
                created_at_utc=created,
            )
            metadata["family_name"] = family_name
            return metadata

    def save_replan(
        self,
        parent_plan_id: str,
        plan: dict[str, Any],
        resource_snapshot: dict[str, Any],
        task_snapshot: list[dict[str, Any]],
        tle_snapshot: list[dict[str, Any]],
        weather_snapshot: dict[str, Any] | None,
        *,
        name: str,
        trigger_event: dict[str, Any],
        adjustments: Any = None,
        frozen: Any = None,
    ) -> dict[str, Any]:
        with self.lock, self._connect() as connection:
            parent = connection.execute(
                "SELECT family_id FROM plan_history WHERE id = ?",
                (parent_plan_id,),
            ).fetchone()
            if parent is None:
                raise PlanHistoryNotFoundError("原计划不存在")
            family = connection.execute(
                "SELECT * FROM plan_families WHERE id = ?",
                (parent["family_id"],),
            ).fetchone()
            version = connection.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM plan_history WHERE family_id = ?",
                (parent["family_id"],),
            ).fetchone()[0]
            created = _now_utc()
            metadata = self._insert_plan(
                connection,
                family_id=parent["family_id"],
                version=int(version),
                name=name.strip() or f"动态重排 V{version}",
                plan_type="replan",
                parent_plan_id=parent_plan_id,
                plan=plan,
                resource_snapshot=resource_snapshot,
                task_snapshot=task_snapshot,
                tle_snapshot=tle_snapshot,
                weather_snapshot=weather_snapshot,
                created_at_utc=created,
                trigger_event=trigger_event,
                adjustments=adjustments,
                frozen=frozen,
            )
            metadata["family_name"] = family["name"]
            return metadata

    def list_families(
        self,
        *,
        query: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        mode: str | None = None,
        optimizer: str | None = None,
        plan_type: str | None = None,
    ) -> list[dict[str, Any]]:
        with self.lock, self._connect() as connection:
            families = connection.execute(
                "SELECT * FROM plan_families ORDER BY created_at_utc DESC"
            ).fetchall()
            rows = connection.execute(
                "SELECT id, family_id, version, name, created_at_utc, plan_type, parent_plan_id, "
                "start_utc, end_utc, mode, optimizer, weather_applied "
                "FROM plan_history ORDER BY family_id, version"
            ).fetchall()
            # Version contents are immutable. Reload labels and lineage every
            # time, and retain only the small summaries of surviving versions.
            previous = getattr(self, "_summaries", {})
            summaries = {r["id"]: previous[r["id"]] for r in rows if r["id"] in previous}
            missing = [r["id"] for r in rows if r["id"] not in summaries]
            for offset in range(0, len(missing), 32):
                ids = missing[offset:offset + 32]
                placeholders = ",".join("?" for _ in ids)
                items = connection.execute(
                    "SELECT id, CASE WHEN JSON_VALID(result_json) THEN "
                    "JSON_EXTRACT(result_json, '$.model', '$.metrics') END AS summary "
                    f"FROM plan_history WHERE id IN ({placeholders})", tuple(ids)
                ).fetchall()
                for item in items:
                    fields = _parse(item["summary"]) or []
                    # MySQL omits missing paths, SQLite returns null for them.
                    # Legacy task plans can have metrics without a model.
                    model = next((x for x in fields if isinstance(x, str)), None)
                    metrics = next((x for x in fields if isinstance(x, dict)), {})
                    summaries[item["id"]] = model, metrics
            self._summaries = summaries
        children = {
            row["parent_plan_id"]
            for row in rows
            if row["parent_plan_id"]
        }
        needle = (query or "").strip().lower()
        date_from = (date_from or "").strip()[:10]
        date_to = (date_to or "").strip()[:10]
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            plan_model, metrics = summaries.get(row["id"], (None, None))
            metrics = metrics or {}
            plan_model = plan_model or "legacy_task"
            start = row["start_utc"] or ""
            date = _beijing_date(start)
            haystack = " ".join(
                str(value or "")
                for value in (
                    row["name"],
                    row["id"],
                    row["version"],
                    row["mode"],
                    row["optimizer"],
                    row["plan_type"],
                )
            ).lower()
            if needle and needle not in haystack:
                # A family-name match brings all of its versions into view.
                family = next(
                    (item for item in families if item["id"] == row["family_id"]),
                    None,
                )
                if not family or needle not in family["name"].lower():
                    continue
            if date_from and date < date_from:
                continue
            if date_to and date > date_to:
                continue
            if mode and row["mode"] != mode:
                continue
            if optimizer and row["optimizer"] != optimizer:
                continue
            if plan_type and row["plan_type"] != plan_type:
                continue
            grouped.setdefault(row["family_id"], []).append(
                {
                    "id": row["id"],
                    "family_id": row["family_id"],
                    "version": row["version"],
                    "name": row["name"],
                    "created_at_utc": row["created_at_utc"],
                    "plan_type": row["plan_type"],
                    "parent_plan_id": row["parent_plan_id"],
                    "start_utc": row["start_utc"],
                    "end_utc": row["end_utc"],
                    "start_date": date,
                    "mode": row["mode"],
                    "optimizer": row["optimizer"],
                    "model": plan_model,
                    "weather_applied": bool(row["weather_applied"]),
                    "has_children": row["id"] in children,
                    "metrics": {
                        "scheduled_tasks": metrics.get("scheduled_tasks", 0),
                        "valid_tasks": metrics.get("valid_tasks", metrics.get("total_enabled_tasks", 0)),
                        "total_tasks": metrics.get("total_enabled_tasks", 0),
                        "error_tasks": metrics.get("error_tasks", 0),
                        "switch_count": metrics.get("switch_count", 0),
                        "coverage_s": metrics.get("total_coverage_s", 0),
                        "gap_s": metrics.get("total_gap_s", 0),
                        "satisfied_days": metrics.get("satisfied_satellite_days", 0),
                        "governed_days": metrics.get("governed_satellite_days", 0),
                        "average_quality": metrics.get("average_quality"),
                    },
                }
            )
        result: list[dict[str, Any]] = []
        for family in families:
            plans = grouped.get(family["id"])
            if not plans:
                continue
            plans.sort(key=lambda item: item["version"])
            result.append(
                {
                    "id": family["id"],
                    "name": family["name"],
                    "created_at_utc": family["created_at_utc"],
                    "latest_version": plans[-1]["version"],
                    "plans": plans,
                }
            )
        return result

    def get_plan(self, plan_id: str) -> dict[str, Any]:
        with self.lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM plan_history WHERE id = ?", (plan_id,)
            ).fetchone()
            family = None
            if row is not None:
                family = connection.execute(
                    "SELECT * FROM plan_families WHERE id = ?", (row["family_id"],)
                ).fetchone()
        if row is None:
            raise PlanHistoryNotFoundError("历史计划不存在")
        plan = _parse(row["result_json"])
        return {
            "id": row["id"],
            "family_id": row["family_id"],
            "family_name": family["name"] if family else "",
            "version": row["version"],
            "name": row["name"],
            "created_at_utc": row["created_at_utc"],
            "plan_type": row["plan_type"],
            "parent_plan_id": row["parent_plan_id"],
            "start_utc": row["start_utc"],
            "end_utc": row["end_utc"],
            "mode": row["mode"],
            "optimizer": row["optimizer"],
            "model": (plan or {}).get("model") or "legacy_task",
            "weather_applied": bool(row["weather_applied"]),
            "weights": _parse(row["weights_json"]),
            "epsilon": row["epsilon"],
            "plan": plan,
            "resource_snapshot": _parse(row["resource_snapshot_json"]),
            "task_snapshot": _parse(row["task_snapshot_json"]) or [],
            "tle_snapshot": _parse(row["tle_snapshot_json"]) or [],
            "weather_snapshot": _parse(row["weather_snapshot_json"]),
            "trigger_event": _parse(row["trigger_event_json"]),
            "adjustments": _parse(row["adjustments_json"]),
            "frozen": _parse(row["frozen_json"]),
        }

    def rename_plan(self, plan_id: str, name: str) -> dict[str, Any]:
        cleaned = name.strip()
        if not cleaned:
            raise PlanHistoryError("计划名称不能为空")
        with self.lock, self._connect() as connection:
            changed = connection.execute(
                "UPDATE plan_history SET name = ? WHERE id = ?",
                (cleaned, plan_id),
            )
            if changed.rowcount == 0:
                raise PlanHistoryNotFoundError("历史计划不存在")
        return self.get_plan(plan_id)

    def rename_family(self, family_id: str, name: str) -> dict[str, Any]:
        cleaned = name.strip()
        if not cleaned:
            raise PlanHistoryError("计划组名称不能为空")
        with self.lock, self._connect() as connection:
            changed = connection.execute(
                "UPDATE plan_families SET name = ? WHERE id = ?",
                (cleaned, family_id),
            )
            if changed.rowcount == 0:
                raise PlanHistoryNotFoundError("计划组不存在")
        return {"id": family_id, "name": cleaned}

    def delete_plan(self, plan_id: str, *, cascade: bool = False) -> dict[str, Any]:
        with self.lock, self._connect() as connection:
            row = connection.execute(
                "SELECT id, family_id FROM plan_history WHERE id = ?", (plan_id,)
            ).fetchone()
            if row is None:
                raise PlanHistoryNotFoundError("历史计划不存在")
            child = connection.execute(
                "SELECT 1 FROM plan_history WHERE parent_plan_id = ? LIMIT 1",
                (plan_id,),
            ).fetchone()
            if child and not cascade:
                raise PlanHistoryError("该计划已有后续版本，请先删除后续版本，或选择级联删除")
            if cascade:
                connection.execute(
                    """
                    WITH RECURSIVE subtree(id) AS (
                        SELECT id FROM plan_history WHERE id = ?
                        UNION ALL
                        SELECT child.id
                        FROM plan_history child
                        JOIN subtree ON child.parent_plan_id = subtree.id
                    )
                    DELETE FROM plan_history WHERE id IN (SELECT id FROM subtree)
                    """,
                    (plan_id,),
                )
            else:
                connection.execute("DELETE FROM plan_history WHERE id = ?", (plan_id,))
            family_id = row["family_id"]
            remaining = connection.execute(
                "SELECT COUNT(*) FROM plan_history WHERE family_id = ?", (family_id,)
            ).fetchone()[0]
            if remaining == 0:
                connection.execute("DELETE FROM plan_families WHERE id = ?", (family_id,))
        return {"deleted": plan_id, "family_id": family_id, "cascade": cascade}

    def delete_family(self, family_id: str) -> dict[str, Any]:
        with self.lock, self._connect() as connection:
            row = connection.execute(
                "SELECT id FROM plan_families WHERE id = ?", (family_id,)
            ).fetchone()
            if row is None:
                raise PlanHistoryNotFoundError("计划组不存在")
            count = connection.execute(
                "SELECT COUNT(*) FROM plan_history WHERE family_id = ?", (family_id,)
            ).fetchone()[0]
            connection.execute("DELETE FROM plan_families WHERE id = ?", (family_id,))
        return {"deleted": family_id, "plans": count}
