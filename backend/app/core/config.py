"""配置加载：.env（环境变量优先）+ config/platform.yaml，输出冻结的 PlatformConfig 与公开视图。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.contracts.platform import AppInfo, Features, PublicConfig
from app.core.timeutil import parse_utc

REPO_ROOT = Path(__file__).resolve().parents[3]


class ConfigError(ValueError):
    """配置不合法（启动失败）。"""


class StringSafeLoader(yaml.SafeLoader):
    """YAML 加载器：不把时间戳隐式转成 datetime，统一当字符串解析为 UTC。"""


StringSafeLoader.yaml_implicit_resolvers = {
    key: [(tag, regexp) for tag, regexp in value if tag != "tag:yaml.org,2002:timestamp"]
    for key, value in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def load_yaml(path: Path) -> Any:
    try:
        return yaml.load(path.read_text(encoding="utf-8"), Loader=StringSafeLoader)
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML 解析失败 {path.name}：{exc}") from exc


class Settings(BaseSettings):
    """环境变量 / .env（优先级高于 platform.yaml）。"""

    model_config = SettingsConfigDict(env_file=None, env_file_encoding="utf-8", extra="ignore")

    satops_env: str = "development"
    satops_data_dir: str = "backend/var"
    satops_demo_mode: bool | None = None
    satops_demo_as_of_utc: str | None = None
    weather_service_url: str = "http://127.0.0.1:8000"
    space_weather_service_url: str = "http://127.0.0.1:8101"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_s: float = 30.0
    strict_modules: bool = False
    # 上游数据源密钥（进程内直连上游；不填则彩云/和风/ DONKI 自动跳过，Open-Meteo/SWPC/GFZ/CelesTrak 免密钥）
    caiyun_token: str = ""
    qweather_key: str = ""
    qweather_host: str = ""
    donki_api_key: str = ""
    # Space-Track（可选；配置后主星/衰减参考星 GP 优先走 Space-Track，失败自动回退 CelesTrak）
    spacetrack_user: str = ""
    spacetrack_password: str = ""

    @field_validator("satops_demo_mode", mode="before")
    @classmethod
    def _blank_bool(cls, v: Any) -> Any:
        if isinstance(v, str) and v.strip() == "":
            return None
        return v

    @field_validator("satops_demo_as_of_utc", mode="before")
    @classmethod
    def _blank_str(cls, v: Any) -> Any:
        if isinstance(v, str) and v.strip() == "":
            return None
        return v


class PlatformConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    version: str
    snapshot_ttl_s: int = 30
    refresh_seconds: int = 30
    default_module: str = "weather"
    demo_mode: bool = False
    demo_as_of_utc: datetime | None = None
    modules_enabled: list[str] = Field(default_factory=list)
    features: dict[str, bool] = Field(default_factory=dict)
    data_dir: Path
    env: str = "development"
    weather_service_url: str = "http://127.0.0.1:8000"
    space_weather_service_url: str = "http://127.0.0.1:8101"
    llm_base_url: str = ""
    llm_api_key: str = Field(default="", repr=False)
    llm_model: str = ""
    llm_timeout_s: float = 30.0
    strict_modules: bool = False
    caiyun_token: str = Field(default="", repr=False)
    qweather_key: str = Field(default="", repr=False)
    qweather_host: str = ""
    donki_api_key: str = Field(default="", repr=False)
    spacetrack_user: str = Field(default="", repr=False)
    spacetrack_password: str = Field(default="", repr=False)

    @field_validator("demo_as_of_utc", mode="before")
    @classmethod
    def _parse_demo_clock(cls, v: Any) -> Any:
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return parse_utc(v)

    @model_validator(mode="after")
    def _demo_clock_required(self) -> "PlatformConfig":
        if self.demo_mode and self.demo_as_of_utc is None:
            raise ValueError(
                "演示模式已启用（SATOPS_DEMO_MODE=1），但未配置演示时钟 SATOPS_DEMO_AS_OF_UTC"
                "（格式 YYYY-MM-DDTHH:mm:ssZ）；请在 .env 中填写后重启"
            )
        return self

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def briefs_dir(self) -> Path:
        return self.data_dir / "briefs"

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url.strip() and self.llm_model.strip())

    @property
    def spacetrack_configured(self) -> bool:
        return bool(self.spacetrack_user.strip() and self.spacetrack_password)

    def public_view(self) -> PublicConfig:
        """只输出白名单字段，密钥永不出现。"""
        return PublicConfig(
            app=AppInfo(name=self.name, version=self.version),
            demo_mode=self.demo_mode,
            demo_as_of_utc=self.demo_as_of_utc,
            refresh_seconds=self.refresh_seconds,
            default_module=self.default_module,
            modules_enabled=list(self.modules_enabled),
            features=Features(assistant=bool(self.features.get("assistant", True))),
        )


def _read_platform_section(root: Path) -> dict[str, Any]:
    path = root / "config" / "platform.yaml"
    if not path.is_file():
        raise ConfigError(f"缺少平台配置文件：{path}")
    raw = load_yaml(path)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError("platform.yaml 结构不合法，应为 platform: {...}")
    section = raw.get("platform", raw)
    if not isinstance(section, dict):
        raise ConfigError("platform.yaml 的 platform 段必须是对象")
    return section


def load_config(root: Path = REPO_ROOT, settings: Settings | None = None) -> PlatformConfig:
    """环境变量 > platform.yaml > 代码默认值。"""
    if settings is None:
        settings = Settings(_env_file=str(root / ".env"))
    section = _read_platform_section(root)

    demo_mode = bool(section.get("demo_mode", False))
    if settings.satops_demo_mode is not None:
        demo_mode = bool(settings.satops_demo_mode)
    demo_raw = settings.satops_demo_as_of_utc or section.get("demo_as_of_utc")

    data_dir_text = settings.satops_data_dir or "backend/var"
    data_dir = Path(data_dir_text)
    if not data_dir.is_absolute():
        data_dir = (root / data_dir).resolve()

    modules_section = section.get("modules") or {}
    if isinstance(modules_section, dict):
        enabled = [str(m) for m in (modules_section.get("enabled") or [])]
    else:
        enabled = [str(m) for m in modules_section]
    features = {str(k): bool(v) for k, v in (section.get("features") or {}).items()}

    try:
        return PlatformConfig(
            name=str(section.get("name", "SOADS 运控辅助决策工作台")),
            version=str(section.get("version", "0.1.0")),
            snapshot_ttl_s=int(section.get("snapshot_ttl_s", 30)),
            refresh_seconds=int(section.get("refresh_seconds", 30)),
            default_module=str(section.get("default_module", "weather")),
            demo_mode=demo_mode,
            demo_as_of_utc=demo_raw,
            modules_enabled=enabled,
            features=features,
            data_dir=data_dir,
            env=settings.satops_env,
            weather_service_url=settings.weather_service_url,
            space_weather_service_url=settings.space_weather_service_url,
            caiyun_token=settings.caiyun_token.strip(),
            qweather_key=settings.qweather_key.strip(),
            qweather_host=settings.qweather_host.strip(),
            donki_api_key=settings.donki_api_key.strip(),
            spacetrack_user=settings.spacetrack_user.strip(),
            spacetrack_password=settings.spacetrack_password,
            llm_base_url=settings.llm_base_url.strip(),
            llm_api_key=settings.llm_api_key,
            llm_model=settings.llm_model.strip(),
            llm_timeout_s=settings.llm_timeout_s,
            strict_modules=settings.strict_modules,
        )
    except ValidationError as exc:
        raise ConfigError(str(exc)) from exc
