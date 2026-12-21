"""平台快照服务：摘要/告警一次聚合 + TTL 缓存，首页、告警中心、AI 共用。"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from app.contracts.catalog import Catalog
from app.contracts.platform import (
    AlertsResponse,
    ModuleFailure,
    ModuleStatusItem,
    OverviewResponse,
    PlatformStatus,
    PublicConfig,
)
from app.core.alerts import collect_alerts, count_by_severity, filter_alerts
from app.core.artifacts import ArtifactStore
from app.core.cache import TTLCache
from app.core.catalog import CatalogStore
from app.core.config import PlatformConfig
from app.core.module import build_context
from app.core.registry import ModuleRegistry
from app.core.summary import collect_summaries
from app.core.timeutil import now_utc


class PlatformService:
    def __init__(
        self,
        config: PlatformConfig,
        registry: ModuleRegistry,
        catalog_store: CatalogStore,
        artifact_store: ArtifactStore,
        cache: TTLCache | None = None,
    ) -> None:
        self.config = config
        self.registry = registry
        self.catalog_store = catalog_store
        self.artifacts = artifact_store
        self.cache = cache or TTLCache()
        self._lock = threading.Lock()

    def public_config(self) -> PublicConfig:
        return self.config.public_view()

    def catalog(self) -> Catalog:
        return self.catalog_store.catalog

    def status(self) -> PlatformStatus:
        now = now_utc()
        items: list[ModuleStatusItem] = []
        for module in self.registry.modules.values():
            caps: list[str] = []
            if module.summary is not None:
                caps.append("summary")
            if module.alerts is not None:
                caps.append("alerts")
            health: dict | None = None
            ok = True
            if module.health is not None:
                caps.append("health")
                try:
                    result = module.health()
                    health = result if isinstance(result, dict) else {"result": result}
                except Exception as exc:  # noqa: BLE001 - 健康检查失败降级记录
                    ok = False
                    health = {"error": type(exc).__name__}
            items.append(
                ModuleStatusItem(
                    module_id=module.id,
                    title=module.title,
                    owner=module.owner,
                    version=module.version,
                    status="ok" if ok else "error",
                    capabilities=caps,
                    health=health,
                )
            )
        failures = [ModuleFailure(name=k, reason=v) for k, v in self.registry.failures.items()]
        return PlatformStatus(
            status="ok" if not failures else "degraded",
            version=self.config.version,
            api_version="v1",
            generated_at_utc=now,
            demo_mode=self.config.demo_mode,
            modules=items,
            failures=failures,
        )

    def snapshot(self, force: bool = False) -> OverviewResponse:
        """平台快照：TTL 缓存（snapshot_ttl_s），并发聚合摘要与有效告警。"""
        if force:
            self.cache.clear()
        cached = self.cache.get("snapshot")
        if cached is not None:
            return cached
        with self._lock:
            cached = self.cache.get("snapshot")
            if cached is not None:
                return cached
            now = now_utc()
            ctx = build_context(self.config)
            modules = list(self.registry.modules.values())
            # 摘要与告警两路并发：最坏总耗时约一个 3 s 超时窗口
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="soads-snapshot") as pool:
                summaries_future = pool.submit(
                    collect_summaries,
                    modules,
                    ctx,
                    self.registry.timeout_s,
                    self.artifacts,
                )
                alerts_future = pool.submit(
                    collect_alerts, modules, ctx, self.registry.timeout_s
                )
                summaries = summaries_future.result()
                alerts = alerts_future.result()
            snapshot = OverviewResponse(
                generated_at_utc=now,
                as_of_utc=now,
                modules=summaries,
                alerts=alerts,
                alert_counts=count_by_severity(alerts),
            )
            self.cache.set("snapshot", snapshot, self.config.snapshot_ttl_s)
            return snapshot

    def overview(self) -> OverviewResponse:
        return self.snapshot()

    def alerts(
        self,
        module_id: str | None = None,
        severity: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> AlertsResponse:
        snap = self.snapshot()
        filtered = filter_alerts(snap.alerts, module_id=module_id, severity=severity)
        total = len(filtered)
        return AlertsResponse(
            items=filtered[offset : offset + limit],
            total=total,
            generated_at_utc=snap.generated_at_utc,
            as_of_utc=snap.as_of_utc,
            counts=snap.alert_counts,
        )
