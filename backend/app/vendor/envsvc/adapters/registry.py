"""按配置装配适配器。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..settings import Settings
from ..ports.space import SpaceWeatherSource
from ..ports.weather import WeatherSource
from .brightsky import BrightSkyAdapter
from .caiyun import CaiyunAdapter
from .donki import DonkiAdapter
from .http import JsonHttpClient
from .jma import JmaAdapter
from .met_norway import MetNorwayAdapter
from .mock import MockSpaceAdapter, MockWeatherAdapter
from .nws import NwsAdapter
from .open_meteo import OpenMeteoAdapter
from .qweather import QWeatherAdapter
from .swpc import SwpcAdapter


@dataclass
class SourceRegistry:
    weather: dict[str, WeatherSource]
    space: dict[str, SpaceWeatherSource]

    async def aclose(self) -> None:
        seen: set[int] = set()
        for adapter in list(self.weather.values()) + list(self.space.values()):
            if id(adapter) in seen:
                continue
            seen.add(id(adapter))
            close = getattr(adapter, "aclose", None)
            if close is not None:
                await close()


def _rate(rate_limits: dict[str, Any], source: str) -> tuple[float, int | None]:
    config = rate_limits.get(source) or {}
    return float(config.get("rate_per_s", 5.0)), config.get("capacity")


def build_registry(settings: Settings, sources_config: dict[str, Any]) -> SourceRegistry:
    weather: dict[str, WeatherSource] = {}
    space: dict[str, SpaceWeatherSource] = {}
    rate_limits = sources_config.get("rate_limits") or {}

    # mock 始终可用，便于 `sources=mock_weather` 调试与离线演示
    weather["mock_weather"] = MockWeatherAdapter()
    space["mock_space"] = MockSpaceAdapter()

    if not settings.offline:
        om_rate, om_capacity = _rate(rate_limits, "open_meteo")
        om_http = JsonHttpClient(
            source_id="open_meteo",
            timeout_s=settings.http_timeout_s,
            retries=settings.http_retries,
            user_agent=settings.user_agent,
            rate_per_s=om_rate,
            capacity=om_capacity,
        )
        weather["open_meteo"] = OpenMeteoAdapter(
            om_http,
            base_url=settings.open_meteo_base_url,
            model=settings.open_meteo_model,
        )

        met_rate, met_capacity = _rate(rate_limits, "met_norway")
        met_http = JsonHttpClient(
            source_id="met_norway",
            timeout_s=settings.http_timeout_s,
            retries=settings.http_retries,
            # MET Norway 要求可识别的 UA；不要用浏览器 UA 伪装。
            user_agent=settings.met_norway_user_agent,
            rate_per_s=met_rate,
            capacity=met_capacity,
        )
        weather["met_norway"] = MetNorwayAdapter(
            met_http,
            base_url=settings.met_norway_base_url,
        )

        bs_rate, bs_capacity = _rate(rate_limits, "brightsky")
        bs_http = JsonHttpClient(
            source_id="brightsky",
            timeout_s=settings.http_timeout_s,
            retries=settings.http_retries,
            user_agent=settings.user_agent,
            rate_per_s=bs_rate,
            capacity=bs_capacity,
        )
        weather["brightsky"] = BrightSkyAdapter(
            bs_http,
            base_url=settings.brightsky_base_url,
        )

        jma_rate, jma_capacity = _rate(rate_limits, "jma")
        jma_http = JsonHttpClient(
            source_id="jma",
            timeout_s=settings.http_timeout_s,
            retries=settings.http_retries,
            user_agent=settings.user_agent,
            rate_per_s=jma_rate,
            capacity=jma_capacity,
        )
        weather["jma"] = JmaAdapter(
            jma_http,
            base_url=settings.jma_base_url,
        )

        nws_rate, nws_capacity = _rate(rate_limits, "nws")
        nws_http = JsonHttpClient(
            source_id="nws",
            timeout_s=settings.http_timeout_s,
            retries=settings.http_retries,
            user_agent=settings.nws_user_agent,
            rate_per_s=nws_rate,
            capacity=nws_capacity,
        )
        weather["nws"] = NwsAdapter(
            nws_http,
            base_url=settings.nws_base_url,
        )

        swpc_rate, swpc_capacity = _rate(rate_limits, "swpc")
        swpc_http = JsonHttpClient(
            source_id="swpc",
            timeout_s=settings.http_timeout_s,
            retries=settings.http_retries,
            user_agent=settings.user_agent,
            rate_per_s=swpc_rate,
            capacity=swpc_capacity,
        )
        space["swpc"] = SwpcAdapter(
            swpc_http,
            base_url=settings.swpc_base_url,
            alert_max_age_s=float(
                (sources_config.get("space") or {}).get("alert_max_age_s", 86400)
            ),
        )

        if settings.donki_api_key:
            donki_rate, donki_capacity = _rate(rate_limits, "donki")
            donki_http = JsonHttpClient(
                source_id="donki",
                timeout_s=settings.http_timeout_s,
                retries=settings.http_retries,
                user_agent=settings.user_agent,
                rate_per_s=donki_rate,
                capacity=donki_capacity,
            )
            space["donki"] = DonkiAdapter(
                donki_http,
                base_url=settings.donki_base_url,
                api_key=settings.donki_api_key.strip(),
                lookback_days=int(
                    (sources_config.get("space") or {}).get(
                        "donki_lookback_days", 7
                    )
                ),
            )

        if settings.caiyun_token:
            caiyun_rate, caiyun_capacity = _rate(rate_limits, "caiyun")
            caiyun_http = JsonHttpClient(
                source_id="caiyun",
                timeout_s=settings.http_timeout_s,
                retries=settings.http_retries,
                user_agent=settings.user_agent,
                rate_per_s=caiyun_rate,
                capacity=caiyun_capacity,
            )
            weather["caiyun"] = CaiyunAdapter(
                caiyun_http,
                token=settings.caiyun_token.strip(),
            )

        if settings.qweather_key and settings.qweather_host:
            qweather_rate, qweather_capacity = _rate(rate_limits, "qweather")
            qweather_http = JsonHttpClient(
                source_id="qweather",
                timeout_s=settings.http_timeout_s,
                retries=settings.http_retries,
                user_agent=settings.user_agent,
                rate_per_s=qweather_rate,
                capacity=qweather_capacity,
            )
            weather["qweather"] = QWeatherAdapter(
                qweather_http,
                host=settings.qweather_host.strip(),
                key=settings.qweather_key.strip(),
            )

    return SourceRegistry(weather=weather, space=space)
