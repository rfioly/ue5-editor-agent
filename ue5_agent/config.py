"""配置：全部通过环境变量覆盖，也可用 .env 文件（见 .env.example）。

不引入 python-dotenv 依赖，自己读一个极简的 .env。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path | None = None) -> None:
    """把 .env 里的键值对塞进 os.environ（已存在的环境变量优先，不覆盖）。"""
    env_file = path or (PROJECT_ROOT / ".env")
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass
class Config:
    # ---- LLM（任何 OpenAI 兼容接口都能用）----
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    temperature: float = 0.0
    request_timeout: float = 120.0

    # ---- UE5 连接 ----
    command_timeout: float = 180.0   # 单条命令的执行超时（资产导入等慢操作要用到）
    connect_timeout: float = 3.0     # 服务发现超时。别用 command_timeout ——
                                     # 发现阶段会依次试多种网卡策略，180 秒会变成"卡死"

    # ---- 运行参数 ----
    backend: str = "remote_exec"     # remote_exec | mock
    max_steps: int = 12              # 防死循环
    verbose: bool = True

    @classmethod
    def from_env(cls, **overrides) -> "Config":
        load_dotenv()

        def env_str(name: str, default: str) -> str:
            return os.environ.get(name, default)

        def env_float(name: str, default: float) -> float:
            try:
                return float(os.environ[name])
            except (KeyError, ValueError):
                return default

        def env_int(name: str, default: int) -> int:
            try:
                return int(os.environ[name])
            except (KeyError, ValueError):
                return default

        cfg = cls(
            llm_base_url=env_str("LLM_BASE_URL", cls.llm_base_url),
            llm_api_key=env_str("LLM_API_KEY", ""),
            llm_model=env_str("LLM_MODEL", cls.llm_model),
            temperature=env_float("LLM_TEMPERATURE", cls.temperature),
            request_timeout=env_float("LLM_TIMEOUT", cls.request_timeout),
            command_timeout=env_float("UE5_COMMAND_TIMEOUT", cls.command_timeout),
            connect_timeout=env_float("UE5_CONNECT_TIMEOUT", cls.connect_timeout),
            backend=env_str("UE5_AGENT_BACKEND", cls.backend),
            max_steps=env_int("UE5_AGENT_MAX_STEPS", cls.max_steps),
            verbose=env_str("UE5_AGENT_VERBOSE", "1") not in ("0", "false", "False"),
        )
        for key, value in overrides.items():
            if value is not None:
                setattr(cfg, key, value)
        return cfg