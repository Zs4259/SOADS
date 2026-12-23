"""服务配置：环境变量优先，路径相对 env_service/ 解析。"""
from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        env_prefix="ENVSVC_",
        case_sensitive=False,
        extra="ignore",
    )

    host: str = "127.0.0.1"
    port: int = 8101
    root_path: str = ""

    offline: bool = False
    enable_scheduler: bool = True

    db_path: Path = Path("data/envsvc.db")
    history_db_path: Path = Path("data/history_staging.db")
    log_dir: Path = Path("logs")
    sources_config: Path = Path("config/sources.yaml")
    thresholds_config: Path = Path("config/thresholds.yaml")

    http_timeout_s: float = 8.0
    http_retries: int = 1
    request_timeout_s: float = 15.0

    cors_origins: str = "http://127.0.0.1:8000,http://localhost:8000,http://127.0.0.1:8001,http://localhost:8001"

    open_meteo_base_url: str = "https://api.open-meteo.com/v1"
    open_meteo_model: str | None = None
    swpc_base_url: str = "https://services.swpc.noaa.gov"
    donki_base_url: str = "https://api.nasa.gov/DONKI"
    met_norway_base_url: str = (
        "https://api.met.no/weatherapi/locationforecast/2.0/compact"
    )
    brightsky_base_url: str = "https://api.brightsky.dev"
    jma_base_url: str = "https://www.jma.go.jp/bosai"
    nws_base_url: str = "https://api.weather.gov"
    # NWS 要求可识别的 User-Agent，并建议带联系方式；不需要 API Key。
    nws_user_agent: str = "env-gateway/0.1 (contact: local)"

    caiyun_token: str | None = None
    qweather_key: str | None = None
    qweather_host: str | None = None
    donki_api_key: str | None = None

    # CMA/CIMISS 气象大数据接口（实名账号 + 数据订单；免费仅 7 天试用）
    cma_api_base_url: str = "http://api.data.cma.cn:8090/api"
    cma_user_id: str | None = None
    cma_password: str | None = None
    cma_appid: str | None = None
    cma_appsecret: str | None = None
    cma_data_code: str = "SURF_CHN_MUL_HOR_3H"

    # MET Norway 会拒绝包含 example.com 的 UA；默认用可识别的本地标识，
    # 正式部署请通过 ENVSVC_MET_NORWAY_USER_AGENT 填写真实联系地址。
    met_norway_user_agent: str = "env-gateway/0.1 (contact: local)"
    user_agent: str = "env-gateway/0.1"

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    def resolve(self, path: Path) -> Path:
        return path if path.is_absolute() else BASE_DIR / path

    @property
    def db_file(self) -> Path:
        return self.resolve(self.db_path)

    @property
    def history_db_file(self) -> Path:
        return self.resolve(self.history_db_path)

    @property
    def log_path(self) -> Path:
        return self.resolve(self.log_dir)

    @property
    def sources_file(self) -> Path:
        return self.resolve(self.sources_config)

    @property
    def thresholds_file(self) -> Path:
        return self.resolve(self.thresholds_config)
