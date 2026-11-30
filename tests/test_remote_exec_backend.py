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
    # ---- 第二轮新增的 7 个操作 ----
    ("delete_actors", {"labels": ["Floor"]}),
    ("delete_actors", {"labels": ["Floor", "带 空格"], "dry_run": False}),
    ("duplicate_actor", {"actor_label": "Floor"}),
    ("duplicate_actor", {"actor_label": "Floor", "new_label": "副本", "offset": [200, 0, 0]}),
    ("rename_actor", {"actor_label": "Floor", "new_label": "地板"}),
    ("get_actor_props", {"actor_label": "Floor", "paths": ["light_component.intensity"]}),
    ("get_actor_props", {"actor_label": "Floor", "paths": ["tags", "不存在的属性"]}),
    ("set_actor_props", {"actor_label": "Floor",
                        "properties": {"light_component.intensity": 8.0}}),
    ("set_actor_props", {"actor_label": "Floor",
                        "properties": {"light_component.intensity": 1.5,
                                       "light_component.cast_shadows": False}}),
    ("save_level", {}),
    ("focus_viewport", {}),
    ("focus_viewport", {"actor_label": "Floor", "distance": 300.0}),
    ("restore_viewport", {"location": [-200.0, 0.0, 92.0],
                          "rotation": [0.0, 0.0, 180.0]}),
    ("restore_viewport", {"location": [1.5, -2.5, 3.25],
                          "rotation": [-10.0, -25.0, 137.5]}),
    ("find_assets", {"path": "/Game", "class_name": "Material", "limit": 5}),
    # ---- 第六轮：选区 / 批量对齐 / 批量变换 ----
    ("get_selection", {}),
    ("select_actors", {}),
    ("select_actors", {"labels": ["Floor", "带 空格 的名"], "clear": False}),
    ("align_actors", {}),
    ("align_actors", {"labels": ["Floor", "Sun"], "axis": "x", "mode": "min"}),
    ("align_actors", {"axis": "y", "mode": "center"}),
    ("transform_actors", {}),
    ("transform_actors", {"labels": ["Floor"], "location": [0, 0, 100],
                          "rotation": [0, 0, 45], "scale": [2, 2, 2]}),
    ("transform_actors", {"location": [0, 0, 50], "relative": True, "dry_run": False}),
    # ---- 第三轮新增的 5 个资产操作 ----
    ("rename_asset", {"source": "/Game/Props/SM_Chair",
                      "destination": "/Game/Props/SM_Chair_01"}),
    ("duplicate_asset", {"source": "/Game/Props/SM_Chair",
                         "destination": "/Game/Props/SM_Chair_Copy"}),
    ("delete_asset", {"assets": ["/Game/Tex/T_Grid"]}),
    ("delete_asset", {"assets": ["/Game/Tex", "/Game/Props/SM_Chair"], "dry_run": False,
                      "recursive": False}),
    ("find_asset_referencers", {"asset": "/Game/Mats/M_Rock"}),
    ("find_asset_referencers", {"asset": "/Game/Mats/M_Rock", "load_assets": True}),
    ("get_asset_props", {"asset": "/Game/Tex/T_Grid"}),
    # ---- 第五轮：材质实例参数 ----
    ("get_material_params", {"asset": "/Game/StarterContent/Materials/MI_Rock_A"}),
    ("set_material_params", {"asset": "/Game/StarterContent/Materials/MI_Rock_A",
                             "scalars": {"Roughness": 0.8}}),
    ("set_material_params", {"asset": "/Game/StarterContent/Materials/MI_Rock_A",
                             "vectors": {"Tint": [0.1, 0.2, 0.3]},
                             "textures": {"Albedo": "/Engine/EngineResources/DefaultTexture"},
                             "static_switch": {"UseTint": True}, "dry_run": False}),
    ("set_material_params_batch", {
        "pairs": [{"asset": "/Game/StarterContent/Materials/MI_Rock_A",
                   "params": {"Roughness": 0.1}},
                  {"asset": "/Game/StarterContent/Materials/MI_Rock_B",
                   "params": {"Roughness": 0.2}}]}),
    ("set_material_params_batch", {
        "pairs": [{"asset": "/Game/StarterContent/Materials/MI_Rock_A", "params": {}}],
        "scalars": {"Metallic": 1.0}, "dry_run": False}),
    # ---- 第四轮：批量改名 ----
    ("rename_assets", {"assets": ["/Game/Tex/T_Grid"],
                       "pattern": "^T_", "replacement": "TEX_"}),
    ("rename_assets", {"assets": ["/Game/Tex/T_Grid", "/Game/Props/SM_Chair"],
                       "pattern": "_([0-9]+)$", "replacement": "_v\\1",
                       "dry_run": False}),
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
                            "$width", "$height", "$out_dir", "$file_name", "$fov",
                            "$labels", "$dry_run", "$new_label", "$offset",
                            "$paths", "$properties", "$distance",
                            "$location", "$rotation",
                            "$source", "$destination", "$assets",
                            "$recursive", "$load_assets", "$asset",
                            "$pattern", "$replacement",
                            "$scalars", "$vectors", "$textures", "$switches",
                            "$pairs", "$clear", "$axis", "$mode", "$relative"):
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


# --------------------------------------------------------------------------
# 第二轮新增的 7 个操作
# --------------------------------------------------------------------------

def _run(backend, op, kwargs):
    """跑一段生成的代码并取回哨兵 payload。调用方负责 install/uninstall。"""
    import io
    import contextlib

    body = backend._build_body(op, kwargs)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        exec(compile(body, f"<{op}>", "exec"), {"__name__": "__test__"})
    return RemoteExecutionBackend._extract_payload(
        [{"type": "Info", "output": buffer.getvalue()}])


def test_delete_actors_defaults_to_dry_run_and_deletes_nothing():
    """默认必须是预演。删 Actor 不进 undo 栈，模型失手一次就是永久损失。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    sub = module.get_editor_subsystem(module.EditorActorSubsystem)
    before = [a.get_actor_label() for a in sub.get_all_level_actors()]
    try:
        payload = _run(backend, "delete_actors", {"labels": ["Floor"]})
        after_preview = [a.get_actor_label() for a in sub.get_all_level_actors()]
        assert payload["ok"] is True, payload.get("error")
        assert payload["result"]["dry_run"] is True
        assert payload["result"]["count"] == 1
        assert payload["result"]["would_delete"][0]["label"] == "Floor"
        assert after_preview == before, "dry_run 竟然真的删了东西"

        payload = _run(backend, "delete_actors", {"labels": ["Floor"], "dry_run": False})
        after_real = [a.get_actor_label() for a in sub.get_all_level_actors()]
        assert payload["ok"] is True, payload.get("error")
        assert payload["result"]["dry_run"] is False
        assert "Floor" not in after_real
        assert len(after_real) == len(before) - 1
    finally:
        fake_unreal.uninstall()


def test_delete_actors_refuses_whole_batch_when_one_label_is_missing():
    """一个名字找不到就整体拒绝。删一半留一半会让调用方无法判断当前状态。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    sub = module.get_editor_subsystem(module.EditorActorSubsystem)
    before = [a.get_actor_label() for a in sub.get_all_level_actors()]
    try:
        payload = _run(backend, "delete_actors",
                       {"labels": ["Floor", "根本不存在"], "dry_run": False})
        assert payload["ok"] is False
        assert "根本不存在" in payload["error"]
        assert [a.get_actor_label() for a in sub.get_all_level_actors()] == before, \
            "校验没过却已经动过 Actor 了"
    finally:
        fake_unreal.uninstall()


def test_duplicate_actor_applies_offset_and_new_label():
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    sub = module.get_editor_subsystem(module.EditorActorSubsystem)
    sub.actors[0].set_actor_location(fake_unreal.Vector(100.0, 0.0, 0.0))
    try:
        payload = _run(backend, "duplicate_actor",
                       {"actor_label": "Floor", "new_label": "FloorCopy",
                        "offset": [200.0, 0.0, 0.0]})
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["source"] == "Floor"
        assert result["duplicated"]["label"] == "FloorCopy"
        # offset 是相对位移，不是绝对坐标——这是最容易被误用的点
        assert result["duplicated"]["location"] == [300.0, 0.0, 0.0]
        assert "FloorCopy" in [a.get_actor_label() for a in sub.get_all_level_actors()]
    finally:
        fake_unreal.uninstall()


def test_rename_actor_verifies_the_new_label():
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    sub = module.get_editor_subsystem(module.EditorActorSubsystem)
    try:
        payload = _run(backend, "rename_actor", {"actor_label": "Floor", "new_label": "地板"})
        assert payload["ok"] is True, payload.get("error")
        assert payload["result"]["old_label"] == "Floor"
        assert payload["result"]["new_label"] == "地板"
        assert "地板" in [a.get_actor_label() for a in sub.get_all_level_actors()]
    finally:
        fake_unreal.uninstall()


def test_get_actor_props_walks_dot_paths_and_reports_per_path_errors():
    """点路径下钻是这个工具的全部价值：Actor 本身没有 intensity，在 light_component 上。

    而且必须逐条报错——一条路径写错不该让另外几条读成功的一起丢掉。
    """
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        payload = _run(backend, "get_actor_props",
                       {"actor_label": "Floor",
                        "paths": ["light_component.intensity", "不存在的属性"]})
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["properties"]["light_component.intensity"] == 6.0
        assert "不存在的属性" in result["errors"]
        assert "light_component.intensity" not in result["errors"]
    finally:
        fake_unreal.uninstall()


def test_set_actor_props_reads_back_the_applied_value():
    """写完必须回读。UE 有一堆 setter 会静默忽略非法值，报「成功」是撒谎。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    sub = module.get_editor_subsystem(module.EditorActorSubsystem)
    try:
        payload = _run(backend, "set_actor_props",
                       {"actor_label": "Floor",
                        "properties": {"light_component.intensity": 8.5}})
        assert payload["ok"] is True, payload.get("error")
        assert payload["result"]["applied"]["light_component.intensity"] == 8.5
        assert payload["result"]["failed"] == {}
        # 真的写进对象了，不是只写进返回值
        actor = next(a for a in sub.get_all_level_actors() if a.get_actor_label() == "Floor")
        assert actor.get_editor_property("light_component").get_editor_property("intensity") == 8.5
    finally:
        fake_unreal.uninstall()


def test_set_actor_props_raises_when_every_path_fails():
    """全部失败必须报错，不能返回一个 applied 为空的「成功」。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        payload = _run(backend, "set_actor_props",
                       {"actor_label": "Floor", "properties": {"nope.deep.path": 1}})
        assert payload["ok"] is False
        assert "nope.deep.path" in payload["error"]
    finally:
        fake_unreal.uninstall()


def test_save_level_reports_which_call_succeeded():
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        payload = _run(backend, "save_level", {})
        assert payload["ok"] is True, payload.get("error")
        assert payload["result"]["saved_current"] is True
    finally:
        fake_unreal.uninstall()


def test_save_level_falls_back_then_fails_with_actionable_message():
    """两个保存 API 都返回 False 时，要告诉用户「关卡从没保存过」而不是干巴巴一句失败。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    level_sub = fake_unreal._LevelEditorSubsystem()
    level_sub.saved_current_level = False
    level_sub.saved_all_dirty = False
    fake_unreal.install(level_subsystem=level_sub)
    try:
        payload = _run(backend, "save_level", {})
        assert payload["ok"] is False
        assert "另存为" in payload["error"], "错误信息要给出可执行的下一步"
    finally:
        fake_unreal.uninstall()


def test_focus_viewport_moves_camera_and_returns_previous_state():
    """挪视口是有副作用的操作，必须把原位置回传，否则用户没法恢复。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    level_sub = module.get_editor_subsystem(module.LevelEditorSubsystem)
    before = level_sub.get_level_viewport_camera_info("KEY")
    try:
        payload = _run(backend, "focus_viewport", {"actor_label": "Floor", "distance": 300.0})
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["target"] == "Floor"
        assert result["previous_location"] == [round(before[0].x, 2),
                                               round(before[0].y, 2),
                                               round(before[0].z, 2)]
        assert level_sub.invalidated >= 1, "挪完相机必须让视口重绘，否则画面不刷新"
        after = level_sub.get_level_viewport_camera_info("KEY")
        assert [round(after[0].x, 2), round(after[0].y, 2), round(after[0].z, 2)] \
            == result["camera_location"]
    finally:
        fake_unreal.uninstall()


def test_focus_viewport_on_whole_level_uses_scene_bounds():
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        payload = _run(backend, "focus_viewport", {})
        assert payload["ok"] is True, payload.get("error")
        assert payload["result"]["target"] == "(整个关卡)"
    finally:
        fake_unreal.uninstall()


def test_find_assets_reports_class_so_the_model_can_tell_them_apart():
    """旧版只返回路径字符串，模型分不清材质和贴图。现在每条都带 class，另有汇总。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        payload = _run(backend, "find_assets", {"path": "/Game"})
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["total_matched"] == 3
        classes = {a["class"] for a in result["assets"]}
        assert classes == {"StaticMesh", "Material", "Texture2D"}
        assert result["class_summary"]["StaticMesh"] == 1
    finally:
        fake_unreal.uninstall()


def test_find_assets_filters_by_class_name():
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        payload = _run(backend, "find_assets", {"path": "/Game", "class_name": "Material"})
        assert payload["ok"] is True, payload.get("error")
        assert payload["result"]["total_matched"] == 1
        assert payload["result"]["assets"][0]["class"] == "Material"
    finally:
        fake_unreal.uninstall()


def test_find_assets_reports_true_total_even_when_limit_truncates():
    """被 limit 截断时 total_matched 必须是真实匹配数。

    实机踩过：原来在 append 之后就 break，于是 total_matched 变成「给了你几条」，
    而 class_summary 也退化成「前 N 条的类型分布」。模型会据此以为整个目录就这些资产。
    """
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        payload = _run(backend, "find_assets", {"path": "/Game", "limit": 1})
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["total_matched"] == 3, "total_matched 应该是真实匹配数，不是返回条数"
        assert result["returned"] == 1
        assert result["truncated"] is True
        assert result["class_summary"]["StaticMesh"] == 1
        assert len(result["assets"]) == 1
        assert "截断" in result["note"]
    finally:
        fake_unreal.uninstall()


def test_restore_viewport_puts_the_camera_back_exactly():
    """focus_viewport 挪完相机后，必须能用 previous_* 精确还原。

    实机踩过：拿「不带 label 的 focus_viewport」当还原用，结果它会重新框一遍
    整个场景包围盒，相机直接飞到 -12600 的荒野上。所以补了这个精确还原入口。
    """
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    level_sub = module.get_editor_subsystem(module.LevelEditorSubsystem)
    original = level_sub.get_level_viewport_camera_info("KEY")
    original_loc = [original[0].x, original[0].y, original[0].z]
    original_rot = [original[1].roll, original[1].pitch, original[1].yaw]
    try:
        moved = _run(backend, "focus_viewport", {"actor_label": "Floor", "distance": 300.0})
        assert moved["ok"] is True, moved.get("error")
        now = level_sub.get_level_viewport_camera_info("KEY")
        assert [now[0].x, now[0].y, now[0].z] != original_loc, "相机没被挪动，测试没意义"

        payload = _run(backend, "restore_viewport",
                       {"location": moved["result"]["previous_location"],
                        "rotation": moved["result"]["previous_rotation"]})
        assert payload["ok"] is True, payload.get("error")
        back = level_sub.get_level_viewport_camera_info("KEY")
        assert [round(v, 2) for v in (back[0].x, back[0].y, back[0].z)] == original_loc
        assert [round(v, 2) for v in (back[1].roll, back[1].pitch, back[1].yaw)] == original_rot
    finally:
        fake_unreal.uninstall()


def test_focus_viewport_ignores_world_spanning_background_actors():
    """包围盒必须剔掉地形这类跨世界对象。

    实机踩过：AiNpcGame 关卡里 Landscape 在 -100800~75600，把它算进包围盒后
    中心点落到 12 万单位外，视口一挪过去画面全是荒野，什么都看不见。
    """
    import fake_unreal

    backend = RemoteExecutionBackend()
    actor_sub = fake_unreal._ActorSubsystem()
    landscape = fake_unreal._Actor("Landscape", "Landscape")
    landscape.set_actor_location(fake_unreal.Vector(-100800.0, -100800.0, 100.0))
    actor_sub.actors.append(landscape)
    fake_unreal.install(actor_subsystem=actor_sub)
    try:
        payload = _run(backend, "focus_viewport", {"distance": 600.0})
        assert payload["ok"] is True, payload.get("error")
        loc = payload["result"]["camera_location"]
        # Floor 在原点、Sun 在 z=1000，剔掉 Landscape 后中心应在原点附近，
        # 相机落在几百单位内；如果 Landscape 被算进去，x/y 会是负十几万。
        assert abs(loc[0]) < 2000 and abs(loc[1]) < 2000, \
            f"包围盒被 Landscape 拉走了，相机落在 {loc}"
    finally:
        fake_unreal.uninstall()


# ---- 第三轮：资产操作 ----

def test_rename_asset_moves_the_package_and_verifies_disk_state():
    """改名要回读确认。真机上实测过 delete_asset 返回 False 但其实删掉了，
    所以这些接口的返回值不能盲信，必须查磁盘。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    assets = fake_unreal._FakeAssetSubsystem()
    fake_unreal.install(asset_subsystem=assets)
    try:
        payload = _run(backend, "rename_asset", {
            "source": "/Game/Props/SM_Chair",
            "destination": "/Game/Props/SM_Chair_01",
        })
        assert payload["ok"] is True, payload.get("error")
        assert payload["result"]["destination"] == "/Game/Props/SM_Chair_01"
        assert "/Game/Props/SM_Chair_01" in assets.assets
        assert "/Game/Props/SM_Chair" not in assets.assets
    finally:
        fake_unreal.uninstall()


def test_rename_asset_refuses_to_overwrite_an_existing_asset():
    """目标已存在必须拒绝。覆盖等于静默丢掉别人的资产。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    assets = fake_unreal._FakeAssetSubsystem()
    fake_unreal.install(asset_subsystem=assets)
    try:
        payload = _run(backend, "rename_asset", {
            "source": "/Game/Props/SM_Chair",
            "destination": "/Game/Mats/M_Rock",
        })
        assert payload["ok"] is False
        assert "已存在" in payload["error"]
        # 两边都还在，一个字节都没动
        assert "/Game/Props/SM_Chair" in assets.assets
        assert "/Game/Mats/M_Rock" in assets.assets
    finally:
        fake_unreal.uninstall()


def test_rename_asset_reports_missing_source_with_a_hint():
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install(asset_subsystem=fake_unreal._FakeAssetSubsystem())
    try:
        payload = _run(backend, "rename_asset", {
            "source": "/Game/Nope/Missing",
            "destination": "/Game/Nope/Renamed",
        })
        assert payload["ok"] is False
        assert "find_assets" in payload["error"], "错误信息要指向下一步动作，不能只说找不到"
    finally:
        fake_unreal.uninstall()


def test_duplicate_asset_leaves_the_original_alone():
    import fake_unreal

    backend = RemoteExecutionBackend()
    assets = fake_unreal._FakeAssetSubsystem()
    fake_unreal.install(asset_subsystem=assets)
    try:
        payload = _run(backend, "duplicate_asset", {
            "source": "/Game/Tex/T_Grid",
            "destination": "/Game/Tex/T_Grid_Copy",
        })
        assert payload["ok"] is True, payload.get("error")
        assert "/Game/Tex/T_Grid" in assets.assets
        assert "/Game/Tex/T_Grid_Copy" in assets.assets
        assert assets.assets["/Game/Tex/T_Grid_Copy"]["class"] == "Texture2D"
    finally:
        fake_unreal.uninstall()


def test_delete_asset_defaults_to_dry_run_and_reports_what_would_go():
    """资产删除同样默认预演。这是 Force Delete，不进撤销栈。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    assets = fake_unreal._FakeAssetSubsystem()
    fake_unreal.install(asset_subsystem=assets)
    try:
        payload = _run(backend, "delete_asset", {"assets": ["/Game/Tex/T_Grid"]})
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["dry_run"] is True
        assert result["would_delete"][0]["kind"] == "asset"
        assert "/Game/Tex/T_Grid" in assets.assets, "预演阶段不能真删"
    finally:
        fake_unreal.uninstall()


def test_delete_asset_really_deletes_when_dry_run_is_false():
    import fake_unreal

    backend = RemoteExecutionBackend()
    assets = fake_unreal._FakeAssetSubsystem()
    fake_unreal.install(asset_subsystem=assets)
    try:
        payload = _run(backend, "delete_asset", {
            "assets": ["/Game/Tex/T_Grid"], "dry_run": False,
        })
        assert payload["ok"] is True, payload.get("error")
        assert payload["result"]["dry_run"] is False
        assert "/Game/Tex/T_Grid" not in assets.assets
    finally:
        fake_unreal.uninstall()


def test_delete_asset_treats_a_directory_as_a_directory():
    """传目录路径时应该报告里面有几个资产，而不是「资产不存在」。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    assets = fake_unreal._FakeAssetSubsystem()
    assets.dirs.add("/Game/Tex")
    fake_unreal.install(asset_subsystem=assets)
    try:
        payload = _run(backend, "delete_asset", {"assets": ["/Game/Tex"]})
        assert payload["ok"] is True, payload.get("error")
        item = payload["result"]["would_delete"][0]
        assert item["kind"] == "directory"
        assert item["asset_count"] == 1
    finally:
        fake_unreal.uninstall()


def test_delete_asset_refuses_whole_batch_when_one_path_is_missing():
    """一批里有一个找不到就整批拒绝。删一半留一半，调用方无法判断当前状态。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    assets = fake_unreal._FakeAssetSubsystem()
    fake_unreal.install(asset_subsystem=assets)
    try:
        payload = _run(backend, "delete_asset", {
            "assets": ["/Game/Tex/T_Grid", "/Game/Nope/Nothing"],
            "dry_run": False,
        })
        assert payload["ok"] is False
        assert "/Game/Nope/Nothing" in payload["error"]
        assert "/Game/Tex/T_Grid" in assets.assets, "整批拒绝时一个都不能删"
    finally:
        fake_unreal.uninstall()


def test_find_asset_referencers_warns_when_something_uses_the_asset():
    import fake_unreal

    backend = RemoteExecutionBackend()
    assets = fake_unreal._FakeAssetSubsystem(referencers={
        "/Game/Mats/M_Rock": ["/Game/Props/SM_Chair", "/Game/Maps/Demo"],
    })
    fake_unreal.install(asset_subsystem=assets)
    try:
        payload = _run(backend, "find_asset_referencers", {"asset": "/Game/Mats/M_Rock"})
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["referencer_count"] == 2
        assert "引用" in result["note"]
    finally:
        fake_unreal.uninstall()


def test_find_asset_referencers_says_it_is_safe_when_nothing_uses_it():
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install(asset_subsystem=fake_unreal._FakeAssetSubsystem())
    try:
        payload = _run(backend, "find_asset_referencers", {"asset": "/Game/Tex/T_Grid"})
        assert payload["ok"] is True, payload.get("error")
        assert payload["result"]["referencer_count"] == 0
        assert "安全" in payload["result"]["note"]
    finally:
        fake_unreal.uninstall()


def test_get_asset_props_reads_the_size_through_blueprint_getters():
    """贴图尺寸必须走 blueprint_get_size_*。

    实测：UE 5.8 的 Texture2D 上 `get_editor_property("dimensions")` 会抛
    `Failed to find property 'dimensions'`，只有 blueprint_get_size_x/y 拿得到。
    """
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install(asset_subsystem=fake_unreal._FakeAssetSubsystem())
    try:
        payload = _run(backend, "get_asset_props", {"asset": "/Game/Tex/T_Grid"})
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["class"] == "Texture2D"
        assert result["properties"]["size"] == [64, 64]
        assert result["properties"]["srgb"] is True
        # 桩只给了 srgb / compression_settings，其它贴图字段取不到应该进 errors
        # 而不是让整个调用失败
        assert "lod_group" in result["errors"]
    finally:
        fake_unreal.uninstall()


def test_get_asset_props_does_not_probe_material_fields_on_a_texture():
    """要确认是按类分派的：贴图不该去读 blend_mode 这种材质字段，
    否则 errors 里会堆一片噪音，真正有用的信息被埋掉。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install(asset_subsystem=fake_unreal._FakeAssetSubsystem())
    try:
        payload = _run(backend, "get_asset_props", {"asset": "/Game/Tex/T_Grid"})
        errors = payload["result"]["errors"]
        assert "blend_mode" not in errors, f"不该去读材质字段，errors={list(errors)}"
        assert "two_sided" not in errors
    finally:
        fake_unreal.uninstall()


def test_rename_assets_dry_run_reports_the_plan_and_changes_nothing():
    """批量改名默认预演。真机跑过一次才知道这条有多必要——见下一条。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install(asset_subsystem=fake_unreal._FakeAssetSubsystem())
    try:
        payload = _run(
            backend,
            "rename_assets",
            {"assets": ["/Game/Tex/T_Grid"], "pattern": "^T_", "replacement": "TEX_"},
        )
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["dry_run"] is True
        assert result["count"] == 1
        assert result["plan"][0]["destination"] == "/Game/Tex/TEX_Grid"
        # 预演不能真改
        check = _run(backend, "get_asset_props", {"asset": "/Game/Tex/T_Grid"})
        assert check["ok"] is True
    finally:
        fake_unreal.uninstall()


def test_rename_assets_refuses_a_batch_that_collapses_to_one_name():
    r"""真机踩过的坑：pattern 写宽了会让一批资产收敛到同一个目标名。

    第一次真跑时 pattern=r"_\d+$" + replacement="" 把 SM_Item_01/02/03
    全变成 SM_Item，只有第一个成功、另外两个失败，而且这种「成功一半」
    让调用方无法判断当前处于什么状态。现在批次内部查重，整批拒绝。
    """
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install(asset_subsystem=fake_unreal._FakeAssetSubsystem())
    try:
        # 先造三个带尾号的资产
        for i in (1, 2, 3):
            _run(
                backend,
                "duplicate_asset",
                {"source": "/Game/Tex/T_Grid", "destination": f"/Game/Tex/Batch_{i:02d}"},
            )
        payload = _run(
            backend,
            "rename_assets",
            {
                "assets": ["/Game/Tex/Batch_01", "/Game/Tex/Batch_02", "/Game/Tex/Batch_03"],
                "pattern": "_[0-9]+$",
                "replacement": "",
                "dry_run": False,
            },
        )
        assert payload["ok"] is False
        assert "撞" in payload["error"]
        # 整批拒绝：三个都还在原名下
        for i in (1, 2, 3):
            check = _run(backend, "get_asset_props", {"asset": f"/Game/Tex/Batch_{i:02d}"})
            assert check["ok"] is True, f"Batch_{i:02d} 不该被改掉"
    finally:
        fake_unreal.uninstall()


def test_rename_assets_really_renames_when_names_stay_unique():
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install(asset_subsystem=fake_unreal._FakeAssetSubsystem())
    try:
        for i in (1, 2):
            _run(
                backend,
                "duplicate_asset",
                {"source": "/Game/Tex/T_Grid", "destination": f"/Game/Tex/Pick_{i:02d}"},
            )
        payload = _run(
            backend,
            "rename_assets",
            {
                "assets": ["/Game/Tex/Pick_01", "/Game/Tex/Pick_02"],
                "pattern": "_([0-9]+)$",
                "replacement": "_v\\1",
                "dry_run": False,
            },
        )
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["renamed_count"] == 2
        assert result["failed_count"] == 0
        for i in (1, 2):
            check = _run(backend, "get_asset_props", {"asset": f"/Game/Tex/Pick_v{i:02d}"})
            assert check["ok"] is True, f"Pick_v{i:02d} 应该存在"
    finally:
        fake_unreal.uninstall()


def test_rename_assets_refuses_the_whole_batch_when_one_source_is_missing():
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install(asset_subsystem=fake_unreal._FakeAssetSubsystem())
    try:
        payload = _run(
            backend,
            "rename_assets",
            {
                "assets": ["/Game/Tex/T_Grid", "/Game/Tex/NoSuchThing"],
                "pattern": "^T_",
                "replacement": "TEX_",
                "dry_run": False,
            },
        )
        assert payload["ok"] is False
        assert "不存在" in payload["error"]
        check = _run(backend, "get_asset_props", {"asset": "/Game/Tex/T_Grid"})
        assert check["ok"] is True, "整批拒绝时 T_Grid 不该被改名"
    finally:
        fake_unreal.uninstall()


def test_rename_assets_skips_assets_the_pattern_does_not_match():
    """没匹配上的资产既不改、也不算失败——它们只是不在计划里。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install(asset_subsystem=fake_unreal._FakeAssetSubsystem())
    try:
        payload = _run(
            backend,
            "rename_assets",
            {
                "assets": ["/Game/Tex/T_Grid", "/Game/Props/SM_Chair"],
                "pattern": "^T_",
                "replacement": "TEX_",
            },
        )
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["count"] == 1, result
        assert result["skipped"] == 1, result
    finally:
        fake_unreal.uninstall()


# ---- 第五轮：材质实例参数 ----

def test_get_material_params_lists_all_four_kinds():
    """参数名是改参数的前提：实例上到底有哪些参数，只能靠这一次枚举。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        payload = _run(backend, "get_material_params", {"asset": "/Game/Mats/MI_Rock_A"})
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["scalar"]["Roughness"] == 0.5
        assert result["vector"]["Tint"] == [1.0, 0.5, 0.25, 1.0]
        assert result["texture"]["Albedo"] == "/Engine/EngineResources/DefaultTexture"
        assert result["static_switch"]["UseTint"] is False
        assert result["total"] == 5
    finally:
        fake_unreal.uninstall()


def test_set_material_params_defaults_to_dry_run_and_changes_nothing():
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    try:
        eas = module.get_editor_subsystem(module.EditorAssetSubsystem)
        before = eas.material_params["/Game/Mats/MI_Rock_A"]["scalar"]["Roughness"]
        payload = _run(backend, "set_material_params",
                       {"asset": "/Game/Mats/MI_Rock_A", "scalars": {"Roughness": 0.9}})
        assert payload["ok"] is True, payload.get("error")
        assert payload["result"]["dry_run"] is True
        assert payload["result"]["count"] == 1
        assert eas.material_params["/Game/Mats/MI_Rock_A"]["scalar"]["Roughness"] == before
    finally:
        fake_unreal.uninstall()


def test_set_material_params_judges_success_by_readback_not_return_value():
    """真机上这个 setter 写成功了也返回 False。成败必须以回读为准。

    桩照抄了这个怪行为（恒返回 False），所以只要模板改成"看返回值"这条就会红。
    """
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    try:
        eas = module.get_editor_subsystem(module.EditorAssetSubsystem)
        payload = _run(backend, "set_material_params",
                       {"asset": "/Game/Mats/MI_Rock_A", "scalars": {"Roughness": 0.75},
                        "dry_run": False})
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["applied"], result
        item = result["applied"][0]
        assert item["returned"] is False, "桩应该照抄真引擎恒返回 False 的行为"
        assert abs(item["readback"] - 0.75) < 1e-6, item["readback"]
        assert eas.material_params["/Game/Mats/MI_Rock_A"]["scalar"]["Roughness"] == 0.75
    finally:
        fake_unreal.uninstall()


def test_set_material_params_rejects_unknown_names_before_writing_anything():
    """写错参数名在真机上不报错，会静默写进空气并读回默认值 1.0。

    所以必须在动手之前用枚举出的名字挡住。
    """
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    try:
        eas = module.get_editor_subsystem(module.EditorAssetSubsystem)
        payload = _run(backend, "set_material_params",
                       {"asset": "/Game/Mats/MI_Rock_A",
                        "scalars": {"NoSuchParam": 1.0}, "dry_run": False})
        assert payload["ok"] is False, payload
        assert "不存在" in payload["error"]
        assert "NoSuchParam" in payload["error"]
        assert "NoSuchParam" not in eas.material_params["/Game/Mats/MI_Rock_A"]["scalar"]
    finally:
        fake_unreal.uninstall()


def test_set_material_params_refuses_to_touch_a_parent_material():
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        payload = _run(backend, "set_material_params",
                       {"asset": "/Game/Mats/M_Rock", "scalars": {"Roughness": 0.9},
                        "dry_run": False})
        assert payload["ok"] is False, payload
        assert "材质实例" in payload["error"]
    finally:
        fake_unreal.uninstall()


def test_set_material_params_batch_defaults_to_dry_run():
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    try:
        eas = module.get_editor_subsystem(module.EditorAssetSubsystem)
        before_a = eas.material_params["/Game/Mats/MI_Rock_A"]["scalar"]["Roughness"]
        before_b = eas.material_params["/Game/Mats/MI_Rock_B"]["scalar"]["Roughness"]
        payload = _run(backend, "set_material_params_batch", {
            "pairs": [{"asset": "/Game/Mats/MI_Rock_A", "params": {"Roughness": 0.1}},
                      {"asset": "/Game/Mats/MI_Rock_B", "params": {"Roughness": 0.2}}]})
        assert payload["ok"] is True, payload.get("error")
        assert payload["result"]["dry_run"] is True
        assert payload["result"]["count"] == 2
        assert eas.material_params["/Game/Mats/MI_Rock_A"]["scalar"]["Roughness"] == before_a
        assert eas.material_params["/Game/Mats/MI_Rock_B"]["scalar"]["Roughness"] == before_b
    finally:
        fake_unreal.uninstall()


def test_set_material_params_batch_applies_to_every_target():
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    try:
        eas = module.get_editor_subsystem(module.EditorAssetSubsystem)
        payload = _run(backend, "set_material_params_batch", {
            "pairs": [{"asset": "/Game/Mats/MI_Rock_A", "params": {"Roughness": 0.1}},
                      {"asset": "/Game/Mats/MI_Rock_B", "params": {"Roughness": 0.2}}],
            "dry_run": False})
        assert payload["ok"] is True, payload.get("error")
        result = payload["result"]
        assert result["applied_count"] == 2
        assert result["failed_count"] == 0
        assert eas.material_params["/Game/Mats/MI_Rock_A"]["scalar"]["Roughness"] == 0.1
        assert eas.material_params["/Game/Mats/MI_Rock_B"]["scalar"]["Roughness"] == 0.2
    finally:
        fake_unreal.uninstall()


def test_set_material_params_batch_shared_scalars_apply_to_all():
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    try:
        eas = module.get_editor_subsystem(module.EditorAssetSubsystem)
        payload = _run(backend, "set_material_params_batch", {
            "pairs": [{"asset": "/Game/Mats/MI_Rock_A", "params": {}},
                      {"asset": "/Game/Mats/MI_Rock_B", "params": {}}],
            "scalars": {"Metallic": 0.6}, "dry_run": False})
        assert payload["ok"] is True, payload.get("error")
        assert eas.material_params["/Game/Mats/MI_Rock_A"]["scalar"]["Metallic"] == 0.6
        assert eas.material_params["/Game/Mats/MI_Rock_B"]["scalar"]["Metallic"] == 0.6
    finally:
        fake_unreal.uninstall()


def test_set_material_params_batch_refuses_the_whole_batch_on_one_missing_asset():
    import fake_unreal

    backend = RemoteExecutionBackend()
    module = fake_unreal.install()
    try:
        eas = module.get_editor_subsystem(module.EditorAssetSubsystem)
        before = eas.material_params["/Game/Mats/MI_Rock_A"]["scalar"]["Roughness"]
        payload = _run(backend, "set_material_params_batch", {
            "pairs": [{"asset": "/Game/Mats/MI_Rock_A", "params": {"Roughness": 0.1}},
                      {"asset": "/Game/Mats/MI_DoesNotExist", "params": {"Roughness": 0.2}}],
            "dry_run": False})
        assert payload["ok"] is False, payload
        assert "MI_DoesNotExist" in payload["error"]
        assert eas.material_params["/Game/Mats/MI_Rock_A"]["scalar"]["Roughness"] == before
    finally:
        fake_unreal.uninstall()


def test_set_material_params_batch_refuses_a_non_instance_in_the_batch():
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        payload = _run(backend, "set_material_params_batch", {
            "pairs": [{"asset": "/Game/Mats/MI_Rock_A", "params": {"Roughness": 0.1}},
                      {"asset": "/Game/Mats/M_Rock", "params": {"Roughness": 0.2}}],
            "dry_run": False})
        assert payload["ok"] is False, payload
        assert "不是材质实例" in payload["error"]
    finally:
        fake_unreal.uninstall()


# ---- 第六轮：选区 / 批量对齐 / 批量变换 ----

def test_get_selection_reads_what_the_user_clicked():
    """选区工具的核心价值：用户不用口述 label，agent 直接问"你选了啥"。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    sub = fake_unreal._ActorSubsystem()
    sub.set_selected_level_actors([sub.actors[0], sub.actors[1]])
    fake_unreal.install(actor_subsystem=sub)
    try:
        payload = _run(backend, "get_selection", {})
        assert payload["ok"] is True, payload
        result = payload["result"]
        assert result["count"] == 2, result
        labels = [a["label"] for a in result["actors"]]
        assert labels == ["Floor", "Sun"], labels
        # 每条都要带 class 和 location，否则模型没法判断这是不是它要找的东西
        assert result["actors"][0]["class"] == "StaticMeshActor"
        assert result["actors"][0]["location"] == [0.0, 0.0, 0.0]
    finally:
        fake_unreal.uninstall()


def test_get_selection_says_so_when_nothing_is_selected():
    import fake_unreal

    backend = RemoteExecutionBackend()
    sub = fake_unreal._ActorSubsystem()
    sub.clear_actor_selection_set()
    fake_unreal.install(actor_subsystem=sub)
    try:
        payload = _run(backend, "get_selection", {})
        assert payload["ok"] is True, payload
        assert payload["result"]["count"] == 0
        # 空选区不能只返回 0 就完事——要指个下一步，否则模型会去猜
        assert "list_actors" in payload["result"]["note"]
    finally:
        fake_unreal.uninstall()


def test_select_actors_actually_moves_the_editor_selection():
    import fake_unreal

    backend = RemoteExecutionBackend()
    sub = fake_unreal._ActorSubsystem()
    fake_unreal.install(actor_subsystem=sub)
    try:
        payload = _run(backend, "select_actors", {"labels": ["Sun"]})
        assert payload["ok"] is True, payload
        assert payload["result"]["count"] == 1
        assert [a.get_actor_label() for a in sub.get_selected_level_actors()] == ["Sun"]
        # clear=True 是默认值，再选一批应当把旧的顶掉而不是叠加
        payload = _run(backend, "select_actors", {"labels": ["Floor"]})
        assert payload["result"]["count"] == 1
        assert [a.get_actor_label() for a in sub.get_selected_level_actors()] == ["Floor"]
        # clear=False 则是追加
        payload = _run(backend, "select_actors", {"labels": ["Sun"], "clear": False})
        assert payload["result"]["count"] == 2, payload
    finally:
        fake_unreal.uninstall()


def test_select_actors_with_no_labels_and_clear_empties_the_selection():
    import fake_unreal

    backend = RemoteExecutionBackend()
    sub = fake_unreal._ActorSubsystem()
    sub.set_selected_level_actors(list(sub.actors))
    fake_unreal.install(actor_subsystem=sub)
    try:
        payload = _run(backend, "select_actors", {"labels": [], "clear": True})
        assert payload["ok"] is True, payload
        assert payload["result"]["count"] == 0
        assert sub.get_selected_level_actors() == []
    finally:
        fake_unreal.uninstall()


def test_select_actors_reports_a_missing_label_without_touching_the_selection():
    """一条坏名字不该让选区变成一半新一半旧——那是比报错更难查的状态。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    sub = fake_unreal._ActorSubsystem()
    sub.set_selected_level_actors([sub.actors[0]])
    fake_unreal.install(actor_subsystem=sub)
    try:
        payload = _run(backend, "select_actors", {"labels": ["Floor", "不存在的东西"]})
        assert payload["ok"] is False, payload
        assert "不存在的东西" in payload["error"]
        assert [a.get_actor_label() for a in sub.get_selected_level_actors()] == ["Floor"]
    finally:
        fake_unreal.uninstall()


def test_align_actors_moves_everything_onto_one_axis():
    """对齐只改指定轴，另外两轴必须原样保留——这条最容易写错。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    sub = fake_unreal._ActorSubsystem()
    sub.actors[0].set_actor_location(fake_unreal.Vector(10.0, 20.0, 30.0))
    sub.actors[1].set_actor_location(fake_unreal.Vector(-10.0, 50.0, 70.0))
    fake_unreal.install(actor_subsystem=sub)
    try:
        payload = _run(backend, "align_actors",
                       {"labels": ["Floor", "Sun"], "axis": "z", "mode": "max"})
        assert payload["ok"] is True, payload
        result = payload["result"]
        assert result["target"] == 70.0, result
        assert result["count"] == 2
        assert [round(a.get_actor_location().z, 3) for a in sub.actors] == [70.0, 70.0]
        # x / y 不能被顺手改掉
        assert round(sub.actors[0].get_actor_location().x, 3) == 10.0
        assert round(sub.actors[0].get_actor_location().y, 3) == 20.0
    finally:
        fake_unreal.uninstall()


def test_align_actors_average_mode_uses_the_mean_not_the_middle():
    """average 和 center 在三点分布上是不同的，必须真的算平均。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    sub = fake_unreal._ActorSubsystem()
    sub.actors.append(fake_unreal._Actor("Extra", "StaticMeshActor"))
    sub.actors[0].set_actor_location(fake_unreal.Vector(0.0, 0.0, 0.0))
    sub.actors[1].set_actor_location(fake_unreal.Vector(0.0, 0.0, 90.0))
    sub.actors[2].set_actor_location(fake_unreal.Vector(0.0, 0.0, 100.0))
    fake_unreal.install(actor_subsystem=sub)
    try:
        avg = _run(backend, "align_actors",
                   {"labels": ["Floor", "Sun", "Extra"], "axis": "z", "mode": "average"})
        # 三个点的平均值是 63.33…，不是中点 50 —— 这两种模式必须真的不同
        assert abs(avg["result"]["target"] - (190.0 / 3.0)) < 1e-5, avg
        # average 已经把三个都挪到 63.333 了，测 center 之前要把位置摆回去
        sub.actors[0].set_actor_location(fake_unreal.Vector(0.0, 0.0, 0.0))
        sub.actors[1].set_actor_location(fake_unreal.Vector(0.0, 0.0, 90.0))
        sub.actors[2].set_actor_location(fake_unreal.Vector(0.0, 0.0, 100.0))
        center = _run(backend, "align_actors",
                      {"labels": ["Floor", "Sun", "Extra"], "axis": "z", "mode": "center"})
        assert center["result"]["target"] == 50.0, center
    finally:
        fake_unreal.uninstall()


def test_align_actors_falls_back_to_the_editor_selection():
    """labels 留空就用选区，这是这个工具最主要的用法。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    sub = fake_unreal._ActorSubsystem()
    sub.actors[0].set_actor_location(fake_unreal.Vector(0.0, 0.0, 0.0))
    sub.actors[1].set_actor_location(fake_unreal.Vector(0.0, 0.0, 500.0))
    sub.set_selected_level_actors(list(sub.actors))
    fake_unreal.install(actor_subsystem=sub)
    try:
        payload = _run(backend, "align_actors", {"axis": "z", "mode": "min"})
        assert payload["ok"] is True, payload
        assert payload["result"]["count"] == 2
        assert [round(a.get_actor_location().z, 3) for a in sub.actors] == [0.0, 0.0]
    finally:
        fake_unreal.uninstall()


def test_align_actors_refuses_a_single_target():
    import fake_unreal

    backend = RemoteExecutionBackend()
    sub = fake_unreal._ActorSubsystem()
    fake_unreal.install(actor_subsystem=sub)
    try:
        payload = _run(backend, "align_actors", {"labels": ["Floor"], "axis": "z"})
        assert payload["ok"] is False, payload
        assert "至少" in payload["error"]
    finally:
        fake_unreal.uninstall()


def test_align_actors_rejects_an_unknown_axis():
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        payload = _run(backend, "align_actors", {"axis": "w", "mode": "min"})
        assert payload["ok"] is False, payload
        assert "axis" in payload["error"]
    finally:
        fake_unreal.uninstall()


def test_transform_actors_defaults_to_dry_run_and_touches_nothing():
    import fake_unreal

    backend = RemoteExecutionBackend()
    sub = fake_unreal._ActorSubsystem()
    sub.actors[0].set_actor_location(fake_unreal.Vector(1.0, 2.0, 3.0))
    fake_unreal.install(actor_subsystem=sub)
    try:
        payload = _run(backend, "transform_actors",
                       {"labels": ["Floor"], "location": [0.0, 0.0, 900.0]})
        assert payload["ok"] is True, payload
        assert payload["result"]["dry_run"] is True
        assert payload["result"]["count"] == 1
        planned = payload["result"]["would_change"][0]
        assert planned["location"] == [1.0, 2.0, 3.0]
        assert planned["location_after"] == [0.0, 0.0, 900.0]
        # 关键：预演不能真改
        assert round(sub.actors[0].get_actor_location().z, 3) == 3.0
    finally:
        fake_unreal.uninstall()


def test_transform_actors_relative_adds_instead_of_replacing():
    """relative=True 时 location 是偏移量、scale 是乘数，两者语义不同。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    sub = fake_unreal._ActorSubsystem()
    sub.actors[0].set_actor_location(fake_unreal.Vector(100.0, 0.0, 0.0))
    sub.actors[0].set_actor_scale3d(fake_unreal.Vector(1.0, 1.0, 1.0))
    fake_unreal.install(actor_subsystem=sub)
    try:
        payload = _run(backend, "transform_actors",
                       {"labels": ["Floor"], "location": [50.0, 0.0, 0.0],
                        "scale": [2.0, 2.0, 2.0], "relative": True, "dry_run": False})
        assert payload["ok"] is True, payload
        assert round(sub.actors[0].get_actor_location().x, 3) == 150.0
        assert round(sub.actors[0].get_actor_scale3d().x, 3) == 2.0
    finally:
        fake_unreal.uninstall()


def test_transform_actors_absolute_mode_sets_the_same_value_on_everyone():
    import fake_unreal

    backend = RemoteExecutionBackend()
    sub = fake_unreal._ActorSubsystem()
    fake_unreal.install(actor_subsystem=sub)
    try:
        payload = _run(backend, "transform_actors",
                       {"labels": ["Floor", "Sun"], "rotation": [0.0, 0.0, 90.0],
                        "dry_run": False})
        assert payload["ok"] is True, payload
        for actor in sub.actors:
            assert round(actor.get_actor_rotation().yaw, 3) == 90.0
    finally:
        fake_unreal.uninstall()


def test_transform_actors_requires_at_least_one_component():
    import fake_unreal

    backend = RemoteExecutionBackend()
    fake_unreal.install()
    try:
        payload = _run(backend, "transform_actors", {"labels": ["Floor"]})
        assert payload["ok"] is False, payload
        assert "至少要给一个" in payload["error"]
    finally:
        fake_unreal.uninstall()


def test_transform_actors_reports_when_there_is_no_target_at_all():
    """既不给 labels 又没有任何选中 —— 要说清楚，而不是静默成功 0 个。"""
    import fake_unreal

    backend = RemoteExecutionBackend()
    sub = fake_unreal._ActorSubsystem()
    sub.clear_actor_selection_set()
    fake_unreal.install(actor_subsystem=sub)
    try:
        payload = _run(backend, "transform_actors", {"location": [0.0, 0.0, 10.0]})
        assert payload["ok"] is False, payload
        assert "没有任何目标" in payload["error"]
    finally:
        fake_unreal.uninstall()
