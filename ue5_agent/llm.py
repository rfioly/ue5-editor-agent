"""LLM 客户端：只用标准库，兼容一切 OpenAI 格式 /chat/completions 接口。

为什么不用 openai 官方 SDK：
1. 原型阶段零依赖 = 别人 clone 下来就能跑，不用配 pip 源；
2. 国内常见服务（DeepSeek / 通义 / 智谱 / Kimi / 火山）全都提供 OpenAI 兼容端点，
   改 base_url + model 两行就能切换，SDK 反而增加一层版本不确定性。

对外只暴露一个方法：chat(messages, tools) -> 归一化后的 assistant 消息 dict。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any


class LLMError(RuntimeError):
    """LLM 调用失败（网络、鉴权、限流、返回格式异常）。"""


def _normalize_assistant_message(message: dict) -> dict:
    """把不同厂商略有差异的 message 统一成一种结构。

    统一后：
        {"role": "assistant", "content": str | None,
         "tool_calls": [{"id": str, "name": str, "arguments": dict}]}
    """
    tool_calls = []
    for raw in message.get("tool_calls") or []:
        fn = raw.get("function") or {}
        args_raw = fn.get("arguments") or "{}"
        if isinstance(args_raw, str):
            try:
                args = json.loads(args_raw) if args_raw.strip() else {}
            except json.JSONDecodeError:
                # 模型偶尔会吐出坏 JSON，这里不抛异常，交给上层当作参数错误回灌
                args = {"__raw_arguments__": args_raw}
        else:
            args = args_raw
        tool_calls.append(
            {
                "id": raw.get("id") or f"call_{len(tool_calls)}",
                "name": fn.get("name", ""),
                "arguments": args,
            }
        )
    return {
        "role": "assistant",
        "content": message.get("content"),
        "tool_calls": tool_calls,
    }


@dataclass
class LLMClient:
    """OpenAI 兼容的 Chat Completions 客户端。"""

    base_url: str
    api_key: str
    model: str
    temperature: float = 0.0
    timeout: float = 120.0

    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise LLMError(f"HTTP {exc.code} 调用 {self.base_url}/chat/completions 失败: {detail}") from exc
        except urllib.error.URLError as exc:
            raise LLMError(f"无法连接 {self.base_url}（检查网络/代理/LLM_BASE_URL）: {exc.reason}") from exc

        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"接口返回里没有 choices: {json.dumps(data, ensure_ascii=False)[:500]}")
        return _normalize_assistant_message(choices[0].get("message") or {})


class ScriptedLLM:
    """不联网的假 LLM：按预设脚本依次吐出回复，用于离线 demo 和测试。

    用法：
        ScriptedLLM([
            {"tool_calls": [{"name": "list_actors", "arguments": {}}]},
            {"content": "场景里一共 3 个 Actor。"},
        ])
    """

    def __init__(self, script: list[dict]):
        self.script = list(script)
        self.calls: list[list[dict]] = []   # 记录每次收到的 messages，便于测试断言

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        self.calls.append(list(messages))
        step = self.script.pop(0) if self.script else {"content": "(脚本已用尽，结束)"}

        tool_calls = []
        for idx, item in enumerate(step.get("tool_calls") or []):
            tool_calls.append(
                {
                    "id": item.get("id") or f"scripted_{len(self.calls)}_{idx}",
                    "name": item["name"],
                    "arguments": item.get("arguments") or {},
                }
            )
        return {
            "role": "assistant",
            "content": step.get("content"),
            "tool_calls": tool_calls,
        }