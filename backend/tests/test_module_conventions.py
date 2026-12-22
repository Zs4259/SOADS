from __future__ import annotations

import json
import math
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import REPO_ROOT

ISO_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
BANNED_TIME_KEYS = {"time", "date", "created_at", "updated_at", "timestamp"}


def walk(value, path="$"):
    """遍历 JSON 值并返回 (path, value) 迭代器（含 dict/list 本身）。"""
    yield path, value
    if isinstance(value, dict):
        for key, item in value.items():
            yield from walk(item, f"{path}.{key}")
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            yield from walk(item, f"{path}[{idx}]")


def assert_json_contract(payload, label: str) -> None:
    # 不允许 NaN / Infinity
    text = json.dumps(payload, allow_nan=False)
    assert text
    for path, value in walk(payload):
        if isinstance(value, float):
            assert math.isfinite(value), f"{label} {path} 含非有限数"
        if isinstance(value, dict):
            for key, item in value.items():
                if key in BANNED_TIME_KEYS:
                    raise AssertionError(f"{label} {path}.{key} 使用了无 _utc 后缀的禁用时间字段名")
                if key.endswith("_utc") and item is not None:
                    assert isinstance(item, str) and ISO_Z.match(item), (
                        f"{label} {path}.{key}={item!r} 不是 YYYY-MM-DDTHH:MM:SSZ"
                    )


def test_responses_respect_time_and_json_contract(client):
    endpoints = [
        "/api/v1/platform/config",
        "/api/v1/platform/status",
        "/api/v1/platform/catalog",
        "/api/v1/platform/overview",
        "/api/v1/platform/alerts",
        "/api/v1/platform/artifacts/weather/summary",
        "/api/v1/platform/logs",
        "/api/v1/platform/endpoints",
        "/api/v1/weather/overview",
        "/api/v1/weather/series",
        "/api/v1/weather/series?station_id=ST-HN&metric=rain_fade",
        "/api/v1/weather/radar/frames",
        "/api/v1/platform/assistant/capabilities",
    ]
    for path in endpoints:
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert_json_contract(resp.json(), path)

    brief = client.post("/api/v1/platform/assistant/brief")
    assert brief.status_code == 200
    assert_json_contract(brief.json(), "/assistant/brief")


def test_overview_summary_and_alert_contracts(client):
    overview = client.get("/api/v1/platform/overview").json()
    assert overview["modules"], "至少应有 weather 模块"
    for mod in overview["modules"]:
        summary = mod["summary"]
        assert summary["module_id"] == mod["module_id"]
        assert summary["status"] in {"ok", "degraded", "unavailable"}
        assert 1 <= len(summary["headline"]) <= 80
        assert len(summary.get("kpis", [])) <= 6
        assert len(summary.get("findings", [])) <= 5
        assert len(summary.get("recommendations", [])) <= 5
        if summary["status"] == "ok":
            window = summary["window"]
            assert window
            assert window["end_utc"] > window["start_utc"]
    for alert in overview["alerts"]:
        assert alert["id"].startswith(alert["module_id"] + ":")
        assert alert["valid_to_utc"] > alert["valid_from_utc"]
        assert alert["deep_link"].startswith(f"/m/{alert['module_id']}")
        for key, value in alert["metrics"].items():
            assert isinstance(value, (int, float)) and not isinstance(value, bool)


def test_no_cross_module_imports():
    backend_modules = REPO_ROOT / "backend" / "app" / "modules"
    for mod_dir in sorted(p for p in backend_modules.iterdir() if p.is_dir() and not p.name.startswith("_")):
        for py_file in mod_dir.rglob("*.py"):
            text = py_file.read_text(encoding="utf-8")
            for match in re.finditer(r"^\s*(?:from|import)\s+app\.modules\.([a-z0-9_]+)", text, re.M):
                assert match.group(1) == mod_dir.name, (
                    f"{py_file} 跨模块导入了 app.modules.{match.group(1)}"
                )

    frontend_modules = REPO_ROOT / "frontend" / "src" / "modules"
    if frontend_modules.is_dir():
        for mod_dir in sorted(p for p in frontend_modules.iterdir() if p.is_dir() and not p.name.startswith("_")):
            for ts_file in [*mod_dir.rglob("*.ts"), *mod_dir.rglob("*.tsx")]:
                text = ts_file.read_text(encoding="utf-8")
                for match in re.finditer(r"""from\s+["']@/modules/([a-z0-9_]+)""", text):
                    assert match.group(1) == mod_dir.name, f"{ts_file} 跨模块导入了 @/modules/{match.group(1)}"
                for match in re.finditer(r"""from\s+["']\.\./\.\./modules/([a-z0-9_]+)""", text):
                    assert match.group(1) == mod_dir.name, f"{ts_file} 跨模块导入了 modules/{match.group(1)}"


def test_module_docs_and_config_exist():
    backend_modules = REPO_ROOT / "backend" / "app" / "modules"
    for mod_dir in sorted(p for p in backend_modules.iterdir() if p.is_dir() and not p.name.startswith("_")):
        assert (REPO_ROOT / "docs" / "modules" / f"{mod_dir.name}.md").is_file(), (
            f"模块 {mod_dir.name} 缺少 docs/modules/{mod_dir.name}.md 模块卡"
        )
        assert (REPO_ROOT / "config" / "modules" / f"{mod_dir.name}.yaml").is_file(), (
            f"模块 {mod_dir.name} 缺少 config/modules/{mod_dir.name}.yaml"
        )


def test_no_raw_hex_colors_in_modules_and_pages():
    """模块与业务页面禁止裸色值（hex/rgb），只能使用设计令牌或 chartTheme 导出。"""
    hex_re = re.compile(r"#[0-9a-fA-F]{3,8}\b")
    roots = [
        REPO_ROOT / "frontend" / "src" / "modules",
        REPO_ROOT / "frontend" / "src" / "platform" / "pages",
        REPO_ROOT / "frontend" / "src" / "platform" / "ui",
        REPO_ROOT / "frontend" / "src" / "platform" / "shell",
    ]
    for base in roots:
        if not base.is_dir():
            continue
        for file in [*base.rglob("*.tsx"), *base.rglob("*.ts")]:
            if file.name.endswith(".test.ts") or file.name.endswith(".test.tsx"):
                continue
            text = file.read_text(encoding="utf-8")
            assert not hex_re.search(text), f"{file} 出现裸色值：{hex_re.search(text).group(0)}"
            assert "rgb(" not in text and "rgba(" not in text, f"{file} 出现裸 rgb 色值"


def test_health_of_failed_module_and_duplicate_discovery_is_isolated():
    # 注册器校验已由 test_registry 覆盖；这里验证 status 对 health 异常的降级
    from fastapi import APIRouter

    from app.core.module import Module
    from app.core.registry import ModuleRegistry
    from app.core.artifacts import ArtifactStore
    from app.platform.service import PlatformService
    from app.core.catalog import load_catalog

    from conftest import make_config
    import tempfile

    tmp = Path(tempfile.mkdtemp())

    def bad_health():
        raise RuntimeError("health down")

    registry = ModuleRegistry()
    registry.modules["weather"] = Module(
        id="weather",
        title="气象态势",
        owner="A",
        version="0.1.0",
        router=APIRouter(),
        health=bad_health,
    )
    registry.failures["broken"] = "导入失败：RuntimeError: boom"
    cfg = make_config(tmp)
    service = PlatformService(
        cfg, registry, load_catalog(), ArtifactStore(cfg.artifacts_dir, registry.is_registered)
    )
    status = service.status()
    assert status.status == "degraded"
    assert status.modules[0].status == "error"
    assert status.modules[0].health == {"error": "RuntimeError"}
    assert status.failures[0].name == "broken"

    app = __import__("app.main", fromlist=["create_app"]).create_app(cfg, dist_dir=tmp / "nodist")
    client = TestClient(app)
    assert client.get("/api/v1/platform/status").status_code == 200
