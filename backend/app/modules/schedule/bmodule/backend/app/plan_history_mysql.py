from __future__ import annotations

from threading import RLock
from typing import Any

import pymysql

from .plan_history import PlanHistoryError, PlanHistoryStore


class _Row:
    """Expose a MySQL dict row as both keyed and positional sqlite-like row."""

    __slots__ = ("_mapping", "_values")

    def __init__(self, mapping: dict[str, Any]):
        self._mapping = mapping
        self._values = tuple(mapping.values())

    def __getitem__(self, key):
        if isinstance(key, str):
            return self._mapping[key]
        return self._values[key]

    def keys(self):
        return self._mapping.keys()


class _Result:
    def __init__(self, cursor):
        self.cursor = cursor
        self.rowcount = cursor.rowcount

    def fetchone(self):
        row = self.cursor.fetchone()
        return _Row(row) if row is not None else None

    def fetchall(self):
        return [_Row(row) for row in self.cursor.fetchall()]


class _MySqlConnection:
    """Small DB-API adapter matching the sqlite connection surface used by the store."""

    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is None:
            self.connection.commit()
        else:
            self.connection.rollback()
        self.connection.close()

    def execute(self, statement: str, params=()):
        cursor = self.connection.cursor()
        cursor.execute(statement.replace("?", "%s"), params)
        return _Result(cursor)


class MySqlPlanHistoryStore(PlanHistoryStore):
    def __init__(
        self,
        *,
        host: str,
        port: int,
        database: str,
        user: str,
        password: str,
        charset: str = "utf8mb4",
    ):
        self.host = host
        self.port = int(port)
        self.database = database
        self.user = user
        self.password = password
        self.charset = charset
        self.path = None
        self.lock = RLock()
        self._initialize()

    def _connect(self) -> _MySqlConnection:
        return _MySqlConnection(
            pymysql.connect(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                database=self.database,
                charset=self.charset,
                autocommit=False,
                connect_timeout=5,
                cursorclass=pymysql.cursors.DictCursor,
            )
        )

    def _initialize(self) -> None:
        statements = [
            """
            CREATE TABLE IF NOT EXISTS plan_families (
                id VARCHAR(64) PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                created_at_utc VARCHAR(32) NOT NULL
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """,
            """
            CREATE TABLE IF NOT EXISTS plan_history (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL,
                version INT NOT NULL,
                name VARCHAR(255) NOT NULL,
                created_at_utc VARCHAR(32) NOT NULL,
                plan_type VARCHAR(32) NOT NULL,
                parent_plan_id VARCHAR(64),
                start_utc VARCHAR(32),
                end_utc VARCHAR(32),
                mode VARCHAR(32),
                optimizer VARCHAR(64),
                weather_applied TINYINT NOT NULL DEFAULT 0,
                weights_json LONGTEXT,
                epsilon DOUBLE,
                trigger_event_json LONGTEXT,
                adjustments_json LONGTEXT,
                frozen_json LONGTEXT,
                result_json LONGTEXT NOT NULL,
                resource_snapshot_json LONGTEXT NOT NULL,
                task_snapshot_json LONGTEXT NOT NULL,
                tle_snapshot_json LONGTEXT NOT NULL,
                weather_snapshot_json LONGTEXT,
                UNIQUE KEY uq_plan_family_version (family_id, version),
                KEY idx_plan_history_parent (parent_plan_id),
                CONSTRAINT fk_plan_history_family
                    FOREIGN KEY (family_id) REFERENCES plan_families(id)
                    ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """,
        ]
        with self._connect() as connection:
            for statement in statements:
                connection.execute(statement)

    def delete_plan(self, plan_id: str, *, cascade: bool = False) -> dict[str, Any]:
        with self.lock, self._connect() as connection:
            row = connection.execute(
                "SELECT id, family_id FROM plan_history WHERE id = ?", (plan_id,)
            ).fetchone()
            if row is None:
                from .plan_history import PlanHistoryNotFoundError

                raise PlanHistoryNotFoundError("历史计划不存在")
            child = connection.execute(
                "SELECT 1 FROM plan_history WHERE parent_plan_id = ? LIMIT 1",
                (plan_id,),
            ).fetchone()
            if child and not cascade:
                raise PlanHistoryError("该计划已有后续版本，请先删除后续版本，或选择级联删除")
            ids = [plan_id]
            if cascade:
                descendants = connection.execute(
                    """
                    WITH RECURSIVE subtree(id) AS (
                        SELECT id FROM plan_history WHERE id = ?
                        UNION ALL
                        SELECT child.id
                        FROM plan_history child
                        JOIN subtree ON child.parent_plan_id = subtree.id
                    )
                    SELECT id FROM subtree
                    """,
                    (plan_id,),
                ).fetchall()
                ids = [item["id"] for item in descendants]
            if ids:
                placeholders = ", ".join("?" for _ in ids)
                connection.execute(
                    f"DELETE FROM plan_history WHERE id IN ({placeholders})",
                    tuple(ids),
                )
            family_id = row["family_id"]
            remaining = connection.execute(
                "SELECT COUNT(*) FROM plan_history WHERE family_id = ?",
                (family_id,),
            ).fetchone()[0]
            if remaining == 0:
                connection.execute(
                    "DELETE FROM plan_families WHERE id = ?",
                    (family_id,),
                )
        return {"deleted": plan_id, "family_id": family_id, "cascade": cascade}
