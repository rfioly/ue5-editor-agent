"""命令行入口。

    python -m ue5_agent.cli demo            离线自检：不需要 UE5、不需要 API Key
    python -m ue5_agent.cli check           检查能否连上 UE5 桥接
    python -m ue5_agent.cli once "任务"      执行单条任务
    python -m ue5_agent.cli chat            交互模式
"""

from __future__ import annotations

import argparse
import sys

from .agent import Agent
from .backends import MockBackend, make_backend
from .config import Config
from .llm import LLMClient, ScriptedLLM

DEMO_TASK = "在场景里 (500, 0, 300) 的位置加一盏点光源，命名为 LampA，然后告诉我现在场景里一共有几个 Actor。"

DEMO_SCRIPT = [
    # 第 1 轮：先探路
    {"tool_calls": [{"name": "get_editor_state", "arguments": {}}]},
    # 第 2 轮：生成光源
    {
        "tool_calls": [
            {
                "name": "spawn_actor",
                "arguments": {"class_name": "PointLight", "location": [500, 0, 300], "label": "LampA"},
            }
        ]
    },
    # 第 3 轮：核实结果
    {"tool_calls": [{"name": "list_actors", "arguments": {"limit": 20}}]},
    # 第 4 轮：给结论
    {
        "content": (
            "已在 (500, 0, 300) 生成点光源并命名为 LampA。"
            "当前关卡原有 3 个 Actor（Floor / DirectionalLight / SkyAtmosphere），"
            "加上新增的 LampA 共 4 个。"
        )
    },
]


def _run_demo(cfg: Config) -> int:
    print("=" * 70)
    print("离线自检：MockBackend（假引擎）+ ScriptedLLM（假模型）")
    print("目的：验证 agent 循环、工具层、多步任务链路是否正确。不需要 UE5 和 API Key。")
    print("=" * 70)
    print(f"\n任务：{DEMO_TASK}\n")

    backend = MockBackend()
    agent = Agent(backend, ScriptedLLM(DEMO_SCRIPT), max_steps=cfg.max_steps, verbose=True)
    result = agent.run(DEMO_TASK)

    print("\n" + "=" * 70)
    print("执行轨迹：")
    print(result.trace())
    print("\n最终回答：")
    print(result.final_text)
    print("=" * 70)

    # 断言：任务必须真的作用到"引擎"上
    expected = ["Floor", "DirectionalLight", "SkyAtmosphere", "LampA"]
    ok = backend.actor_labels() == expected
    print(f"\n后端状态校验：level = {backend.actor_labels()}")
    print(f"期望          ：level = {expected}")
    print("结果：" + ("通过 [ok]" if ok else "失败 [x]"))
    return 0 if ok else 1


def _run_check(cfg: Config) -> int:
    print(f"检查后端：{cfg.backend}")
    if cfg.backend != "mock":
        print("走 UE 官方 Python Remote Execution 通道")
        print("前提：项目设置 → 插件 → Python → 已勾 Enable Remote Execution? + Develop Mode，且已重启")
    try:
        backend = make_backend(cfg)
    except ValueError as exc:
        print(f"失败 [x]\n{exc}")
        return 1
    try:
        state = backend.health()
    except Exception as exc:  # noqa: BLE001
        print(f"失败 [x]\n{exc}")
        return 1
    finally:
        if hasattr(backend, "close"):
            backend.close()
    print("连接成功 [ok]")
    for key, value in state.items():
        print(f"  {key}: {value}")
    return 0


def _make_agent(cfg: Config, backend_override=None) -> Agent:
    backend = backend_override or make_backend(cfg)
    if not cfg.llm_api_key:
        raise SystemExit(
            "缺少 LLM_API_KEY。请复制 .env.example 为 .env 并填入你的 API Key。\n"
            "（只想验证链路的话，运行：python -m ue5_agent.cli demo）"
        )
    llm = LLMClient(
        base_url=cfg.llm_base_url,
        api_key=cfg.llm_api_key,
        model=cfg.llm_model,
        temperature=cfg.temperature,
        timeout=cfg.request_timeout,
    )
    return Agent(backend, llm, max_steps=cfg.max_steps, verbose=cfg.verbose)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ue5_agent", description="Unreal Engine 5 编辑器操作 Agent")
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="离线自检（不需要 UE5 / API Key）")
    p_demo.add_argument("--verbose", action="store_true", default=True)

    sub.add_parser("check", help="检查能否连上 UE5 桥接")

    p_once = sub.add_parser("once", help="执行单条任务")
    p_once.add_argument("task", help="自然语言任务描述")
    p_once.add_argument("--backend", choices=["remote_exec", "mock"], help="临时覆盖后端类型")

    p_chat = sub.add_parser("chat", help="交互模式")
    p_chat.add_argument("--backend", choices=["remote_exec", "mock"], help="临时覆盖后端类型")

    args = parser.parse_args(argv)
    cfg = Config.from_env(backend=getattr(args, "backend", None))

    if args.command == "demo":
        return _run_demo(cfg)
    if args.command == "check":
        return _run_check(cfg)

    agent = _make_agent(cfg)
    print(f"后端：{agent.backend.name}　模型：{cfg.llm_model}　最大步数：{cfg.max_steps}")

    if args.command == "once":
        result = agent.run(args.task)
        print("\n" + result.trace())
        print("\n最终回答：\n" + result.final_text)
        return 0 if result.stopped_reason == "final" else 1

    # chat
    print("输入任务，回车执行；输入 exit / quit 退出。")
    while True:
        try:
            task = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if task.lower() in ("exit", "quit"):
            return 0
        if not task:
            continue
        result = agent.run(task)
        print("\n" + result.final_text)
        if result.stopped_reason != "final":
            print(f"（注意：{result.stopped_reason}）")


if __name__ == "__main__":
    sys.exit(main())