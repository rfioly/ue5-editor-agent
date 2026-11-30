"""Agent 核心循环。

整个 agent 就是一个 while 循环：把「任务 + 历史」发给模型 → 模型要么给答案、要么要求调工具
→ 执行工具、把结果塞回历史 → 再来一轮。所谓"任务规划/工具调用/记忆管理"都是它的工程化包装。

这里额外加了三件必须做的事（都是实战踩出来的）：
1. 最大步数上限，防模型绕圈；
2. 重复调用检测，连续多次同样的工具+参数就打断并提醒模型换思路；
3. 工具报错不中断，而是作为 tool 消息回灌，让模型自己修正参数重试。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .backends.base import Backend
from .llm import LLMClient, ScriptedLLM
from .tools import Tool, build_tools, execute_tool, tool_schemas

SYSTEM_PROMPT = """你是 Unreal Engine 5 编辑器操作助手。用户用自然语言描述想对 UE 工程做的改动，
你通过调用工具在编辑器里真实执行，而不是给出"你可以这样做"的建议。

工作准则：
1. 先看清现状再动手：不确定关卡里有什么、Actor 叫什么名字时，先用 list_actors / get_editor_state 查，
   绝不靠猜测构造 actor_label。
2. 一次一步，看结果再决定下一步。工具返回报错时，读错误信息纠正参数后重试，不要原样重复调用。
3. 优先用专用工具（spawn_actor / set_actor_transform / find_assets）；
   只有它们做不到时才用 run_python 兜底。
4. 操作完成后，用简洁的中文说明：做了什么、结果如何、在哪里能看到效果。
5. 涉及删资产、批量修改、覆盖保存这类不可逆操作前，先用一句话说明你打算做什么。
6. 不要编造工具执行结果。你没调用过的操作，就不要声称已完成。

用中文回复。"""


@dataclass
class Step:
    """一次工具调用（或最终回答）的记录，用于日志、调试和评测。"""

    index: int
    kind: str                    # "tool" | "final" | "guard"
    tool_name: str = ""
    arguments: dict = field(default_factory=dict)
    ok: bool = True
    result_text: str = ""
    assistant_content: str = ""

    def brief(self) -> str:
        if self.kind == "tool":
            flag = "OK " if self.ok else "ERR"
            return f"[{self.index}] {flag} {self.tool_name}({_short(self.arguments)}) -> {_short(self.result_text, 160)}"
        if self.kind == "guard":
            return f"[{self.index}] 守卫拦截：{self.result_text}"
        return f"[{self.index}] 最终回答：{_short(self.assistant_content, 160)}"


def _short(value: Any, limit: int = 100) -> str:
    text = str(value)
    return text if len(text) <= limit else text[:limit] + "…"


@dataclass
class AgentResult:
    final_text: str
    steps: list[Step]
    stopped_reason: str          # "final" | "max_steps" | "llm_error"
    tool_call_count: int = 0

    def trace(self) -> str:
        return "\n".join(s.brief() for s in self.steps)


class Agent:
    def __init__(
        self,
        backend: Backend,
        llm: LLMClient | ScriptedLLM,
        max_steps: int = 12,
        verbose: bool = True,
        repeat_warn_at: int = 3,
    ):
        self.backend = backend
        self.llm = llm
        self.max_steps = max_steps
        self.verbose = verbose
        self.repeat_warn_at = repeat_warn_at
        self.tools: dict[str, Tool] = build_tools(backend)
        self.schemas = tool_schemas(self.tools)
        # 对话历史（含 system 提示），跨 run() 调用保留
        self.messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]

    # ------------------------------------------------------------------
    def run(self, task: str) -> AgentResult:
        # 历史挂在实例上，run() 可以连续调用 —— 否则 chat 模式下第二轮就忘了第一轮，
        # "把第一个挪走"这种指代直接失效。
        # ponytail: 历史无限增长，token 会随之上涨。长对话真受影响时再加裁剪。
        messages = self.messages
        messages.append({"role": "user", "content": task})
        steps: list[Step] = []
        signature_counts: dict[str, int] = {}
        tool_call_count = 0

        for index in range(1, self.max_steps + 1):
            try:
                assistant = self.llm.chat(messages, self.schemas)
            except Exception as exc:  # noqa: BLE001 - LLM 挂了也要给出可读结果
                steps.append(Step(index=index, kind="final", assistant_content=f"LLM 调用失败：{exc}"))
                return AgentResult(f"调用模型失败：{exc}", steps, "llm_error", tool_call_count)

            self._log(f"\n--- 第 {index} 步 ---")
            if assistant.get("content"):
                self._log(f"模型思考：{_short(assistant['content'], 300)}")

            # 没有工具调用 → 任务结束
            if not assistant["tool_calls"]:
                text = assistant.get("content")
                if not text:
                    # 推理型模型偶尔把内容全放思考里，最终 content 为空。
                    # 这时别回一句"没有回答"——那看着像失败了。把实际做过的事列出来。
                    done = [s.tool_name for s in steps if s.kind == "tool" and s.ok]
                    text = (f"（模型未给出总结）本次已成功执行：{'、'.join(done)}"
                            if done else "(模型没有给出回答)")
                steps.append(Step(index=index, kind="final", assistant_content=text))
                return AgentResult(text, steps, "final", tool_call_count)

            # 把 assistant 消息原样入历史（OpenAI 协议要求 tool 消息必须紧跟对应的 tool_calls）
            messages.append(_assistant_message_for_history(assistant))

            for call in assistant["tool_calls"]:
                tool_call_count += 1
                signature = f"{call['name']}:{_stable_json(call['arguments'])}"
                signature_counts[signature] = signature_counts.get(signature, 0) + 1

                # 重复调用守卫：连续重复同样调用说明模型卡住了
                if signature_counts[signature] == self.repeat_warn_at:
                    warn = (
                        f"提示：你已经用完全相同的参数调用了 {call['name']} {self.repeat_warn_at} 次，"
                        "结果不会改变。请换个思路：检查参数是否正确、改用别的工具，"
                        "或者直接告诉用户你遇到了什么阻碍。"
                    )
                    steps.append(Step(index=index, kind="guard", tool_name=call["name"], result_text=warn))
                    messages.append(_tool_message(call["id"], warn))
                    self._log(f"守卫触发：{warn}")
                    continue

                ok, text = execute_tool(self.tools, call["name"], call["arguments"])
                steps.append(
                    Step(
                        index=index,
                        kind="tool",
                        tool_name=call["name"],
                        arguments=call["arguments"],
                        ok=ok,
                        result_text=text,
                    )
                )
                self._log(("[ok] " if ok else "     ") + f"{call['name']} -> {_short(text, 300)}")
                messages.append(_tool_message(call["id"], text))

        reason = f"达到最大步数 {self.max_steps}，任务可能未完成"
        steps.append(Step(index=self.max_steps + 1, kind="final", assistant_content=reason))
        return AgentResult(reason, steps, "max_steps", tool_call_count)

    # ------------------------------------------------------------------
    def _log(self, text: str) -> None:
        if self.verbose:
            print(text)


def _tool_message(tool_call_id: str, content: str) -> dict:
    return {"role": "tool", "tool_call_id": tool_call_id, "content": content}


def _assistant_message_for_history(assistant: dict) -> dict:
    """归一化后的 assistant 消息还要转回 OpenAI 协议要求的原始形状。"""
    import json

    return {
        "role": "assistant",
        "content": assistant.get("content"),
        "tool_calls": [
            {
                "id": c["id"],
                "type": "function",
                "function": {
                    "name": c["name"],
                    "arguments": json.dumps(c["arguments"], ensure_ascii=False),
                },
            }
            for c in assistant["tool_calls"]
        ],
    }


def _stable_json(value: Any) -> str:
    import json

    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return str(value)