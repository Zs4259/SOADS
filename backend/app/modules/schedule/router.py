"""把模块 B 的独立 FastAPI 应用挂到 SOADS 底座的 ``/api/v1/schedule`` 下。

模块 B 的前端与初始数据都在本目录内的 ``bmodule/`` 中；运行时数据按底座约定
放到 ``backend/var/schedule/``（首次启动从 ``bmodule/data`` 播种），避免模块
目录被运行期写入弄脏，便于整个模块文件夹随 Git 更新。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from fastapi import APIRouter
from fastapi.routing import Mount

from app.core.config import REPO_ROOT

from .bmodule.backend.app.main import create_app as _create_module_b_app

B_ROOT = Path(__file__).resolve().parent / "bmodule"
SEED_DIR = B_ROOT / "data"
SEED_FILES = ("resources.json", "planning.json", "weather.json", "schedule_history.sqlite3")


def _runtime_dir() -> Path:
    configured = Path(os.environ.get("SATOPS_DATA_DIR", "backend/var"))
    if not configured.is_absolute():
        configured = REPO_ROOT / configured
    return (configured / "schedule").resolve()


def _seed_runtime_data(runtime_dir: Path) -> None:
    runtime_dir.mkdir(parents=True, exist_ok=True)
    for name in SEED_FILES:
        source = SEED_DIR / name
        target = runtime_dir / name
        if source.is_file() and not target.exists():
            shutil.copy2(source, target)


_runtime = _runtime_dir()
_seed_runtime_data(_runtime)
os.environ.setdefault("SATMODB_DATA_FILE", str(_runtime / "resources.json"))
os.environ.setdefault("SATMODB_PLANNING_FILE", str(_runtime / "planning.json"))
os.environ.setdefault("SATMODB_HISTORY_DB", str(_runtime / "schedule_history.sqlite3"))

router = APIRouter()
router.routes.append(Mount("/", app=_create_module_b_app()))
