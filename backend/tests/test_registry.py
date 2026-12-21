from __future__ import annotations

import sys
import textwrap
import time
import uuid
from pathlib import Path

import pytest
from fastapi import APIRouter

from app.core.module import Module
from app.core.registry import (
    ModuleLoadError,
    ModuleRegistry,
    ProviderTimeout,
    run_providers,
    validate_module_candidate,
)

VALID_BODY = """
from fastapi import APIRouter
from app.core.module import Module

router = APIRouter()


@router.get("/ping")
def ping():
    return {{"ok": True}}


MODULE = Module(id="{module_id}", title="测试模块", owner="T", version="0.1.0", router=router)
"""


def _write_pkg(tmp_path: Path, files: dict[str, str]) -> str:
    pkg = f"tm_{uuid.uuid4().hex[:8]}"
    base = tmp_path / pkg
    base.mkdir()
    (base / "__init__.py").write_text("", encoding="utf-8")
    for name, body in files.items():
        d = base / name
        d.mkdir()
        (d / "__init__.py").write_text(textwrap.dedent(body), encoding="utf-8")
    return pkg


@pytest.fixture
def package_factory(tmp_path):
    created: list[str] = []

    def factory(files: dict[str, str]) -> str:
        pkg = _write_pkg(tmp_path, files)
        if str(tmp_path) not in sys.path:
            sys.path.insert(0, str(tmp_path))
        created.append(pkg)
        return pkg

    yield factory
    for pkg in created:
        for key in [k for k in sys.modules if k == pkg or k.startswith(pkg + ".")]:
            sys.modules.pop(key, None)
    if str(tmp_path) in sys.path:
        sys.path.remove(str(tmp_path))


def test_discovers_valid_modules_sorted(package_factory):
    pkg = package_factory(
        {
            "beta": VALID_BODY.format(module_id="beta"),
            "alpha": VALID_BODY.format(module_id="alpha"),
        }
    )
    registry = ModuleRegistry()
    registry.discover(package=pkg)
    assert registry.failures == {}
    assert registry.ids() == ["alpha", "beta"]
    assert registry.is_registered("alpha")
    assert registry.get("alpha").title == "测试模块"


def test_enabled_filter_skips_disabled(package_factory):
    pkg = package_factory(
        {
            "alpha": VALID_BODY.format(module_id="alpha"),
            "beta": VALID_BODY.format(module_id="beta"),
        }
    )
    registry = ModuleRegistry()
    registry.discover(enabled=["beta"], package=pkg)
    assert registry.ids() == ["beta"]
    assert registry.failures == {}


def test_import_error_isolated_and_strict_raises(package_factory):
    pkg = package_factory(
        {
            "good": VALID_BODY.format(module_id="good"),
            "broken": "raise RuntimeError('boom on import')\n",
        }
    )
    registry = ModuleRegistry()
    registry.discover(package=pkg)
    assert registry.ids() == ["good"]
    assert "broken" in registry.failures
    assert "RuntimeError" in registry.failures["broken"]

    strict_registry = ModuleRegistry()
    with pytest.raises(ModuleLoadError):
        strict_registry.discover(package=pkg, strict=True)


def test_invalid_candidates_recorded_and_isolated(package_factory):
    pkg = package_factory(
        {
            "good": VALID_BODY.format(module_id="good"),
            "mismatch": VALID_BODY.format(module_id="other"),
            "Bad_Id": VALID_BODY.format(module_id="Bad_Id"),
            "nomodule": "VALUE = 1\n",
            "platform": VALID_BODY.format(module_id="platform"),
            "badroute": """
from fastapi import APIRouter
from app.core.module import Module

router = APIRouter()


@router.get("/api/v1/platform/hack")
def hack():
    return {}


MODULE = Module(id="badroute", title="坏路由", owner="T", version="0.1.0", router=router)
""",
        }
    )
    registry = ModuleRegistry()
    registry.discover(package=pkg)
    assert registry.ids() == ["good"]
    assert "必须与目录名" in registry.failures["mismatch"]
    assert "不符合模块 ID 规则" in registry.failures["Bad_Id"]
    assert "缺少 MODULE" in registry.failures["nomodule"]
    assert "platform" in registry.failures["platform"]
    assert "不得占用" in registry.failures["badroute"]


def test_validate_module_candidate_duplicate():
    router = APIRouter()
    module = Module(id="a", title="A", owner="T", version="0.1.0", router=router)
    assert validate_module_candidate(module, "a", set()) is None
    error = validate_module_candidate(module, "a", {"a"})
    assert error is not None and "重复" in error


def test_run_providers_timeout_and_exception_isolation():
    def slow():
        time.sleep(0.5)
        return "late"

    def fast():
        return 42

    def broken():
        raise RuntimeError("bad")

    started = time.monotonic()
    results = run_providers({"slow": slow, "fast": fast, "broken": broken}, timeout_s=0.05)
    elapsed = time.monotonic() - started
    assert elapsed < 0.4
    assert results["fast"] == 42
    assert isinstance(results["slow"], ProviderTimeout)
    assert isinstance(results["broken"], RuntimeError)
    assert run_providers({}, timeout_s=0.1) == {}
