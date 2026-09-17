"""Agent 循环测试：多步任务、防死循环、错误自愈、上下文正确性。

用 ScriptedLLM 替代真模型，所以完全离线、结果确定。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ue5_agent.agent import Agent  # noqa: E402
from ue5_agent.backends.mock import MockBackend  # noqa: E402
from ue5_agent.llm import ScriptedLLM  # noqa: E402


def test_multi_step_task_completes_and_mutates_state():
    """一次完整的多步任务：探查 → 生成 → 核实 → 总结。"""
    backend = MockBackend()
    llm = ScriptedLLM([
        {"tool_calls": [{"name": "get_editor_state", "arguments": {}}]},
        {"tool_calls": [{"name": "spawn_actor",
                         "arguments": {"class_name": "PointLight", "location": [500, 0, 300], "label": "LampA"}}]},
        {"tool_calls": [{"name": "list_actors", "arguments": {}}]},
        {"content": "已生成 LampA，当前共 4 个 Actor。"},
    ])
    agent = Agent(backend, llm, max_steps=12, verbose=False)
    result = agent.run("加一盏灯")

    assert result.stopped_reason == "final"
    assert result.tool_call_count == 3
    assert backend.actor_labels()[-1] == "LampA"
    assert "4 个" in result.final_text


def test_no_tool_call_returns_immediately():
    backend = MockBackend()
    llm = ScriptedLLM([{"content": "当前场景有 3 个 Actor。"}])
    result = Agent(backend, llm, verbose=False).run("场景里有什么")

    assert result.stopped_reason == "final"
    assert result.tool_call_count == 0
    assert len(llm.calls) == 1


def test_max_steps_stops_runaway_loop():
    """模型每轮都换参数调用，永远不会收敛 —— 必须被 max_steps 截断。"""
    backend = MockBackend()
    script = [
        {"tool_calls": [{"name": "list_actors", "arguments": {"limit": i + 1}}]}
        for i in range(50)
    ]
    agent = Agent(backend, ScriptedLLM(script), max_steps=4, verbose=False)
    result = agent.run("无限循环任务")

    assert result.stopped_reason == "max_steps"
    assert result.tool_call_count == 4, "不应超过 max_steps 次调用"
    assert "最大步数" in result.final_text


def test_repeated_identical_call_triggers_guard():
    """连续用完全相同的参数调用同一个工具，说明模型卡住了，应被打断。"""
    backend = MockBackend()
    llm = ScriptedLLM([
        {"tool_calls": [{"name": "list_actors", "arguments": {"limit": 5}}]}
        for _ in range(5)
    ])
    agent = Agent(backend, ScriptedLLM(llm.script), max_steps=6, verbose=False,
                  repeat_warn_at=3)
    result = agent.run("重复调用测试")

    guard_steps = [s for s in result.steps if s.kind == "guard"]
    assert guard_steps, "第 3 次重复时应触发守卫"
    assert "换个思路" in guard_steps[0].result_text


def test_tool_error_is_fed_back_and_model_can_recover():
    """模型第一次参数写错，收到错误后第二次改对 —— 这是 agent 必须具备的自愈能力。"""
    backend = MockBackend()
    llm = ScriptedLLM([
        # 第一次：故意漏掉 class_name
        {"tool_calls": [{"name": "spawn_actor", "arguments": {"location": [0, 0, 100]}}]},
        # 第二次：修正
        {"tool_calls": [{"name": "spawn_actor",
                         "arguments": {"class_name": "PointLight", "location": [0, 0, 100], "label": "Fixed"}}]},
        {"content": "已修正并生成成功。"},
    ])
    agent = Agent(backend, llm, verbose=False)
    result = agent.run("加一盏灯")

    assert result.stopped_reason == "final"
    tool_steps = [s for s in result.steps if s.kind == "tool"]
    assert tool_steps[0].ok is False, "第一次应失败"
    assert tool_steps[1].ok is True, "第二次应成功"
    assert "Fixed" in backend.actor_labels()

    # 关键：错误信息必须以 role=tool 回灌，且 tool_call_id 对得上
    second_round_messages = llm.calls[1]
    tool_msgs = [m for m in second_round_messages if m["role"] == "tool"]
    assert tool_msgs, "错误必须回灌给模型，否则它无从修正"
    assert "class_name" in tool_msgs[0]["content"]
    assert tool_msgs[0]["tool_call_id"]


def test_history_shape_matches_openai_protocol():
    """tool 消息必须紧跟带 tool_calls 的 assistant 消息，否则真实接口会报 400。"""
    backend = MockBackend()
    llm = ScriptedLLM([
        {"tool_calls": [{"name": "list_actors", "arguments": {}}]},
        {"content": "完成。"},
    ])
    Agent(backend, llm, verbose=False).run("看看场景")

    messages = llm.calls[1]
    roles = [m["role"] for m in messages]
    assert roles == ["system", "user", "assistant", "tool"], f"实际顺序：{roles}"

    assistant = messages[2]
    call_id = assistant["tool_calls"][0]["id"]
    assert assistant["tool_calls"][0]["function"]["name"] == "list_actors"
    # arguments 必须是 JSON 字符串（协议要求），不能是 dict
    assert isinstance(assistant["tool_calls"][0]["function"]["arguments"], str)
    json.loads(assistant["tool_calls"][0]["function"]["arguments"])
    assert messages[3]["tool_call_id"] == call_id


def test_second_run_remembers_first_turn():
    """chat 模式连续下任务的根基：第二轮必须还能看到第一轮。

    之前 run() 每次都新建 messages，导致第二轮完全失忆 ——
    "把第一个挪走"里的"第一个"无从指向。
    """
    backend = MockBackend()
    llm = ScriptedLLM([
        {"tool_calls": [{"name": "list_actors", "arguments": {"class_filter": "Light"}}]},
        {"content": "场景里有 DirectionalLight。"},
        {"content": "好的，已挪走。"},
    ])
    agent = Agent(backend, llm, verbose=False)
    agent.run("场景里有哪些灯？")
    agent.run("把第一个挪到 (0,0,500)")

    second_turn = llm.calls[2]
    roles = [m["role"] for m in second_turn]
    assert roles[0] == "system"
    assert roles.count("user") == 2, f"第二轮应带上第一轮的用户消息，实际 {roles}"
    assert any("场景里有哪些灯" in (m.get("content") or "") for m in second_turn), \
        "第一轮的任务文本必须还在历史里，否则指代彻底失效"
    assert any(m["role"] == "tool" for m in second_turn), \
        "第一轮的工具结果也要保留，否则模型不知道上轮看到了什么"


def test_parallel_tool_calls_in_one_turn_are_all_executed():
    backend = MockBackend()
    llm = ScriptedLLM([
        {"tool_calls": [
            {"name": "list_actors", "arguments": {"limit": 1}},
            {"name": "find_assets", "arguments": {"name_contains": "Chair"}},
        ]},
        {"content": "两个查询都完成了。"},
    ])
    result = Agent(backend, llm, verbose=False).run("同时查两件事")

    assert result.tool_call_count == 2
    assert len([s for s in result.steps if s.kind == "tool"]) == 2


def test_trace_is_human_readable():
    backend = MockBackend()
    llm = ScriptedLLM([
        {"tool_calls": [{"name": "list_actors", "arguments": {}}]},
        {"content": "好了。"},
    ])
    result = Agent(backend, llm, verbose=False).run("测试轨迹")
    trace = result.trace()
    assert "list_actors" in trace
    assert "最终回答" in trace