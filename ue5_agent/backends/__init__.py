"""后端实现集合。

- remote_exec : UE 官方 Python Remote Execution 通道（推荐，零侵入，不需要往 UE 项目放文件）
- mock        : 内存假引擎，没装 UE 时用来跑通完整链路和测试

历史上还有一个 bridge 后端（自建 HTTP 桥接，需要往项目 Content/Python 放脚本），
在 5.8 上用官方通道之后被完全取代，已删除。
"""

from .base import Backend, BackendError
from .mock import MockBackend
from .remote_exec import RemoteExecutionBackend

__all__ = [
    "Backend",
    "BackendError",
    "MockBackend",
    "RemoteExecutionBackend",
    "make_backend",
]


def make_backend(cfg) -> Backend:
    """按配置创建后端。"""
    kind = (cfg.backend or "remote_exec").lower()
    if kind == "mock":
        return MockBackend()
    if kind == "remote_exec":
        return RemoteExecutionBackend(
            connect_timeout=cfg.connect_timeout,
            command_timeout=cfg.command_timeout,
            verbose=cfg.verbose,
        )
    raise ValueError(f"未知后端类型：{cfg.backend}（可选 remote_exec / mock）")