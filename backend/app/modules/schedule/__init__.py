"""多星调度（schedule）模块 —— 模块 B 接入层。

底座只需要一个 ``MODULE`` 对象；模块 B 的完整独立应用被原样收在
``bmodule/`` 目录中，由 ``router.py`` 整体挂载到 ``/api/v1/schedule``。
"""

from app.core.module import Module

from .router import router
from .summary import build_summary_for_ctx

MODULE = Module(
    id="schedule",
    title="多星调度",
    owner="B",
    version="0.1.0",
    router=router,
    summary=build_summary_for_ctx,
)
