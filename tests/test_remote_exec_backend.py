"""RemoteExecutionBackend 测试。

这一组最关键的价值是**离线**验证「发给编辑器的每一段代码」都是合法 Python。
之前就是在这里踩过坑：模板里花括号转义不一致，生成的代码带着 {{"ok": False}}，
到编辑器里直接 TypeError，而且因为失败在 try 之前，连报错输出都没有，很难查。
现在用 compile() 把它钉死。

不需要 UE，也不需要网络。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ue5_agent.backends.base import BackendError  # noqa: E402
from ue5_agent.backends.remote_exec import (  # noqa: E402
    SENTINEL,
    RemoteExecutionBackend,
)

# 覆盖全部操作，参数尽量用会触发转义/中文/嵌套的情况
SAMPLE_CALLS = [
    ("get_editor_state", {}),
    ("list_actors", {}),
    ("list_actors", {"class_filter": "Light", "name_contains": "灯", "limit": 3}),
    ("spawn_actor", {"class_name": "PointLight"}),
    ("spawn_actor", {"class_name": "StaticMeshActor", "location": [1.5, -2.0, 3.0],
                     "rotation": [0.0, 90.0, 0.0], "label": '引号"测试"'}),
    ("set_actor_transform", {"actor_label": "LampA", "location": [0, 0, 100]}),
    ("set_actor_transform", {"actor_label": "LampA", "rotation": [0, 0, 0], "scale": [2, 2, 2]}),
    ("find_assets", {"path": "/Game", "name_contains": "Chair", "limit": 10}),
    ("screenshot", {}),
    ("screenshot", {"width": 320, "height": 180, "fov": 60.0,
                    "output_dir": "C:/Temp/截图 目录", "file_name": "带 空格.png"}),
    ("run_python", {"code": "import unreal\nprint('x')\n"}),
    ("run_python", {"code": 'print({"a": 1})\nprint("带\\"引号\\"的")'}),
    ("list_toolsets", {}),
    ("get_toolset_schema", {"toolset_name": "ToolsetRegistry.AgentSkillToolset"}),
    ("call_toolset_tool", {"toolset_name": "T", "tool_name": "N", "arguments": {"k": 1}}),
    ("call_toolset_tool", {"toolset_name": "T", "tool_name": "N", "arguments": {}}),
]


def test_all_generated_bodies_are_valid_python():
    """回归测试：每一段发给编辑器的代码都必须是合法 Python。

    这是最重要的一条。之前模板花括号转义不一致导致生成的代码在编辑器里
    抛 TypeError: unhashable type: 'dict'，且因为异常发生在 try 块之前，
    连错误输出都没有，排查花了很久。
    """
    backend = RemoteExecutionBackend()
    failures = []
    for op, kwargs in SAMPLE_CALLS:
        body = backend._build_body(op, kwargs)
        try:
            compile(body, f"<{op}>", "exec")
        except SyntaxError as exc:
            failures.append(f"{op} {kwargs}: {exc}")
    assert not failures, "以下操作生成的代码不是合法 Python：\n" + "\n".join(failures)


def test_generated_body_has_no_template_escape_leftovers():
    """模板占位符必须全部被替换掉，不能有残留的 $xxx 或双花括号起始。

    注意：不能禁用 '}}'——嵌套字典结尾本来就是 '}}'（如 {"a": {"b": 1}}），
    那是合法语法，早期版本用这条断言产生过误报。
    """
    backend = RemoteExecutionBackend()
    for op, kwargs in SAMPLE_CALLS:
        body = backend._build_body(op, kwargs)
        assert "{{" not in body, f"{op} 生成的代码里出现 '{{'，模板转义有误"
        for placeholder in ("$class_filter", "$name_contains", "$class_name",
                            "$actor_label", "$toolset_name", "$tool_name", "$code",
                            "$width", "$height", "$out_dir", "$file_name", "$fov"):
            assert placeholder not in body, f"{op} 里有未替换的占位符 {placeholder}"


def test_generated_body_contains_sentinel_emitter():
    backend = RemoteExecutionBackend()
    for op, kwargs in SAMPLE_CALLS:
        body = backend._build_body(op, kwargs)
        assert SENTINEL in body
        assert "_emit(_result)" in body
        assert "except Exception as _e:" in body


def test_unknown_operation_is_rejected():
    backend = RemoteExecutionBackend()
    try:
        backend._build_body("no_such_op", {})
    except BackendError as exc:
        assert "不支持的操作" in str(exc)
    else:
        raise AssertionError("未知操作应当抛 BackendError")


def test_arguments_are_embedded_with_readable_chinese():
    """中文不该被转成 \\uXXXX，否则生成的代码没法看，出问题不好排查。"""
    backend = RemoteExecutionBackend()
    body = backend._build_body("spawn_actor", {
        "class_name": "PointLight",
        "label": '带"引号"的灯',
        "location": [1, 2, 3],
    })
    compile(body, "<spawn>", "exec")
    assert "带" in body and "引号" in body, "中文被转义了，生成代码可读性受损"
    assert "\\u" not in body, "出现 unicode 转义，应使用 ensure_ascii=False"


# --------------------------------------------------------------------------
# 真正跑一遍生成的代码（注入假 unreal），抓运行时错误而不只是语法错误
# --------------------------------------------------------------------------

def test_generated_bodies_actually_execute():
    """把每段生成的代码喂给 Python 执行（注入假 unreal），验证整条回报链路。

    这一步比 compile() 强得多：花括号转义 bug 就是语法合法但运行时
    TypeError: unhashable type 的，只有真跑才能拦住。
    """
    import io
    import contextlib
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        failures = []
        for op, kwargs in SAMPLE_CALLS:
            body = backend._build_body(op, kwargs)
            buffer = io.StringIO()
            namespace = {"__name__": "__test__"}
            try:
                with contextlib.redirect_stdout(buffer):
                    exec(compile(body, f"<{op}>", "exec"), namespace)
            except Exception as exc:  # noqa: BLE001
                failures.append(f"{op} {kwargs}: 未捕获异常 {type(exc).__name__}: {exc}")
                continue

            payload = RemoteExecutionBackend._extract_payload(
                [{"type": "Info", "output": buffer.getvalue()}]
            )
            if payload is None:
                failures.append(f"{op} {kwargs}: 没有产生哨兵结果，输出={buffer.getvalue()[:200]!r}")
                continue
            # 假 unreal 下允许 ok 为 False（桩不全），但必须是我们的结构化回报，
            # 而不是 harness 本身崩掉
            if not isinstance(payload, dict) or "ok" not in payload:
                failures.append(f"{op} {kwargs}: 返回结构不对 {payload!r}")
        assert not failures, "以下操作的生成代码执行失败：\n" + "\n".join(failures)
    finally:
        fake_unreal.uninstall()


def test_ambiguous_actor_label_is_rejected_not_silently_picked():
    """关卡里有两个同名 Actor 时必须报错，不能静默改第一个。

    这是实测发现的真实问题：set_actor_label 不会自动去重，
    验证脚本跑第二遍时场景里就有了两个 AgentTestLamp，
    而按 label 查找会静默命中第一个 —— 属于最难排查的那类错误。
    """
    import io
    import contextlib
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install(actor_subsystem=fake_unreal.make_duplicate_label_sub())
    try:
        body = backend._build_body("set_actor_transform",
                                   {"actor_label": "Dup", "location": [1, 2, 3]})
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            exec(compile(body, "<transform>", "exec"), {"__name__": "__test__"})
        payload = RemoteExecutionBackend._extract_payload(
            [{"type": "Info", "output": buffer.getvalue()}])
        assert payload is not None
        assert payload["ok"] is False, "同名 Actor 时应当失败，而不是随便挑一个改"
        assert "2 个 Actor 都叫" in payload["error"]
        assert "Dup" in payload["error"]
    finally:
        fake_unreal.uninstall()


def test_unique_actor_label_still_works():
    """只有一个同名匹配时，正常执行不能被我加的歧义检查误伤。"""
    import io
    import contextlib
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        body = backend._build_body("set_actor_transform",
                                   {"actor_label": "Floor", "location": [10, 20, 30]})
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            exec(compile(body, "<transform>", "exec"), {"__name__": "__test__"})
        payload = RemoteExecutionBackend._extract_payload(
            [{"type": "Info", "output": buffer.getvalue()}])
        assert payload is not None
        assert payload["ok"] is True, payload
        assert payload["result"]["applied"] == ["location"]
        assert payload["result"]["updated"]["location"] == [10.0, 20.0, 30.0]
    finally:
        fake_unreal.uninstall()


def test_harness_reports_error_payload_for_bad_input():
    """故意给一个会失败的输入，确认错误被结构化回传而不是崩掉。"""
    import io
    import contextlib
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        # 不存在的类名 → spawn 里应抛 ValueError，被 except 捕获后回传
        body = backend._build_body("spawn_actor", {"class_name": "NoSuchClassAnywhere"})
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            exec(compile(body, "<spawn>", "exec"), {"__name__": "__test__"})
        payload = RemoteExecutionBackend._extract_payload(
            [{"type": "Info", "output": buffer.getvalue()}]
        )
        assert payload is not None
        assert payload["ok"] is False
        assert "NoSuchClassAnywhere" in payload["error"]
        assert "traceback" in payload, "应带上堆栈，否则排查困难"
    finally:
        fake_unreal.uninstall()


# --------------------------------------------------------------------------
# 哨兵结果解析
# --------------------------------------------------------------------------

def test_extract_payload_simple():
    output = [{"type": "Info", "output": SENTINEL + '{"ok": true, "result": {"n": 1}}'}]
    payload = RemoteExecutionBackend._extract_payload(output)
    assert payload == {"ok": True, "result": {"n": 1}}


def test_extract_payload_with_trailing_log():
    """真实场景里结果后面往往还粘着别的日志，必须能正确截断。"""
    line = SENTINEL + '{"ok": true, "result": {"a": 1}}' + "LogSomething: trailing text"
    payload = RemoteExecutionBackend._extract_payload([{"type": "Info", "output": line}])
    assert payload == {"ok": True, "result": {"a": 1}}


def test_extract_payload_with_nested_braces_and_string_braces():
    """结果里带嵌套对象和含花括号的字符串，括号配平不能数错。"""
    inner = {"ok": True, "result": {"msg": "use {braces} here", "nested": {"x": [1, 2]}}}
    line = SENTINEL + json.dumps(inner, ensure_ascii=False)
    payload = RemoteExecutionBackend._extract_payload([{"type": "Info", "output": line}])
    assert payload == inner
    assert payload["result"]["msg"] == "use {braces} here"


def test_extract_payload_with_escaped_quote_in_string():
    inner = {"ok": True, "result": {"msg": 'he said "{"'}}
    line = SENTINEL + json.dumps(inner, ensure_ascii=False)
    payload = RemoteExecutionBackend._extract_payload([{"type": "Info", "output": line}])
    assert payload == inner


def test_extract_payload_returns_none_when_missing():
    assert RemoteExecutionBackend._extract_payload([{"type": "Info", "output": "nothing here"}]) is None
    assert RemoteExecutionBackend._extract_payload([]) is None


def test_extract_payload_skips_incomplete_json():
    """还没收完的 JSON 不应该被当成有效结果。"""
    output = [{"type": "Info", "output": SENTINEL + '{"ok": true, "result": {"a"'}]
    assert RemoteExecutionBackend._extract_payload(output) is None


def test_error_payload_is_surfaced():
    line = SENTINEL + json.dumps({
        "ok": False, "error": "ValueError: 找不到类 'Foo'",
        "traceback": "Traceback (most recent call last): ...",
    }, ensure_ascii=False)
    payload = RemoteExecutionBackend._extract_payload([{"type": "Info", "output": line}])
    assert payload["ok"] is False
    assert "找不到类" in payload["error"]
    assert "traceback" in payload


# --------------------------------------------------------------------------
# 工具层：ToolsetRegistry 三件套（走 mock 后端）
# --------------------------------------------------------------------------

def test_toolsets_tools_work_through_mock():
    from ue5_agent.backends.mock import MockBackend
    from ue5_agent.tools import build_tools, execute_tool

    tools = build_tools(MockBackend())

    ok, text = execute_tool(tools, "list_toolsets", {})
    assert ok is True, text
    assert "AgentSkillToolset" in text
    assert "toolset_count" in text

    ok, text = execute_tool(tools, "get_toolset_schema",
                            {"toolset_name": "ToolsetRegistry.AgentSkillToolset"})
    assert ok is True, text
    assert "inputSchema" in text

    ok, text = execute_tool(tools, "call_toolset_tool", {
        "toolset_name": "ToolsetRegistry.AgentSkillToolset",
        "tool_name": "ToolsetRegistry.AgentSkillToolset.ListSkills",
    })
    assert ok is True, text
    assert "MySkill" in text


def test_toolset_tool_name_prefix_is_stripped():
    """execute_tool 要短名，不能带 toolset 前缀。

    实测踩过：传完整名 "ToolsetRegistry.AgentSkillToolset.ListSkills" 会报
    "Unknown tool ..."，传 "ListSkills" 才成功。但 schema 里给的是完整名，
    所以这里必须自动把前缀剥掉，让模型两种写法都能用。
    """
    backend = RemoteExecutionBackend()
    body = backend._build_body("call_toolset_tool", {
        "toolset_name": "ToolsetRegistry.AgentSkillToolset",
        "tool_name": "ToolsetRegistry.AgentSkillToolset.ListSkills",
        "arguments": {},
    })
    assert '_tool = "ListSkills"' in body, "完整名的前缀没有被剥掉"
    compile(body, "<call>", "exec")

    # 已经是短名的话不能被改坏
    body = backend._build_body("call_toolset_tool", {
        "toolset_name": "ToolsetRegistry.AgentSkillToolset",
        "tool_name": "ListSkills",
        "arguments": {},
    })
    assert '_tool = "ListSkills"' in body

    # 属于别的 toolset 的名字不应被误剥
    body = backend._build_body("call_toolset_tool", {
        "toolset_name": "A.B",
        "tool_name": "C.D.E",
        "arguments": {},
    })
    assert '_tool = "C.D.E"' in body, "不应剥掉不属于该 toolset 的前缀"


def test_toolset_tool_requires_names():
    from ue5_agent.backends.mock import MockBackend
    from ue5_agent.tools import build_tools, execute_tool

    tools = build_tools(MockBackend())
    ok, text = execute_tool(tools, "call_toolset_tool", {"toolset_name": "T"})
    assert ok is False
    assert "tool_name" in text


def test_unknown_toolset_reports_available_ones():
    from ue5_agent.backends.mock import MockBackend
    from ue5_agent.tools import build_tools, execute_tool

    tools = build_tools(MockBackend())
    ok, text = execute_tool(tools, "get_toolset_schema", {"toolset_name": "不存在的"})
    assert ok is False
    assert "AgentSkillToolset" in text, "应提示有哪些可用，模型才能自我修正"


def test_bad_arguments_type_is_rejected():
    from ue5_agent.backends.mock import MockBackend
    from ue5_agent.tools import build_tools, execute_tool

    tools = build_tools(MockBackend())
    ok, text = execute_tool(tools, "call_toolset_tool", {
        "toolset_name": "T", "tool_name": "N", "arguments": "not-a-dict",
    })
    assert ok is False
    assert "对象" in text or "字典" in text


# ---- screenshot ----

def test_screenshot_body_reports_viewport_camera_and_cleans_up():
    """截图模板必须：(1) 用视口相机取景；(2) 返回真实落盘路径；(3) 把临时 Actor 删掉。

    第 (3) 条是硬要求。这个工具每次调用都会 spawn 一个 SceneCapture2D，
    如果 finally 里的 destroy 漏了，用户截十张图关卡里就多十个垃圾 Actor，
    而且还会被存进关卡文件。所以这里直接数 Actor 数量做前后比对。
    """
    import io
    import contextlib
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    actor_sub = module.get_editor_subsystem(module.EditorActorSubsystem)
    before = len(actor_sub.get_all_level_actors())
    try:
        body = backend._build_body("screenshot", {"width": 160, "height": 90})
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            exec(compile(body, "<screenshot>", "exec"), {"__name__": "__test__"})
        payload = RemoteExecutionBackend._extract_payload(
            [{"type": "Info", "output": buffer.getvalue()}]
        )
    finally:
        fake_unreal.uninstall()

    assert payload is not None, f"没有产生哨兵结果：{buffer.getvalue()[:300]!r}"
    assert payload["ok"] is True, payload.get("error")
    result = payload["result"]
    assert result["camera_source"] == "viewport"
    assert result["width"] == 160 and result["height"] == 90
    assert result["bytes"] > 0
    assert result["path"].endswith(".png")
    assert len(actor_sub.get_all_level_actors()) == before, "临时 SceneCapture2D 没被清理"


def test_screenshot_falls_back_to_scene_bounds_when_viewport_is_unavailable():
    """视口相机拿不到时（比如编辑器窗口没聚焦）不能用崩溃收场，要退回场景包围盒。"""
    import io
    import contextlib
    import fake_unreal

    backend = RemoteExecutionBackend()
    editor_sub = fake_unreal._UnrealEditorSubsystem()
    editor_sub.viewport_camera = None
    module = fake_unreal.install(editor_subsystem=editor_sub)
    try:
        body = backend._build_body("screenshot", {"width": 160, "height": 90})
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            exec(compile(body, "<screenshot>", "exec"), {"__name__": "__test__"})
        payload = RemoteExecutionBackend._extract_payload(
            [{"type": "Info", "output": buffer.getvalue()}]
        )
    finally:
        fake_unreal.uninstall()

    assert payload is not None, f"没有产生哨兵结果：{buffer.getvalue()[:300]!r}"
    assert payload["ok"] is True, payload.get("error")
    assert payload["result"]["camera_source"] == "scene_bounds"
