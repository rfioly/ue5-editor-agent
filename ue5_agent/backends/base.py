"""后端抽象：agent 通过"操作名 + 关键字参数"调用后端，不关心对面是 UE5 还是假实现。

把后端设计成单一入口 call(op, **kwargs)，好处是：
- 换传输方式（HTTP / 文件 / Remote Control / MCP）只改一个类，工具层和 agent 层不动；
- 离线测试时塞一个 MockBackend 就能跑通完整闭环。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class BackendError(RuntimeError):
    """后端调用失败（连不上、超时、UE 侧执行报错）。"""


class Backend(ABC):
    """所有后端的公共接口。"""

    name: str = "backend"

    @abstractmethod
    def call(self, op: str, **kwargs: Any) -> dict:
        """执行一个操作并返回结果 dict。失败请抛 BackendError。"""

    def health(self) -> dict:
        """探活，用于启动自检。默认实现就是调一次 get_editor_state。"""
        return self.call("get_editor_state")