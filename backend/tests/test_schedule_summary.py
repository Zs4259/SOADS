"""schedule 摘要提供者（底座侧接入层）：只读运行时数据 → 首页摘要/产物/AI 上下文。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.core import assistant as assistant_mod
from app.core.assistant import build_context, route_intent, system_prompt
from app.main import create_app

from conftest import make_config


def _z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_schedule_runtime(data_dir, *, active_task: bool = True) -> None:
    sched = data_dir / "schedule"
    sched.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    task_window = (
        (_z(now - timedelta(hours=1)), _z(now + timedelta(hours=1)))
        if active_task
        else (_z(now - timedelta(days=10)), _z(now - timedelta(days=9)))
    )
    planning = {
        "version": 1,
        "updated_at": _z(now),
        "satellites": [
            {"id": "sat-01", "code": "SAT-01", "name": "SAT-01 测试星", "enabled": True, "daily_min_link_s": 14400},
            {"id": "sat-02", "code": "SAT-02", "name": "SAT-02 测试星", "enabled": True, "daily_min_link_s": 14400},
        ],
        "tasks": [
            {
                "id": "task-a",
                "code": "T-001",
                "name": "SAT-01 测试任务",
                "satellite_id": "sat-01",
                "enabled": True,
                "priority": "P1",
                "earliest_start_utc": task_window[0],
                "latest_end_utc": task_window[1],
                "min_service_duration_s": 21600,
            },
            {
                "id": "task-b",
                "code": "T-002",
                "name": "SAT-02 过期任务",
                "satellite_id": "sat-02",
                "enabled": True,
                "priority": "P2",
                "earliest_start_utc": _z(now - timedelta(days=10)),
                "latest_end_utc": _z(now - timedelta(days=9)),
                "min_service_duration_s": 14400,
            },
            {
                "id": "task-c",
                "code": "T-003",
                "name": "停用任务",
                "satellite_id": "sat-02",
                "enabled": False,
                "priority": "P3",
                "earliest_start_utc": task_window[0],
                "latest_end_utc": task_window[1],
                "min_service_duration_s": 7200,
            },
        ],
    }
    resources = {
        "version": 1,
        "updated_at": _z(now),
        "stations": [
            {"id": "st-ksh", "code": "KSH", "name": "喀什", "enabled": True},
            {"id": "st-hs", "code": "HS", "name": "海事", "enabled": True},
        ],
        "antennas": [
            {"id": "ant-1", "station_id": "st-ksh", "enabled": True, "band_mode": "KAS"},
            {"id": "ant-2", "station_id": "st-ksh", "enabled": True, "band_mode": "KA"},
            {"id": "ant-3", "station_id": "st-hs", "enabled": True, "band_mode": "S"},
            {"id": "ant-4", "station_id": "st-hs", "enabled": False, "band_mode": "KA"},
        ],
    }
    (sched / "planning.json").write_text(json.dumps(planning, ensure_ascii=False), encoding="utf-8")
    (sched / "resources.json").write_text(json.dumps(resources, ensure_ascii=False), encoding="utf-8")


def _schedule_app(tmp_path, **cfg_overrides):
    data = dict(
        demo_mode=False,
        demo_as_of_utc=None,
        modules_enabled=["schedule"],
    )
    data.update(cfg_overrides)
    cfg = make_config(tmp_path, **data)
    return create_app(cfg, dist_dir=tmp_path / "no_dist")


def test_schedule_summary_and_artifact_when_active_task(tmp_path):
    cfg = make_config(tmp_path, demo_mode=False, demo_as_of_utc=None, modules_enabled=["schedule"])
    _write_schedule_runtime(cfg.data_dir, active_task=True)
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)

    overview = client.get("/api/v1/platform/overview").json()
    sched = next(m for m in overview["modules"] if m["module_id"] == "schedule")
    assert sched["status"] == "ok"
    summary = sched["summary"]
    assert "2 星 2 任务 2 站可用" in summary["headline"]
    assert "当前生效任务 1 个" in summary["headline"]
    kpis = {k["key"]: k["value"] for k in summary["kpis"]}
    assert kpis["enabled_satellites"] == 2
    assert kpis["enabled_tasks"] == 2  # 停用任务不计
    assert kpis["active_tasks"] == 1
    assert kpis["enabled_stations"] == 2
    assert kpis["enabled_antennas"] == 3  # 停用天线不计
    findings_text = " ".join(f["text"] for f in summary["findings"])
    assert "P1×1" in findings_text and "P2×1" in findings_text
    assert "T-001" in findings_text
    assert "喀什2面、海事1面" in findings_text

    artifact = client.get("/api/v1/platform/artifacts/schedule/schedule_state").json()
    assert artifact["name"] == "schedule_state"
    data = artifact["data"]
    assert data["counts"]["tasks_active_now"] == 1
    assert [t["code"] for t in data["tasks"]] == ["T-001", "T-002"]
    assert data["tasks"][0]["satellite"] == "SAT-01"
    assert "智能调度" in data["how_to"]


def test_schedule_summary_when_no_active_task(tmp_path):
    cfg = make_config(tmp_path, demo_mode=False, demo_as_of_utc=None, modules_enabled=["schedule"])
    _write_schedule_runtime(cfg.data_dir, active_task=False)
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)
    overview = client.get("/api/v1/platform/overview").json()
    summary = next(m for m in overview["modules"] if m["module_id"] == "schedule")["summary"]
    assert "当前无生效任务" in summary["headline"]
    assert any("当前时刻无生效任务" in f["text"] or "任务窗口已于" in f["text"] for f in summary["findings"])


def test_schedule_summary_unavailable_without_runtime_data(tmp_path):
    app = _schedule_app(tmp_path)
    client = TestClient(app)
    overview = client.get("/api/v1/platform/overview").json()
    sched = next(m for m in overview["modules"] if m["module_id"] == "schedule")
    assert sched["status"] == "unavailable"
    assert "尚无调度数据" in sched["summary"]["headline"]


def test_ai_context_includes_schedule_tasks_and_readonly_query_guidance(tmp_path):
    cfg = make_config(tmp_path, demo_mode=False, demo_as_of_utc=None, modules_enabled=["schedule"])
    _write_schedule_runtime(cfg.data_dir, active_task=False)
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)
    overview = client.get("/api/v1/platform/overview").json()
    snapshot = app.state.service.overview()

    assert route_intent("今天怎么调度任务") == ("schedule", ["schedule"])
    context, modules = build_context(
        snapshot, app.state.artifacts, module_ids=["schedule"], include_artifact_data=True
    )
    assert modules == ["schedule"]
    assert "多星调度" in context
    assert "T-001" in context
    assert "schedule/schedule_state" in context
    assert "卫星与建链" in context

    prompt = system_prompt("2026-12-24T00:00:00Z")
    assert "属于只读查询" in prompt
    assert "不要当作写操作拒绝" in prompt
    assert "操作咨询" in prompt
    assert "只读" in prompt and "不能修改计划" in prompt
    assert overview["modules"][0]["summary"]["module_id"] == "schedule"


def test_schedule_resources_artifact_groups_antennas(tmp_path):
    from pathlib import Path
    from app.modules.schedule.router import SEED_DIR
    cfg = make_config(tmp_path, demo_mode=False, demo_as_of_utc=None, modules_enabled=["schedule"])
    data_dir = Path(cfg.data_dir)
    schedule_dir = data_dir / "schedule"
    schedule_dir.mkdir(parents=True, exist_ok=True)
    for fn in ("resources.json", "planning.json"):
        (schedule_dir / fn).write_bytes((SEED_DIR / fn).read_bytes())
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)
    assert client.get("/api/v1/platform/overview").status_code == 200
    r = client.get("/api/v1/platform/artifacts/schedule/schedule_resources")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    assert len(blob) <= 2048
    assert data["ka_default"] and "20" in data["ka_default"]
    by_code = {s["code"]: s for s in data["stations"]}
    assert set(by_code) == {"KSH", "HS", "JMS", "HN"}
    total_ant = sum(s["antennas_total"] for s in data["stations"])
    assert total_ant == 14 and sum(s["antennas_enabled"] for s in data["stations"]) == 13
    assert sum(len(s["antennas"]) for s in data["stations"]) == 14
    assert any("停用" in a for a in by_code["JMS"]["antennas"])
