from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.core.config import (
    REPO_ROOT,
    ConfigError,
    PlatformConfig,
    Settings,
    load_config,
)
from app.core.timeutil import parse_utc

from conftest import DEMO_AS_OF


def test_env_overrides_yaml_and_public_view_is_whitelisted(tmp_path):
    settings = Settings(
        _env_file=None,
        satops_demo_mode=True,
        satops_demo_as_of_utc=DEMO_AS_OF,
        satops_data_dir=str(tmp_path / "var"),
        llm_base_url="https://llm.example/v1",
        llm_api_key="sk-super-secret-key",
        llm_model="demo-model",
    )
    cfg = load_config(root=REPO_ROOT, settings=settings)
    assert cfg.demo_mode is True
    assert cfg.demo_as_of_utc == parse_utc(DEMO_AS_OF)
    assert cfg.data_dir == tmp_path / "var"
    assert cfg.llm_configured is True
    assert cfg.features.get("assistant") is True

    view = cfg.public_view().model_dump(mode="json")
    assert set(view.keys()) == {
        "app",
        "demo_mode",
        "demo_as_of_utc",
        "refresh_seconds",
        "default_module",
        "modules_enabled",
        "features",
    }
    assert view["app"] == {"name": "SOADS 运控辅助决策工作台", "version": "0.1.0"}
    assert view["demo_as_of_utc"] == DEMO_AS_OF
    text = json.dumps(view, ensure_ascii=False).lower()
    assert "secret" not in text
    assert "sk-super-secret-key" not in text
    assert "llm" not in text
    assert "sk-super-secret-key" not in repr(cfg)


def test_demo_mode_without_clock_fails(tmp_path):
    settings = Settings(
        _env_file=None,
        satops_demo_mode=True,
        satops_demo_as_of_utc=None,
        satops_data_dir=str(tmp_path / "var"),
    )
    with pytest.raises(ConfigError) as exc:
        load_config(root=REPO_ROOT, settings=settings)
    assert "SATOPS_DEMO_AS_OF_UTC" in str(exc.value)

    with pytest.raises(ValidationError):
        PlatformConfig(
            name="x",
            version="0.1.0",
            demo_mode=True,
            demo_as_of_utc=None,
            data_dir=tmp_path / "var",
        )


def test_env_demo_mode_zero_overrides_yaml_true(tmp_path):
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    (root / "config" / "platform.yaml").write_text(
        "platform:\n"
        "  name: 测试平台\n"
        "  version: '0.2.0'\n"
        "  demo_mode: true\n"
        "  demo_as_of_utc: '2026-12-21T01:00:00Z'\n"
        "  modules:\n"
        "    enabled: [weather]\n"
        "  features:\n"
        "    assistant: true\n",
        encoding="utf-8",
    )
    # yaml 中的演示时钟字符串按 UTC 解析
    cfg_yaml = load_config(
        root=root,
        settings=Settings(
            _env_file=None,
            satops_demo_mode=None,
            satops_data_dir=str(tmp_path / "var"),
        ),
    )
    assert cfg_yaml.demo_mode is True
    assert cfg_yaml.demo_as_of_utc == parse_utc(DEMO_AS_OF)
    assert cfg_yaml.version == "0.2.0"
    assert cfg_yaml.modules_enabled == ["weather"]

    # 环境变量优先于 yaml
    cfg_env = load_config(
        root=root,
        settings=Settings(
            _env_file=None,
            satops_demo_mode=False,
            satops_data_dir=str(tmp_path / "var"),
        ),
    )
    assert cfg_env.demo_mode is False


def test_missing_platform_yaml_raises(tmp_path):
    with pytest.raises(ConfigError):
        load_config(
            root=tmp_path,
            settings=Settings(_env_file=None, satops_data_dir=str(tmp_path / "var")),
        )
