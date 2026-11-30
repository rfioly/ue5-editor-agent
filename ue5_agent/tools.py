"""工具层：给模型看的 schema + 参数校验 + 结果裁剪。

三条设计原则（都是被坑出来的）：
1. description 必须写清「什么时候用」和「什么时候不要用」，否则模型会乱选工具或干脆不调；
2. 参数一律校验，校验失败不抛异常，而是返回人能看懂的错误文本给模型去重试；
3. 工具返回值要裁剪——一次 list_actors 可能吐回上千个 Actor，直接塞进上下文会炸 token。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .backends.base import Backend, BackendError

# 单次工具结果回灌给模型的最大字符数。超出就截断并附说明。
MAX_RESULT_CHARS = 6000

_VEC3 = {
    "type": "array",
    "items": {"type": "number"},
    "minItems": 3,
    "maxItems": 3,
    "description": "三元数组，单位厘米，例如 [100, 0, 200]",
}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict
    run: Callable[..., dict]

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


# --------------------------------------------------------------------------
# 各工具实现。每个函数的入参都对应 schema 的 properties。
# 注意：这里只做「轻校验」——越界/类型这类脏数据先挡住，
# 深层的引擎语义错误留给 UE 侧报错再回灌给模型。
# --------------------------------------------------------------------------

def _tool_get_editor_state(backend: Backend, **_: Any) -> dict:
    return backend.call("get_editor_state")


def _tool_list_actors(
    backend: Backend,
    class_filter: str = "",
    name_contains: str = "",
    limit: int = 50,
) -> dict:
    limit = max(1, min(int(limit), 200))
    result = backend.call(
        "list_actors",
        class_filter=class_filter or "",
        name_contains=name_contains or "",
        limit=limit,
    )
    # 只回传模型决策必需的字段，省 token
    actors = [
        {
            "label": a.get("label"),
            "class": a.get("class"),
            "location": a.get("location"),
        }
        for a in (result.get("actors") or [])
    ]
    return {"total_matched": result.get("total_matched", len(actors)), "actors": actors}


def _tool_spawn_actor(
    backend: Backend,
    class_name: str,
    location: list | None = None,
    rotation: list | None = None,
    label: str = "",
) -> dict:
    if not class_name or not str(class_name).strip():
        raise ValueError("class_name 不能为空。请填引擎类名，例如 StaticMeshActor / PointLight / DirectionalLight。")
    return backend.call(
        "spawn_actor",
        class_name=str(class_name).strip(),
        location=[float(v) for v in (location or [0, 0, 0])],
        rotation=[float(v) for v in (rotation or [0, 0, 0])],
        label=label or "",
    )


def _tool_set_actor_transform(
    backend: Backend,
    actor_label: str,
    location: list | None = None,
    rotation: list | None = None,
    scale: list | None = None,
) -> dict:
    if not actor_label or not str(actor_label).strip():
        raise ValueError("actor_label 不能为空。请先用 list_actors 查出准确的 Actor 名称。")
    if location is None and rotation is None and scale is None:
        raise ValueError("至少要给出 location / rotation / scale 中的一个，否则这次调用没有意义。")
    return backend.call(
        "set_actor_transform",
        actor_label=str(actor_label).strip(),
        location=[float(v) for v in location] if location else None,
        rotation=[float(v) for v in rotation] if rotation else None,
        scale=[float(v) for v in scale] if scale else None,
    )


def _tool_find_assets(
    backend: Backend,
    path: str = "/Game",
    name_contains: str = "",
    limit: int = 50,
) -> dict:
    limit = max(1, min(int(limit), 200))
    return backend.call(
        "find_assets",
        path=path or "/Game",
        name_contains=name_contains or "",
        limit=limit,
    )


def _tool_run_python(backend: Backend, code: str) -> dict:
    if not code or not str(code).strip():
        raise ValueError("code 不能为空。请传入一段要在 UE 编辑器内执行的 Python 代码。")
    return backend.call("run_python", code=str(code))


# ---- ToolsetRegistry：Epic 5.8 自带的能力注册表 ----
# 注意：它不是"830 个工具随便用"。当前探到的实际情况是只有少数 toolset 注册上台
# （AgentSkillToolset、BehaviorTreeTools 等），更多要靠启用对应的 Editor Toolset 插件。
# 所以定位是"在专用工具做不到时先去这里找找"，而不是主力。

def _tool_list_toolsets(backend: Backend) -> dict:
    return backend.call("list_toolsets")


def _tool_get_toolset_schema(backend: Backend, toolset_name: str) -> dict:
    if not toolset_name or not str(toolset_name).strip():
        raise ValueError("toolset_name 不能为空。请先用 list_toolsets 查出可用的名字。")
    return backend.call("get_toolset_schema", toolset_name=str(toolset_name).strip())


def _tool_call_toolset_tool(backend: Backend, toolset_name: str, tool_name: str,
                            arguments: dict | None = None) -> dict:
    if not toolset_name or not tool_name:
        raise ValueError("toolset_name 和 tool_name 都不能为空。请先用 list_toolsets 与 "
                         "get_toolset_schema 确认工具名和它的参数结构。")
    if arguments is not None and not isinstance(arguments, dict):
        raise ValueError("arguments 必须是对象（字典），例如 {\"skillPath\": \"/Game/...\"}")
    return backend.call("call_toolset_tool", toolset_name=str(toolset_name).strip(),
                        tool_name=str(tool_name).strip(), arguments=arguments or {})


def _tool_screenshot(
    backend: Backend,
    width: int = 800,
    height: int = 450,
    output_dir: str = "",
    file_name: str = "",
    fov: float = 90.0,
) -> dict:
    width = int(width)
    height = int(height)
    if width < 64 or height < 64:
        raise ValueError("width / height 不能小于 64，太小了什么也看不清。常用 800x450 或 1280x720。")
    if width > 3840 or height > 3840:
        raise ValueError("width / height 不能大于 3840，再大导出会很慢且文件巨大。")
    if not (10.0 <= float(fov) <= 170.0):
        raise ValueError("fov 必须在 10 到 170 度之间，常用 90。")
    return backend.call(
        "screenshot",
        width=width,
        height=height,
        output_dir=str(output_dir or ""),
        file_name=str(file_name or "ue5_agent_viewport.png"),
        fov=float(fov),
    )


def build_tools(backend: Backend) -> dict[str, Tool]:
    """把后端绑定到工具定义上，返回 name -> Tool 的注册表。"""

    def bind(fn: Callable[..., dict]) -> Callable[..., dict]:
        return lambda **kwargs: fn(backend, **kwargs)

    tools = [
        Tool(
            name="get_editor_state",
            description=(
                "查看当前 UE 编辑器状态：引擎版本、项目名、当前关卡、Actor 总数。"
                "在开始任何操作前、或不确定用户指的是哪个关卡时，先用这个工具建立上下文。"
                "无参数、开销极小，可以放心调用。"
            ),
            parameters={"type": "object", "properties": {}},
            run=bind(_tool_get_editor_state),
        ),
        Tool(
            name="list_actors",
            description=(
                "列出当前关卡里的 Actor（名称、类名、位置）。"
                "当用户提到『场景里有什么』『某个 Actor 在哪』『一共有几个』时必须先调用它，"
                "不要凭记忆猜测 Actor 名称——改属性/移动位置前要先用它拿到准确的 label。"
                "不要用它来找资产文件（.uasset），找资产请用 find_assets。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "class_filter": {
                        "type": "string",
                        "description": "按类名做包含匹配，如 'Light' 能同时匹配 PointLight 和 DirectionalLight。留空表示不筛。",
                    },
                    "name_contains": {
                        "type": "string",
                        "description": "按 Actor 名称做包含匹配，留空表示不筛。",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "最多返回多少条，默认 50，上限 200。结果太多时请配合筛选条件。",
                    },
                },
            },
            run=bind(_tool_list_actors),
        ),
        Tool(
            name="spawn_actor",
            description=(
                "在关卡里生成一个新的 Actor。用户说『放一个/加一盏/创建一个』时用这个。"
                "class_name 要填引擎的 C++ 类名而不是中文描述，常用："
                "StaticMeshActor（空网格体）、PointLight（点光源）、DirectionalLight（平行光）、"
                "SpotLight、RectLight、CameraActor、PlayerStart、TargetPoint、TriggerBox、TextRenderActor。"
                "只生成空 Actor 是有意义的；如果需要指定具体模型，生成后用 run_python 加载 StaticMesh 赋给它。"
                "注意：这个操作会真实修改关卡（可用 Ctrl+Z 撤销）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "class_name": {"type": "string", "description": "引擎类名，如 PointLight、StaticMeshActor。"},
                    "location": {**_VEC3, "description": "生成位置，单位厘米。省略则为世界原点。"},
                    "rotation": {**_VEC3, "description": "旋转（Roll, Pitch, Yaw），单位度。省略则为零旋转。"},
                    "label": {"type": "string", "description": "给 Actor 起的名字（显示在 World Outliner 里），便于后续精确引用。建议总是填。"},
                },
                "required": ["class_name"],
            },
            run=bind(_tool_spawn_actor),
        ),
        Tool(
            name="set_actor_transform",
            description=(
                "修改已存在 Actor 的位置、旋转或缩放。"
                "前置条件：必须先用 list_actors 拿到准确的 actor_label，不要猜名字。"
                "三个 transform 参数至少给一个。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "actor_label": {"type": "string", "description": "要修改的 Actor 名称，须与 list_actors 返回的 label 完全一致。"},
                    "location": {**_VEC3, "description": "新的世界坐标，单位厘米。"},
                    "rotation": {**_VEC3, "description": "新的旋转（Roll, Pitch, Yaw），单位度。"},
                    "scale": {**_VEC3, "description": "新的缩放倍数，如 [2, 2, 2]。"},
                },
                "required": ["actor_label"],
            },
            run=bind(_tool_set_actor_transform),
        ),
        Tool(
            name="screenshot",
            description=(
                "从编辑器当前视口相机的位置拍一张场景截图，写到磁盘并返回图片的绝对路径。"
                "当你需要『亲眼确认』自己刚才的改动是否生效时（放了灯是不是变亮了、Actor 位置对不对、"
                "材质是不是真的换上了），用这个工具，而不是凭想象向用户断言结果。"
                "返回的是文件路径，不会把图像内容读进来——需要看画面就打开这个路径。"
                "相机默认跟编辑器视口一致，所以用户正在看的那一屏就是截到的那一屏；"
                "想看别的角度，先用 run_python 调 set_level_viewport_camera_info 挪相机再截。"
                "注意：这是编辑器视口的场景渲染，**不含 Slate UI**（看不到面板、菜单、Content Browser）。"
                "截图期间会临时生成一个 SceneCapture2D，截完立即删除，不会残留在关卡里，也不会弄脏关卡。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "width": {"type": "integer", "description": "图片宽度像素，默认 800，范围 64–3840。"},
                    "height": {"type": "integer", "description": "图片高度像素，默认 450，范围 64–3840。"},
                    "output_dir": {
                        "type": "string",
                        "description": "保存目录的绝对路径。省略则存到 <项目>/Saved/Screenshots/ue5_agent/。",
                    },
                    "file_name": {
                        "type": "string",
                        "description": "文件名（含 .png）。省略则用 ue5_agent_viewport.png，会覆盖同名旧文件。",
                    },
                    "fov": {"type": "number", "description": "相机水平视场角（度），默认 90，范围 10–170。"},
                },
            },
            run=bind(_tool_screenshot),
        ),
        Tool(
            name="find_assets",
            description=(
                "在项目内容浏览器（Content Browser）里搜索资产文件，返回资产路径。"
                "当用户说『找个模型/材质/蓝图』『项目里有没有 xx 资源』时用这个。"
                "返回的是资产路径（如 /Game/Props/SM_Chair.SM_Chair），不是关卡里的 Actor；"
                "要操作关卡里的对象请用 list_actors。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "搜索起始目录，默认 /Game（项目自身内容）。引擎自带内容在 /Engine。"},
                    "name_contains": {"type": "string", "description": "按资产名做包含匹配，如 'Chair'。留空返回目录下全部。"},
                    "limit": {"type": "integer", "description": "最多返回多少条，默认 50，上限 200。"},
                },
            },
            run=bind(_tool_find_assets),
        ),
        Tool(
            name="run_python",
            description=(
                "在 UE 编辑器进程内直接执行一段 Python 代码，返回 print 输出和最后一个表达式的值。"
                "这是威力最大也最危险的兜底工具：当上面那些高级工具做不到时（比如批量改材质、导入资产、"
                "生成 LOD、操作 Sequencer），用它。"
                "编写要求：代码里必须 `import unreal`；尽量只做一件事；"
                "把关键信息 print 出来，否则你拿不到任何反馈；"
                "不要写死循环或无限等待（会卡住整个编辑器）。"
                "注意：这段代码在编辑器的 game thread 上运行，只对编辑器有效，游戏运行时不可用。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "要执行的 Python 代码，例如：import unreal\\nprint(unreal.SystemLibrary.get_engine_version())"},
                },
                "required": ["code"],
            },
            run=bind(_tool_run_python),
        ),
        Tool(
            name="list_toolsets",
            description=(
                "列出 UE 5.8 内置的 ToolsetRegistry 里当前注册了哪些能力集合，以及每个集合下的工具名。"
                "这是 Epic 官方自带的编辑器能力注册表，可以用它做到上面几个专用工具覆盖不到的事"
                "（例如行为树、Agent 技能管理等）。"
                "**使用顺序：先调 list_toolsets 看有什么 → 再调 get_toolset_schema 看某个工具的参数 → 最后 call_toolset_tool。**"
                "不要凭猜测调用工具名。无参数，开销小。"
            ),
            parameters={"type": "object", "properties": {}},
            run=bind(_tool_list_toolsets),
        ),
        Tool(
            name="get_toolset_schema",
            description=(
                "取某一个 toolset 的完整 JSON schema，里面含它全部工具的输入/输出参数定义。"
                "在用 call_toolset_tool 之前必须先调它，否则你不知道参数名和必填项。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "toolset_name": {
                        "type": "string",
                        "description": "toolset 的完整名字，须与 list_toolsets 返回的 name 完全一致。",
                    },
                },
                "required": ["toolset_name"],
            },
            run=bind(_tool_get_toolset_schema),
        ),
        Tool(
            name="call_toolset_tool",
            description=(
                "调用 ToolsetRegistry 里的一个工具。"
                "前置条件：必须先用 list_toolsets 拿到 toolset_name 和 tool_name，"
                "再用 get_toolset_schema 确认 arguments 的结构。参数名写错会直接失败。"
                "执行结果是 JSON 字符串，把它读出来向用户汇报。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "toolset_name": {"type": "string", "description": "完整 toolset 名，如 ToolsetRegistry.AgentSkillToolset。"},
                    "tool_name": {"type": "string", "description": "完整工具名，如 ToolsetRegistry.AgentSkillToolset.ListSkills。"},
                    "arguments": {
                        "type": "object",
                        "description": "工具入参对象，键名须与 get_toolset_schema 里的 inputSchema.properties 一致。无参数就传空对象。",
                    },
                },
                "required": ["toolset_name", "tool_name"],
            },
            run=bind(_tool_call_toolset_tool),
        ),
    ]
    return {t.name: t for t in tools}


def tool_schemas(tools: dict[str, Tool]) -> list[dict]:
    return [t.schema() for t in tools.values()]


def truncate_for_model(payload: Any) -> str:
    """把工具结果序列化成字符串，并做长度裁剪。"""
    import json

    text = json.dumps(payload, ensure_ascii=False, default=str)
    if len(text) <= MAX_RESULT_CHARS:
        return text
    head = text[:MAX_RESULT_CHARS]
    return (
        head
        + f"\n...[结果过长已截断，原始长度 {len(text)} 字符]"
        " 请用更精确的筛选参数重新调用，或缩小 limit。"
    )


def execute_tool(tools: dict[str, Tool], name: str, arguments: dict) -> tuple[bool, str]:
    """执行工具。返回 (是否成功, 回灌给模型的文本)。永不抛异常。"""
    tool = tools.get(name)
    if tool is None:
        available = ", ".join(tools)
        return False, f"错误：不存在名为 '{name}' 的工具。可用的工具：{available}"

    try:
        result = tool.run(**arguments)
    except TypeError as exc:
        # 参数名对不上 / 缺必填项 —— 这是最常见的模型犯错方式
        return False, (
            f"错误：调用 {name} 的参数不合法（{exc}）。"
            f"请按 schema 检查参数名与必填项，正确的参数有：{list(tool.parameters.get('properties', {}))}"
        )
    except ValueError as exc:
        return False, f"错误：{exc}"
    except BackendError as exc:
        return False, f"错误：{exc}"
    except Exception as exc:  # noqa: BLE001 - 兜底，绝不让工具异常炸掉 agent 循环
        return False, f"错误：执行 {name} 时发生未预期异常 {type(exc).__name__}: {exc}"

    return True, truncate_for_model(result)