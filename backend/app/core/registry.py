"""模块自动发现、校验、故障隔离与超时调用。"""

from __future__ import annotations

import importlib
import logging
import pkgutil
import re
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any, Callable, Iterable

from app.core.module import Module, PlatformContext

logger = logging.getLogger("soads.registry")

MODULE_ID_RE = re.compile(r"^[a-z0-9_]+$")


class ModuleLoadError(RuntimeError):
    """模块加载失败（STRICT_MODULES=true 时抛出）。"""


class ProviderTimeout(TimeoutError):
    """摘要/告警提供者超时。"""


def validate_module_candidate(module: Any, dir_name: str, existing_ids: set[str]) -> str | None:
    """校验模块目录与 MODULE 对象；合法返回 None，否则返回失败原因。"""
    if module is None:
        return "缺少 MODULE 定义（__init__.py 需导出 MODULE）"
    if not isinstance(module, Module):
        return f"MODULE 必须是 app.core.module.Module 实例，实际为 {type(module).__name__}"
    if not MODULE_ID_RE.fullmatch(dir_name):
        return f"目录名 {dir_name!r} 不符合模块 ID 规则 ^[a-z0-9_]+$"
    if module.id != dir_name:
        return f"MODULE.id={module.id!r} 必须与目录名 {dir_name!r} 一致"
    if module.id == "platform":
        return "模块 ID 不能为 platform（保留前缀 /api/v1/platform）"
    if module.id in existing_ids:
        return f"模块 ID {module.id!r} 重复"
    for route in getattr(module.router, "routes", []):
        path = getattr(route, "path", "") or ""
        if "/api/v1/platform" in path or path.startswith("/api/v1"):
            return f"模块路由 {path!r} 不得占用 /api/v1/platform 或重复 /api/v1 前缀"
    return None


def run_providers(providers: dict[str, Callable[[], Any]], timeout_s: float = 3.0) -> dict[str, Any]:
    """并发调用提供者，共享总截止时间 timeout_s；返回值或异常对象（ProviderTimeout 等）。"""
    if not providers:
        return {}
    results: dict[str, Any] = {}
    executor = ThreadPoolExecutor(
        max_workers=min(8, len(providers)), thread_name_prefix="soads-provider"
    )
    try:
        futures = {}

        def _call(fn: Callable[[], Any]) -> Any:
            try:
                return fn()
            except Exception as exc:  # noqa: BLE001 - 把异常作为结果交回主线程记录
                return exc

        for name, fn in providers.items():
            futures[name] = executor.submit(_call, fn)
        deadline = time.monotonic() + timeout_s
        for name, future in futures.items():
            remaining = max(0.0, deadline - time.monotonic())
            try:
                results[name] = future.result(timeout=remaining)
            except FuturesTimeoutError:
                results[name] = ProviderTimeout(f"提供者超过 {timeout_s:g} 秒未返回")
    finally:
        # shortcut: 超时线程无法强杀，提供者必须只读缓存/最近结果，不得触发全量算法
        executor.shutdown(wait=False, cancel_futures=True)
    return results


class ModuleRegistry:
    def __init__(self, timeout_s: float = 3.0) -> None:
        self.timeout_s = timeout_s
        self.modules: dict[str, Module] = {}
        self.failures: dict[str, str] = {}

    def _record_failure(self, name: str, reason: str) -> None:
        self.failures[name] = reason
        logger.warning("模块加载失败 name=%s reason=%s", name, reason)

    def register(self, module: Module) -> None:
        error = validate_module_candidate(module, module.id, set(self.modules))
        if error:
            raise ModuleLoadError(error)
        self.modules[module.id] = module

    def discover(
        self,
        enabled: Iterable[str] | None = None,
        strict: bool = False,
        package: str = "app.modules",
    ) -> None:
        """用 pkgutil 扫描 package 下的包子模块并读取 MODULE；失败隔离记录，不阻断启动。"""
        self.modules.clear()
        self.failures.clear()
        enabled_set = set(enabled) if enabled is not None else None
        try:
            pkg = importlib.import_module(package)
        except Exception as exc:  # noqa: BLE001 - 包导入失败也隔离
            self._record_failure(package, f"无法导入模块包：{type(exc).__name__}: {exc}")
            if strict:
                raise ModuleLoadError(self.failures[package]) from exc
            return
        pkg_path = getattr(pkg, "__path__", None)
        if pkg_path is None:
            self._record_failure(package, "模块包不是包（缺少 __path__）")
            if strict:
                raise ModuleLoadError(self.failures[package])
            return

        for info in sorted(pkgutil.iter_modules(pkg_path), key=lambda i: i.name):
            name = info.name
            if not info.ispkg or name.startswith("_") or name == "__pycache__":
                continue
            if enabled_set is not None and name not in enabled_set:
                continue
            source = f"{package}.{name}"
            try:
                mod = importlib.import_module(source)
            except Exception as exc:  # noqa: BLE001 - 导入异常隔离到 failures
                self._record_failure(name, f"导入失败：{type(exc).__name__}: {exc}")
                continue
            candidate = getattr(mod, "MODULE", None)
            error = validate_module_candidate(candidate, name, set(self.modules))
            if error:
                self._record_failure(name, error)
                continue
            self.modules[candidate.id] = candidate

        if strict and self.failures:
            summary = "；".join(f"{k}: {v}" for k, v in self.failures.items())
            raise ModuleLoadError(f"模块加载失败（STRICT_MODULES=true）：{summary}")

    def is_registered(self, module_id: str) -> bool:
        return module_id in self.modules

    def ids(self) -> list[str]:
        return list(self.modules.keys())

    def get(self, module_id: str) -> Module | None:
        return self.modules.get(module_id)

    def collect_summaries(
        self, ctx: PlatformContext, timeout_s: float | None = None, artifacts: Any = None
    ):
        from app.core.summary import collect_summaries

        return collect_summaries(
            list(self.modules.values()),
            ctx,
            timeout_s=self.timeout_s if timeout_s is None else timeout_s,
            artifacts=artifacts,
        )

    def collect_alerts(self, ctx: PlatformContext, timeout_s: float | None = None):
        from app.core.alerts import collect_alerts

        return collect_alerts(
            list(self.modules.values()),
            ctx,
            timeout_s=self.timeout_s if timeout_s is None else timeout_s,
        )
