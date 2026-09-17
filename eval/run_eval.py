"""
评测跑分器。

    python eval/run_eval.py --self-test        # 不需要 UE / API Key，只验证跑分器本身对不对
    python eval/run_eval.py                    # 对真实编辑器 + 真模型跑全部用例
    python eval/run_eval.py --only spawn_named # 只跑一条
    python eval/run_eval.py --list             # 只列出用例

判定方式：每条用例跑完后，直接调 backend 读引擎状态做子集比对，
不请 LLM 当裁判——判定客观、不花钱、可复现。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ue5_agent.agent import Agent                      # noqa: E402
from ue5_agent.backends import make_backend            # noqa: E402
from ue5_agent.config import Config                    # noqa: E402

CASES = Path(__file__).resolve().parent / "cases.json"

# 每条用例跑之前先清场，保证可重复跑
CLEANUP = """
import unreal
_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_cleaned = 0
for _a in list(_sub.get_all_level_actors()):
    try:
        _label = _a.get_actor_label()
    except Exception:
        continue
    if _label.startswith("Eval"):
        _sub.destroy_actor(_a)
        _cleaned += 1
    elif _label == "DirectionalLight":
        _a.set_actor_location(unreal.Vector(0.0, 0.0, 0.0), False, True)
print("cleaned=%d" % _cleaned)
"""


def load_cases() -> list[dict]:
    return json.loads(CASES.read_text(encoding="utf-8"))["cases"]


def close(a, b, tol=1.0) -> bool:
    return len(a) == len(b) and all(abs(float(x) - float(y)) <= tol for x, y in zip(a, b))


def evaluate(check: dict, backend) -> tuple[bool, str]:
    """跑一个检查项。返回 (是否通过, 失败原因)。"""
    try:
        result = backend.call(check["op"], **(check.get("args") or {}))
    except Exception as exc:  # noqa: BLE001
        if check.get("expect_no_error") is False:
            return True, ""
        return False, f"调用 {check['op']} 抛错: {exc}"

    if check.get("expect_no_error"):
        return True, ""

    if "expect_count" in check:
        got = result.get("total_matched")
        if got != check["expect_count"]:
            return False, f"期望 {check['expect_count']} 个，实际 {got}"

    if "expect_min_count" in check:
        got = result.get("total_matched", 0)
        if got < check["expect_min_count"]:
            return False, f"期望至少 {check['expect_min_count']} 个，实际 {got}"

    if "expect_location" in check:
        actors = result.get("actors") or []
        if not actors:
            return False, "没找到 Actor，无法核对位置"
        got = actors[0].get("location") or []
        if not close(got, check["expect_location"]):
            return False, f"位置期望 {check['expect_location']}，实际 {got}"

    if "expect_min" in check:
        for key, minimum in check["expect_min"].items():
            got = result.get(key, 0)
            if got < minimum:
                return False, f"{key} 期望至少 {minimum}，实际 {got}"

    return True, ""


def run_case(case: dict, backend, agent_factory) -> dict:
    start = time.time()
    before = backend.call("get_editor_state")["actor_count"]

    agent = agent_factory()
    result = agent.run(case["task"])

    failures = []
    for check in case["checks"]:
        ok, why = evaluate(check, backend)
        if not ok:
            failures.append(f"{check['op']}: {why}")

    if "expect_actor_delta" in case:
        after = backend.call("get_editor_state")["actor_count"]
        delta = after - before
        if delta != case["expect_actor_delta"]:
            failures.append(f"Actor 数变化期望 {case['expect_actor_delta']:+d}，实际 {delta:+d}")

    return {
        "id": case["id"],
        "passed": not failures,
        "failures": failures,
        "tool_calls": result.tool_call_count,
        "stopped_reason": result.stopped_reason,
        "seconds": time.time() - start,
        "answer": result.final_text,
    }


def report(rows: list[dict]) -> int:
    passed = [r for r in rows if r["passed"]]
    print()
    print("=" * 78)
    print("跑分结果")
    print("=" * 78)
    for row in rows:
        flag = "PASS" if row["passed"] else "FAIL"
        print(f"  {flag}  {row['id']:<26} 工具 {row['tool_calls']:>2} 次  "
              f"{row['seconds']:>5.1f}s  {row['stopped_reason']}")
        for failure in row["failures"]:
            print(f"          -> {failure}")

    print()
    total = len(rows)
    print(f"  成功率        : {len(passed)}/{total} "
          f"({len(passed) / total * 100:.0f}%)" if total else "  无用例")
    if rows:
        print(f"  平均工具调用  : {sum(r['tool_calls'] for r in rows) / total:.1f} 次")
        print(f"  平均耗时      : {sum(r['seconds'] for r in rows) / total:.1f} s")
    print("=" * 78)
    return 0 if len(passed) == total else 1


def self_test() -> int:
    """离线验证跑分器本身：一个该过的用例 + 一个该失败的用例。

    没有这一条，跑分器自己坏了都不知道——它会把全 FAIL 报成"模型不行"。
    """
    from ue5_agent.backends.mock import MockBackend
    from ue5_agent.llm import ScriptedLLM

    backend = MockBackend()

    def factory(script):
        return lambda: Agent(backend, ScriptedLLM(script), max_steps=6, verbose=False)

    good_case = {
        "id": "selftest_should_pass", "task": "生成 EvalLamp",
        "checks": [{"op": "list_actors", "args": {"name_contains": "EvalLamp"},
                    "expect_count": 1, "expect_location": [0, 0, 300]}],
        "expect_actor_delta": 1,
    }
    good_script = [
        {"tool_calls": [{"name": "spawn_actor", "arguments": {
            "class_name": "PointLight", "location": [0, 0, 300], "label": "EvalLamp"}}]},
        {"content": "done"},
    ]
    # 清场：mock 后端没有 run_python 副作用，直接重置 level
    backend.level = [a for a in backend.level if not a["label"].startswith("Eval")]

    row_good = run_case(good_case, backend, factory(good_script))

    bad_case = {
        "id": "selftest_should_fail", "task": "什么都不做",
        "checks": [{"op": "list_actors", "args": {"name_contains": "EvalNothing"},
                    "expect_count": 1}],
    }
    row_bad = run_case(bad_case, backend, factory([{"content": "我什么都没做"}]))

    ok = row_good["passed"] and not row_bad["passed"]
    print("=" * 78)
    print("跑分器自检")
    print("=" * 78)
    print(f"  该通过的用例 -> {row_good['passed']}  （期望 True）")
    print(f"  该失败的用例 -> {row_bad['passed']}  （期望 False）")
    if not ok:
        print(f"\n  FAIL  跑分器判定逻辑有问题")
        print(f"        good.failures={row_good['failures']}")
        print(f"        bad.failures={row_bad['failures']}")
    print("=" * 78)
    print("跑分器自检通过" if ok else "跑分器自检失败")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="UE5 agent 评测跑分器")
    parser.add_argument("--self-test", action="store_true", help="离线自检，不需要 UE/API Key")
    parser.add_argument("--list", action="store_true", help="只列出用例")
    parser.add_argument("--only", help="只跑指定 id 的用例")
    parser.add_argument("--skip-cleanup", action="store_true", help="不清场（默认每条前清场）")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()

    cases = load_cases()
    if args.only:
        cases = [c for c in cases if c["id"] == args.only]
        if not cases:
            print(f"没有 id 为 '{args.only}' 的用例")
            return 2

    if args.list:
        for case in cases:
            print(f"  {case['id']:<26} {case['task']}")
        return 0

    cfg = Config.from_env()
    if not cfg.llm_api_key:
        print("缺少 LLM_API_KEY。评测必须用真模型才能量出 agent 的水平。")
        print("先跑 `python eval/run_eval.py --self-test` 验证跑分器本身。")
        return 2

    backend = make_backend(cfg)
    print(f"后端 {backend.name}　模型 {cfg.llm_model}　用例 {len(cases)} 条")
    print(f"每条用例前清场（删除 Eval* 并复位 DirectionalLight）")

    # 先探一次，连不上就别浪费时间
    try:
        state = backend.call("get_editor_state")
        print(f"已连接：{state['project_name']} / {state['current_level']} / "
              f"{state['actor_count']} 个 Actor")
    except Exception as exc:  # noqa: BLE001
        print(f"连不上编辑器：{exc}")
        return 2

    def factory():
        from ue5_agent.llm import LLMClient
        llm = LLMClient(base_url=cfg.llm_base_url, api_key=cfg.llm_api_key,
                        model=cfg.llm_model, temperature=cfg.temperature,
                        timeout=cfg.request_timeout)
        # 每条用例都用全新的 Agent，历史不串味
        return Agent(backend, llm, max_steps=cfg.max_steps, verbose=False)

    rows = []
    for index, case in enumerate(cases, 1):
        print(f"\n[{index}/{len(cases)}] {case['id']}")
        if not args.skip_cleanup:
            try:
                backend.call("run_python", code=CLEANUP)
            except Exception as exc:  # noqa: BLE001
                print(f"  清场失败: {exc}")
        row = run_case(case, backend, factory)
        print(f"  {'PASS' if row['passed'] else 'FAIL'}  "
              f"工具 {row['tool_calls']} 次 / {row['seconds']:.1f}s")
        for failure in row["failures"]:
            print(f"  -> {failure}")
        if not row["passed"]:
            print(f"  回答: {row['answer'][:200]}")
        rows.append(row)

    backend.close()
    return report(rows)


if __name__ == "__main__":
    sys.exit(main())