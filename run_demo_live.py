"""
无 API Key 的实战演示：agent 循环 → 真实 UE 编辑器
====================================================================
没有 LLM API Key，也能完整演示 agent 的能力。

做法：用 ScriptedLLM（预设剧本的假模型）顶替真模型，其余全是真的——
真工具、真传输通道、真编辑器。所以它是真的在改你的 UE 场景，
只是"下一步该做什么"由剧本给出，而不是由大模型推理得出。

配上 API Key 后，把 ScriptedLLM 换成 LLMClient 就是完全体，
从 cli 的接口看只差一个参数。

用法：
    python run_demo_live.py            # 会真实修改当前关卡
    python run_demo_live.py --dry-run  # 只打印剧本，不动编辑器

场景改动全部走 ScopedEditorTransaction，Ctrl+Z 可逐个撤销。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ue5_agent.agent import Agent
from ue5_agent.backends.remote_exec import RemoteExecutionBackend
from ue5_agent.llm import ScriptedLLM

PREFIX = "DemoLamp"

TASK = ("在场景里建一个由 3 盏点光源组成的灯阵，沿 X 轴排成一条横线、间隔 300、"
        "高度都在 200，分别命名为 DemoLamp_1/2/3。建完告诉我建好没有、现在场景里有多少个 Actor。")

# 剧本刻意包含一次"参数写错 → 看到报错 → 自己改对"，这是 agent 最核心的能力
SCRIPT = [
    # 1) 先了解现状：是什么项目、什么关卡、有多少东西
    {"tool_calls": [{"name": "get_editor_state", "arguments": {}}]},

    # 2) 动手前先查有没有重名的，避免后续按名字操作时撞歧义
    {"tool_calls": [{"name": "list_actors", "arguments": {"name_contains": PREFIX}}]},

    # 3) 故意用错类名（PointLamp 不存在）——模拟模型的常见失误
    {"tool_calls": [{"name": "spawn_actor", "arguments": {
        "class_name": "PointLamp", "location": [-300, 0, 200], "label": f"{PREFIX}_1"}}]},

    # 4) 读到报错后自己纠正成正确的类名
    {"tool_calls": [{"name": "spawn_actor", "arguments": {
        "class_name": "PointLight", "location": [-300, 0, 200], "label": f"{PREFIX}_1"}}]},

    # 5) 剩下两盏同一轮并行下发（展示一次模型回复里可以要求多个工具调用）
    {"tool_calls": [
        {"name": "spawn_actor", "arguments": {
            "class_name": "PointLight", "location": [0, 0, 200], "label": f"{PREFIX}_2"}},
        {"name": "spawn_actor", "arguments": {
            "class_name": "PointLight", "location": [300, 0, 200], "label": f"{PREFIX}_3"}},
    ]},

    # 6) 不轻信自己的操作，回头核实一遍
    {"tool_calls": [{"name": "list_actors", "arguments": {"name_contains": PREFIX}}]},

    # 7) 给结论
    {"content": (
        "灯阵已建好：DemoLamp_1/2/3 三盏点光源，沿 X 轴分布在 -300 / 0 / 300，"
        "高度 200，间距 300。第一次调用我把类名写成了 PointLamp（不存在），"
        "根据报错改成 PointLight 后成功。"
    )},
]

CLEANUP_CODE = """
import unreal
_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_removed = []
_errors = []
for _a in list(_sub.get_all_level_actors()):
    try:
        _label = _a.get_actor_label()
    except Exception as _e:
        _errors.append("取不到 label: %s" % _e)
        continue
    if _label.startswith("DemoLamp"):
        try:
            _sub.destroy_actor(_a)
            _removed.append(_label)
        except Exception as _e:
            _errors.append("删除 %s 失败: %s: %s" % (_label, type(_e).__name__, _e))
print("已清理: %s" % (_removed if _removed else "无"))
if _errors:
    print("清理中的问题: %s" % _errors)
"""


def rule(title: str = "") -> None:
    print("=" * 74)
    if title:
        print(title)
        print("=" * 74)


def main(argv: list[str]) -> int:
    dry_run = "--dry-run" in argv

    backend = RemoteExecutionBackend(verbose=False)

    rule("步骤 0：清理上次演示留下的对象（顺便演示 run_python 这个兜底工具）")
    if dry_run:
        print("  (--dry-run，跳过)")
    else:
        result = backend.call("run_python", code=CLEANUP_CODE)
        print("  " + result["stdout"].strip())

    rule("任务")
    print("  " + TASK)
    print()
    print("  说明：本次没有 API Key，所以用 ScriptedLLM（预设剧本）顶替大模型。")
    print("        工具层、传输层、UE 引擎全是真的 —— 它会真的改你的场景。")

    if dry_run:
        rule("剧本预览（未执行）")
        for index, step in enumerate(SCRIPT, 1):
            if step.get("tool_calls"):
                for call in step["tool_calls"]:
                    print(f"  {index}. 调用 {call['name']}({call['arguments']})")
            else:
                print(f"  {index}. 给出最终回答")
        print()
        print("去掉 --dry-run 即真实执行。")
        backend.close()
        return 0

    rule("开始执行")
    print()
    agent = Agent(backend, ScriptedLLM(SCRIPT), max_steps=15, verbose=True)
    result = agent.run(TASK)

    print()
    rule("执行轨迹")
    print(result.trace())

    print()
    rule("最终回答")
    print("  " + result.final_text)

    print()
    rule("独立核实：重新查一遍场景（不信任上面的返回值）")
    actors = backend.call("list_actors", name_contains=PREFIX)
    print(f"  匹配 '{PREFIX}' 的对象：{actors['total_matched']} 个")
    for actor in sorted(actors["actors"], key=lambda a: a["location"][0]):
        print(f"    {actor['label']:<16} [{actor['class']}]  {actor['location']}")
    state = backend.call("get_editor_state")
    print(f"  关卡：{state['current_level']}")
    print(f"  Actor 总数：{state['actor_count']}")

    # 统计本轮里失败/成功的工具调用，直观展示"自愈"
    tool_steps = [s for s in result.steps if s.kind == "tool"]
    failed = [s for s in tool_steps if not s.ok]

    print()
    rule("本轮统计")
    print(f"  工具调用次数   : {result.tool_call_count}")
    print(f"  其中失败后自愈 : {len(failed)} 次（故意写错类名那一步）")
    print(f"  结束方式       : {result.stopped_reason}")

    backend.close()

    print()
    rule()
    print("这个演示证明了什么：")
    print("  [ok] agent 多步循环可用（探查 → 动手 → 核实 → 总结）")
    print("  [ok] 工具报错能被回灌、模型能据此自我纠正，不中断整条任务")
    print("  [ok] 一轮可以并行下发多个工具调用")
    print("  [ok] 工具真的作用到了 UE 编辑器上（上面是独立查出来的结果）")
    print()
    print("换成真模型只差一步：在 .env 里填 LLM_API_KEY，然后把 ScriptedLLM")
    print("换成 LLMClient。工具、循环、传输层完全不用改。")
    print()
    print("场景改动可 Ctrl+Z 撤销；想清掉演示对象就再跑一次本脚本（开头会自动清理）。")
    rule()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))