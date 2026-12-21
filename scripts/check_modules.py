"""前后端模块目录一致性检查（仓库根执行：python scripts/check_modules.py）。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ID_RE = re.compile(r"^[a-z0-9_]+$")


def _module_dirs(base: Path) -> set[str]:
    if not base.is_dir():
        return set()
    return {
        p.name
        for p in base.iterdir()
        if p.is_dir() and not p.name.startswith("_") and p.name != "__pycache__"
    }


def check(root: Path = ROOT) -> list[str]:
    """返回错误列表；空列表表示通过。"""
    errors: list[str] = []
    backend_base = root / "backend" / "app" / "modules"
    frontend_base = root / "frontend" / "src" / "modules"
    backend = _module_dirs(backend_base)
    frontend = _module_dirs(frontend_base)

    if not backend and not frontend:
        errors.append("未发现任何业务模块（backend/app/modules 与 frontend/src/modules 均为空）")
        return errors

    for name in sorted(backend - frontend):
        errors.append(f"后端模块 {name} 缺少前端目录 frontend/src/modules/{name}/index.tsx")
    for name in sorted(frontend - backend):
        errors.append(f"前端模块 {name} 缺少后端目录 backend/app/modules/{name}/")

    for name in sorted(backend & frontend):
        if not ID_RE.fullmatch(name):
            errors.append(f"模块目录名 {name!r} 不符合 ^[a-z0-9_]+$")
        if not (backend_base / name / "__init__.py").is_file():
            errors.append(f"后端模块 {name} 缺少 __init__.py")
        if not (frontend_base / name / "index.tsx").is_file():
            errors.append(f"前端模块 {name} 缺少 index.tsx")
    return errors


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass
    errors = check()
    if errors:
        print("模块一致性检查失败：")
        for err in errors:
            print(f" - {err}")
        return 1
    names = sorted(_module_dirs(ROOT / "backend" / "app" / "modules"))
    print("模块一致性检查通过：" + ", ".join(names))
    return 0


if __name__ == "__main__":
    sys.exit(main())
