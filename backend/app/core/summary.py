"""摘要聚合：并发调用模块 summary(ctx)，异常/超时/未实现 → unavailable 兜底，并落盘 summary.json。"""

from __future__ import annotations

import logging
from typing import Any, Iterable

from pydantic import ValidationError

from app.contracts.platform import OverviewModule
from app.contracts.summary import SituationSummary
from app.core.module import Module, PlatformContext
from app.core.registry import ProviderTimeout, run_providers

logger = logging.getLogger("soads.summary")


def _unavailable_entry(module: Module, ctx: PlatformContext, reason: str) -> OverviewModule:
    summary = SituationSummary.unavailable(
        module_id=module.id, module_title=module.title, as_of_utc=ctx.now_utc, reason=reason
    )
    return OverviewModule(
        module_id=module.id,
        module_title=module.title,
        status="unavailable",
        summary=summary,
        error=reason,
    )


def collect_summaries(
    modules: Iterable[Module],
    ctx: PlatformContext,
    timeout_s: float = 3.0,
    artifacts: Any = None,
) -> list[OverviewModule]:
    mods = list(modules)
    providers = {m.id: (lambda m=m: m.summary(ctx)) for m in mods if m.summary is not None}  # type: ignore[misc]
    results = run_providers(providers, timeout_s=timeout_s) if providers else {}
    entries: list[OverviewModule] = []

    for module in mods:
        if module.summary is None:
            entry = _unavailable_entry(module, ctx, "模块未提供摘要")
        else:
            res = results.get(module.id)
            if isinstance(res, ProviderTimeout):
                entry = _unavailable_entry(module, ctx, f"摘要生成超时（{timeout_s:g} 秒）")
            elif isinstance(res, BaseException):
                logger.warning(
                    "模块摘要提供者异常 module=%s error=%s", module.id, type(res).__name__
                )
                entry = _unavailable_entry(module, ctx, f"摘要生成异常：{type(res).__name__}")
            else:
                try:
                    summary = (
                        res if isinstance(res, SituationSummary) else SituationSummary.model_validate(res)
                    )
                except ValidationError as exc:
                    logger.warning(
                        "模块摘要不符合契约 module=%s errors=%s",
                        module.id,
                        str(exc.errors()[:2]),
                    )
                    entry = _unavailable_entry(module, ctx, "摘要不符合契约")
                else:
                    summary = summary.model_copy(
                        update={"module_id": module.id, "module_title": module.title}
                    )
                    error = None
                    if summary.status == "unavailable":
                        error = summary.notes or summary.headline
                    entry = OverviewModule(
                        module_id=module.id,
                        module_title=module.title,
                        status=summary.status,
                        summary=summary,
                        error=error,
                    )
        entries.append(entry)

    if artifacts is not None:
        for entry in entries:
            try:
                artifacts.write_summary(entry.module_id, entry.summary)
            except Exception as exc:  # noqa: BLE001 - 落盘失败不影响首页聚合
                logger.warning(
                    "写入摘要产物失败 module=%s error=%s", entry.module_id, type(exc).__name__
                )
    return entries
