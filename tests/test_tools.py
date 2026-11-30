"""工具层测试：schema 合法性、参数校验、错误回灌、结果裁剪。

不需要 UE5，也不需要 pytest —— 直接 `python tests/run_all.py` 就能跑。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ue5_agent.backends.base import BackendError
from ue5_agent.backends.mock import MockBackend
from ue5_agent.tools import (  # noqa: E402
    MAX_RESULT_CHARS,
    build_tools,
    execute_tool,
    tool_schemas,
    truncate_for_model,
)


def test_schemas_are_openai_compatible():
    tools = build_tools(MockBackend())
    schemas = tool_schemas(tools)
    assert len(schemas) == 31, f"工具数量应为 31，实际 {len(schemas)}"
    for schema in schemas:
        assert schema["type"] == "function"
        fn = schema["function"]
        assert isinstance(fn["name"], str) and fn["name"]
        assert len(fn["description"]) > 30, f"{fn['name']} 的 description 太短，模型会选错工具"
        assert fn["parameters"]["type"] == "object"
        for prop in fn["parameters"].get("properties", {}).values():
            assert prop.get("description"), "每个参数都必须有 description"
            assert prop.get("type") in ("string", "integer", "number", "boolean", "array", "object")


def test_spawn_actor_actually_mutates_backend():
    backend = MockBackend()
    tools = build_tools(backend)
    before = len(backend.level)

    ok, text = execute_tool(tools, "spawn_actor",
                            {"class_name": "PointLight", "location": [500, 0, 300], "label": "LampA"})

    assert ok is True, text
    assert len(backend.level) == before + 1
    assert "LampA" in backend.actor_labels()
    assert backend.level[-1]["location"] == [500.0, 0.0, 300.0]


def test_missing_required_argument_returns_error_not_raise():
    """模型忘传必填参数是最常见的失误，必须被转成可读文本回灌，而不是抛异常。"""
    tools = build_tools(MockBackend())
    ok, text = execute_tool(tools, "spawn_actor", {})
    assert ok is False
    assert "错误" in text
    assert "class_name" in text, "错误信息里应提示缺哪个参数，模型才能自我修正"


def test_wrong_argument_name_is_caught():
    tools = build_tools(MockBackend())
    ok, text = execute_tool(tools, "spawn_actor", {"class_names": "PointLight"})
    assert ok is False
    assert "参数" in text


def test_business_validation_message_is_actionable():
    tools = build_tools(MockBackend())
    ok, text = execute_tool(tools, "set_actor_transform", {"actor_label": "Floor"})
    assert ok is False
    assert "location" in text and "rotation" in text


def test_unknown_actor_label_is_reported():
    tools = build_tools(MockBackend())
    ok, text = execute_tool(tools, "set_actor_transform",
                            {"actor_label": "不存在的Actor", "location": [1, 2, 3]})
    assert ok is False
    assert "找不到" in text


def test_backend_error_is_converted_to_text():
    backend = MockBackend(fail_ops={"list_actors"})
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "list_actors", {})
    assert ok is False
    assert "错误" in text and "注入的故障" in text


def test_unknown_tool_name_lists_alternatives():
    tools = build_tools(MockBackend())
    ok, text = execute_tool(tools, "delete_everything", {})
    assert ok is False
    assert "list_actors" in text, "应告诉模型有哪些工具可用"


def test_truncate_keeps_short_payload_intact():
    payload = {"actors": [{"label": "A"}], "total_matched": 1}
    assert truncate_for_model(payload) == '{"actors": [{"label": "A"}], "total_matched": 1}'


def test_truncate_cuts_long_payload():
    payload = {"actors": [{"label": f"Actor_{i}"} for i in range(5000)]}
    text = truncate_for_model(payload)
    assert len(text) < MAX_RESULT_CHARS + 200
    assert "已截断" in text, "截断时必须告诉模型发生了什么，否则它会以为结果就这些"


def test_list_actors_respects_limit():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "list_actors", {"limit": 2})
    assert ok is True
    assert text.count('"label"') == 2


def test_list_actors_filters_by_class():
    tools = build_tools(MockBackend())
    ok, text = execute_tool(tools, "list_actors", {"class_filter": "Light"})
    assert ok is True
    assert "DirectionalLight" in text
    assert "Floor" not in text


def test_backend_error_type_is_raised_by_mock_for_unknown_op():
    backend = MockBackend()
    try:
        backend.call("no_such_op")
    except BackendError as exc:
        assert "不支持的操作" in str(exc)
    else:
        raise AssertionError("未知操作应当抛 BackendError")


# ---- screenshot ----

def test_screenshot_writes_a_real_readable_png():
    """截图工具最关键的性质是「路径指向的文件真的存在、非空、是 PNG」。

    模型拿到路径后可能会直接向用户断言「我看到画面了」。如果路径是假的或文件
    是 0 字节，这个断言就是空头承诺。所以这里真去检查 PNG 魔数。
    """
    import json
    import os
    import tempfile

    directory = tempfile.mkdtemp(prefix="ue5_shot_test_")
    tools = build_tools(MockBackend())
    ok, text = execute_tool(tools, "screenshot",
                            {"width": 320, "height": 180, "output_dir": directory})

    assert ok is True, text
    payload = json.loads(text)
    path = payload["path"]
    assert os.path.isfile(path), f"返回的路径不存在：{path}"
    assert payload["bytes"] == os.path.getsize(path)
    assert payload["width"] == 320 and payload["height"] == 180
    with open(path, "rb") as handle:
        assert handle.read(8) == b"\x89PNG\r\n\x1a\n", "写出来的不是合法 PNG"
    assert "占位图" in payload["note"], "mock 必须诚实说明这是占位图，别让人以为真渲染了"


def test_screenshot_rejects_absurd_dimensions():
    tools = build_tools(MockBackend())
    ok, text = execute_tool(tools, "screenshot", {"width": 8, "height": 8})
    assert ok is False
    assert "width" in text and "height" in text

    ok, text = execute_tool(tools, "screenshot", {"fov": 400})
    assert ok is False
    assert "fov" in text


def test_screenshot_schema_documents_the_ui_limitation():
    """description 必须写明「不含 Slate UI」，否则模型会以为截到了面板。"""
    tools = build_tools(MockBackend())
    description = tools["screenshot"].description
    assert "Slate" in description
    assert "删除" in description, "要说明临时 Actor 会被清理，否则用户不敢用"


def test_asset_tools_reject_actor_labels_masquerading_as_paths():
    """最常见的错法：把 Actor 的 label 当成资产路径传进来。

    模型分不清「关卡里的对象」和「资产」是常态，所以这一层要挡住并给出提示。
    """
    backend = MockBackend()
    tools = build_tools(backend)
    for name, args in (
        ("rename_asset", {"source": "DirectionalLight", "destination": "/Game/X/X"}),
        ("get_asset_props", {"asset": "Floor"}),
        ("find_asset_referencers", {"asset": "SM_Chair"}),
    ):
        ok, text = execute_tool(tools, name, args)
        assert ok is False, f"{name} 应该拒绝裸名字"
        assert "/Game" in text, f"{name} 的报错要示范正确写法"


def test_delete_asset_tool_defaults_to_dry_run():
    """工具层的默认值必须是预演。签名改了测试会立刻红。"""
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "delete_asset", {"assets": ["/Game/Textures/T_Grid"]})
    assert ok is True, text
    assert backend.assets, "预演阶段不能真删"
    assert "dry_run" in text


def test_asset_tools_round_trip_through_the_mock_backend():
    """复一份、改个名、查引用、删掉——整条链路走得通。"""
    backend = MockBackend()
    tools = build_tools(backend)

    ok, text = execute_tool(tools, "duplicate_asset", {
        "source": "/Game/Textures/T_Grid", "destination": "/Game/Textures/T_Grid_Copy"})
    assert ok is True, text

    ok, text = execute_tool(tools, "rename_asset", {
        "source": "/Game/Textures/T_Grid_Copy", "destination": "/Game/Textures/T_Grid_v2"})
    assert ok is True, text

    ok, text = execute_tool(tools, "find_asset_referencers", {
        "asset": "/Game/StarterContent/Materials/M_Rock"})
    assert ok is True, text
    assert "referencer_count" in text

    ok, text = execute_tool(tools, "delete_asset", {
        "assets": ["/Game/Textures/T_Grid_v2"], "dry_run": False})
    assert ok is True, text
    assert not any("T_Grid_v2" in a["path"] for a in backend.assets)


def test_rename_assets_tool_defaults_to_dry_run():
    """批量改名比单个改名危险得多，默认必须是预演。"""
    backend = MockBackend()
    tools = build_tools(backend)
    before = [a["path"] for a in backend.assets]

    ok, text = execute_tool(tools, "rename_assets", {
        "assets": ["/Game/Textures/T_Grid"], "pattern": "^T_", "replacement": "TEX_"})
    assert ok is True, text
    assert '"dry_run": true' in text
    assert [a["path"] for a in backend.assets] == before, "预演不该改任何东西"


def test_rename_assets_tool_requires_a_pattern():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "rename_assets", {"assets": ["/Game/Textures/T_Grid"]})
    assert ok is False
    assert "pattern" in text


def test_rename_assets_tool_rejects_actor_labels_as_paths():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "rename_assets", {
        "assets": ["DirectionalLight"], "pattern": "^D", "replacement": "L"})
    assert ok is False
    assert "/Game" in text


# ---- 第五轮：材质实例参数 ----

def test_get_material_params_lists_every_parameter_kind():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "get_material_params", {
        "asset": "/Game/StarterContent/Materials/MI_Rock_A"})
    assert ok is True, text
    assert "Roughness" in text and "Tint" in text and "Albedo" in text
    assert "UseTint" in text


def test_set_material_params_requires_at_least_one_group():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "set_material_params", {
        "asset": "/Game/StarterContent/Materials/MI_Rock_A"})
    assert ok is False
    assert "get_material_params" in text


def test_set_material_params_rejects_actor_labels_as_paths():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "set_material_params", {
        "asset": "DirectionalLight", "scalars": {"Roughness": 0.9}})
    assert ok is False
    assert "/Game" in text


def test_set_material_params_writes_and_reads_back_through_the_mock():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "set_material_params", {
        "asset": "/Game/StarterContent/Materials/MI_Rock_A",
        "scalars": {"Roughness": 0.42}, "dry_run": False})
    assert ok is True, text
    assert "0.42" in text
    assert backend.material_params["/Game/StarterContent/Materials/MI_Rock_A"]["scalar"]["Roughness"] == 0.42


def test_set_material_params_batch_defaults_to_dry_run():
    backend = MockBackend()
    tools = build_tools(backend)
    before = backend.material_params["/Game/StarterContent/Materials/MI_Rock_A"]["scalar"]["Roughness"]
    ok, text = execute_tool(tools, "set_material_params_batch", {
        "pairs": [{"asset": "/Game/StarterContent/Materials/MI_Rock_A",
                   "params": {"Roughness": 0.05}}]})
    assert ok is True, text
    assert '"dry_run": true' in text
    assert backend.material_params["/Game/StarterContent/Materials/MI_Rock_A"]["scalar"]["Roughness"] == before


def test_set_material_params_batch_normalizes_and_applies():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "set_material_params_batch", {
        "pairs": [
            {"asset": "/Game/StarterContent/Materials/MI_Rock_A", "params": {"Roughness": 0.05}},
            {"asset": "/Game/StarterContent/Materials/MI_Rock_B", "params": {"Roughness": 0.06}},
        ], "dry_run": False})
    assert ok is True, text
    assert backend.material_params["/Game/StarterContent/Materials/MI_Rock_A"]["scalar"]["Roughness"] == 0.05
    assert backend.material_params["/Game/StarterContent/Materials/MI_Rock_B"]["scalar"]["Roughness"] == 0.06


def test_set_material_params_batch_rejects_empty_pairs():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "set_material_params_batch", {"pairs": []})
    assert ok is False
    assert "pairs" in text


def test_set_material_params_batch_rejects_actor_labels_inside_pairs():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "set_material_params_batch", {
        "pairs": [{"asset": "Floor", "params": {"Roughness": 0.1}}]})
    assert ok is False
    assert "/Game" in text


def test_get_selection_tool_exposes_what_the_backend_says():
    backend = MockBackend()
    tools = build_tools(backend)
    backend.call("select_actors", labels=["Floor"])
    ok, text = execute_tool(tools, "get_selection", {})
    assert ok is True, text
    assert "Floor" in text
    assert '"count": 1' in text


def test_select_actors_tool_rejects_an_empty_noop_call():
    """labels 为空 + clear=False 是什么都不会发生的一次调用，要当场说清楚。"""
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "select_actors", {"labels": [], "clear": False})
    assert ok is False, text
    assert "clear" in text


def test_select_actors_tool_drops_blank_labels():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "select_actors", {"labels": ["Floor", "  ", ""]})
    assert ok is True, text
    assert '"count": 1' in text


def test_align_actors_tool_rejects_a_bad_axis_before_hitting_the_backend():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "align_actors", {"axis": "w"})
    assert ok is False, text
    assert "axis" in text
    # 校验在工具层就挡住，不该把这次调用记进后端
    assert not any(op == "align_actors" for op, _ in backend.call_log)


def test_align_actors_tool_rejects_a_bad_mode():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "align_actors", {"mode": "median"})
    assert ok is False, text
    assert "median" in text


def test_align_actors_tool_uses_the_selection_when_labels_are_omitted():
    backend = MockBackend()
    tools = build_tools(backend)
    backend.call("select_actors", labels=["Floor", "DirectionalLight"])
    ok, text = execute_tool(tools, "align_actors", {"axis": "z", "mode": "min"})
    assert ok is True, text
    assert '"count": 2' in text
    # DirectionalLight 原本在 z=1000，对齐到 min 之后应该落到 0
    assert backend.level[1]["location"][2] == 0.0


def test_transform_actors_tool_requires_one_component():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "transform_actors", {"labels": ["Floor"]})
    assert ok is False, text
    assert "至少要给一个" in text


def test_transform_actors_tool_rejects_a_malformed_vector():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "transform_actors",
                            {"labels": ["Floor"], "location": [1, 2]})
    assert ok is False, text
    assert "location" in text
    assert "3 个数字" in text


def test_transform_actors_tool_defaults_to_dry_run():
    backend = MockBackend()
    tools = build_tools(backend)
    before = [list(a["location"]) for a in backend.level]
    ok, text = execute_tool(tools, "transform_actors",
                            {"labels": ["Floor"], "location": [9.0, 9.0, 9.0]})
    assert ok is True, text
    assert '"dry_run": true' in text
    assert [list(a["location"]) for a in backend.level] == before


def test_transform_actors_tool_applies_when_dry_run_is_false():
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "transform_actors",
                            {"labels": ["Floor"], "location": [9.0, 9.0, 9.0],
                             "dry_run": False})
    assert ok is True, text
    assert backend.level[0]["location"] == [9.0, 9.0, 9.0]


def test_transform_actors_tool_negative_scale_is_allowed():
    """负缩放是合法的镜像手段，不该被当成非法输入挡下来。"""
    backend = MockBackend()
    tools = build_tools(backend)
    ok, text = execute_tool(tools, "transform_actors",
                            {"labels": ["Floor"], "scale": [-1.0, 1.0, 1.0],
                             "dry_run": False})
    assert ok is True, text
    assert backend.level[0]["scale"] == [-1.0, 1.0, 1.0]
