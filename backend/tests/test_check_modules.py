from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_script():
    path = ROOT / "scripts" / "check_modules.py"
    spec = importlib.util.spec_from_file_location("check_modules_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_repo_modules_consistent():
    script = load_script()
    assert script.check(ROOT) == []


def test_script_runs_from_cli():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_modules.py")],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "通过" in proc.stdout
    assert "weather" in proc.stdout


def test_detects_missing_side_and_files(tmp_path):
    script = load_script()
    (tmp_path / "backend" / "app" / "modules" / "alpha").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "modules" / "alpha" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "frontend" / "src" / "modules" / "beta").mkdir(parents=True)
    (tmp_path / "frontend" / "src" / "modules" / "beta" / "index.tsx").write_text("", encoding="utf-8")

    errors = script.check(tmp_path)
    joined = "\n".join(errors)
    assert "alpha" in joined and "缺少前端目录" in joined
    assert "beta" in joined and "缺少后端目录" in joined

    # 补上另一边但缺文件
    (tmp_path / "frontend" / "src" / "modules" / "alpha").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "modules" / "beta").mkdir(parents=True)
    errors2 = script.check(tmp_path)
    joined2 = "\n".join(errors2)
    assert "缺少 index.tsx" in joined2
    assert "缺少 __init__.py" in joined2


def test_detects_empty_and_invalid_names(tmp_path):
    script = load_script()
    (tmp_path / "backend" / "app" / "modules").mkdir(parents=True)
    (tmp_path / "frontend" / "src" / "modules").mkdir(parents=True)
    assert script.check(tmp_path)  # 空目录集合 → 报错

    bad = "Bad-Name"
    (tmp_path / "backend" / "app" / "modules" / bad).mkdir()
    (tmp_path / "backend" / "app" / "modules" / bad / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "frontend" / "src" / "modules" / bad).mkdir()
    (tmp_path / "frontend" / "src" / "modules" / bad / "index.tsx").write_text("", encoding="utf-8")
    errors = script.check(tmp_path)
    assert any("^[a-z0-9_]+$" in e for e in errors)
