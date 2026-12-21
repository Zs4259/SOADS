"""导出 OpenAPI 契约到仓库根 openapi.json（仓库根执行：python scripts/export_openapi.py）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def export(output: Path | None = None) -> Path:
    from app.core.config import PlatformConfig
    from app.main import create_app

    # 使用不依赖 .env / 演示时钟的确定性配置，保证任何机器导出一致
    config = PlatformConfig(
        name="SOADS 运控辅助决策工作台",
        version="0.1.0",
        demo_mode=False,
        modules_enabled=["weather", "schedule", "orbit"],
        features={"assistant": True},
        data_dir=BACKEND / "var",
        snapshot_ttl_s=30,
        refresh_seconds=30,
        default_module="weather",
    )
    app = create_app(config)
    spec = app.openapi()
    target = output or (ROOT / "openapi.json")
    target.write_text(
        json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return target


if __name__ == "__main__":
    result = export()
    print(f"已导出 OpenAPI：{result}")
