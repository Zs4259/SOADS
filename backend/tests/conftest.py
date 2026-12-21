from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core import timeutil
from app.core.config import PlatformConfig
from app.main import create_app

DEMO_AS_OF = "2026-12-21T01:00:00Z"


def make_config(tmp_path: Path, **overrides) -> PlatformConfig:
    data = dict(
        name="SOADS 运控辅助决策工作台",
        version="0.1.0",
        snapshot_ttl_s=30,
        refresh_seconds=30,
        default_module="weather",
        demo_mode=True,
        demo_as_of_utc=DEMO_AS_OF,
        modules_enabled=["weather"],
        features={"assistant": True},
        data_dir=tmp_path / "var",
    )
    data.update(overrides)
    return PlatformConfig(**data)


@pytest.fixture(autouse=True)
def _reset_demo_clock():
    yield
    timeutil.set_demo_clock(None)


@pytest.fixture
def demo_config(tmp_path):
    return make_config(tmp_path)


@pytest.fixture
def demo_app(demo_config, tmp_path):
    return create_app(demo_config, dist_dir=tmp_path / "no_dist")


@pytest.fixture
def client(demo_app):
    return TestClient(demo_app)
