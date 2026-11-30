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
    class_name: str = "",
    limit: int = 50,
) -> dict:
    limit = max(1, min(int(limit), 200))
    return backend.call(
        "find_assets",
        path=path or "/Game",
        name_contains=name_contains or "",
        class_name=(class_name or "").strip(),
        limit=limit,
    )


def _tool_run_python(backend: Backend, code: str) -> dict:
    if not code or not str(code).strip():
        raise ValueError("code 不能为空。请传入一段要在 UE 编辑器内执行的 Python 代码。")
    return backend.call("run_python", code=str(code))


def _require_asset_path(value: str, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} 不能为空。请先用 find_assets 拿到真实路径。")
    if not text.startswith("/Game") and not text.startswith("/Engine"):
        raise ValueError(
            f"{field} 看起来不是资产路径：{text}。资产路径以 /Game/ 或 /Engine/ 开头，"
            "例如 /Game/Props/SM_Chair（不要写成关卡对象名）。")
    return text


def _tool_rename_asset(backend: Backend, source: str, destination: str) -> dict:
    src = _require_asset_path(source, "source")
    dst = _require_asset_path(destination, "destination")
    if src.split(".")[0] == dst.split(".")[0]:
        raise ValueError("source 与 destination 相同，没有可改的。")
    return backend.call("rename_asset", source=src, destination=dst)


def _tool_rename_assets(
    backend: Backend,
    assets: list[str],
    pattern: str,
    replacement: str = "",
    dry_run: bool = True,
) -> dict:
    paths = [_require_asset_path(p, "assets") for p in (assets or [])]
    if not paths:
        raise ValueError("assets 不能为空，请给出要改名的资产路径列表。")
    if not str(pattern or "").strip():
        raise ValueError(
            "pattern 不能为空。它是一条正则，只作用于资产名（不含目录），"
            "例如把 SM_Chair_01 改成 SM_Chair 用 pattern=r'_\\d+$'。"
        )
    return backend.call(
        "rename_assets",
        assets=paths,
        pattern=str(pattern),
        replacement=str(replacement or ""),
        dry_run=bool(dry_run),
    )


def _tool_duplicate_asset(backend: Backend, source: str, destination: str) -> dict:
    src = _require_asset_path(source, "source")
    dst = _require_asset_path(destination, "destination")
    if src.split(".")[0] == dst.split(".")[0]:
        raise ValueError("source 与 destination 相同，没有可复制的。")
    return backend.call("duplicate_asset", source=src, destination=dst)


def _tool_delete_asset(
    backend: Backend,
    assets: list[str],
    dry_run: bool = True,
    recursive: bool = True,
) -> dict:
    paths = [_require_asset_path(p, "assets") for p in (assets or [])]
    if not paths:
        raise ValueError("assets 不能为空。请给出要删的资产路径列表。")
    return backend.call(
        "delete_asset", assets=paths, dry_run=bool(dry_run), recursive=bool(recursive))


def _tool_find_asset_referencers(
    backend: Backend, asset: str, load_assets: bool = False
) -> dict:
    return backend.call(
        "find_asset_referencers",
        asset=_require_asset_path(asset, "asset"),
        load_assets=bool(load_assets),
    )


def _tool_get_asset_props(backend: Backend, asset: str) -> dict:
    return backend.call("get_asset_props", asset=_require_asset_path(asset, "asset"))


def _tool_get_material_params(backend: Backend, asset: str) -> dict:
    return backend.call("get_material_params", asset=_require_asset_path(asset, "asset"))


def _tool_set_material_params(
    backend: Backend,
    asset: str,
    scalars: dict | None = None,
    vectors: dict | None = None,
    textures: dict | None = None,
    static_switch: dict | None = None,
    dry_run: bool = False,
) -> dict:
    path = _require_asset_path(asset, "asset")
    if not any((scalars, vectors, textures, static_switch)):
        raise ValueError(
            "至少给一组参数：scalars / vectors / textures / static_switch。"
            "不知道有哪些参数名就先调 get_material_params。")
    return backend.call(
        "set_material_params", asset=path,
        scalars=scalars or {}, vectors=vectors or {}, textures=textures or {},
        static_switch=static_switch or {}, dry_run=bool(dry_run))


def _tool_set_material_params_batch(
    backend: Backend,
    pairs: list,
    scalars: dict | None = None,
    dry_run: bool = True,
) -> dict:
    if not pairs:
        raise ValueError(
            "pairs 不能为空。格式是 [{\"asset\": \"/Game/X/MI_A\", \"params\": {\"Roughness\": 0.8}}]。")
    normalized = []
    for item in pairs:
        if not isinstance(item, dict):
            raise ValueError("pairs 的每一项都必须是 {asset, params} 对象。")
        path = _require_asset_path(item.get("asset"), "pairs[].asset")
        params = item.get("params") or {}
        if not isinstance(params, dict):
            raise ValueError("params 必须是一个对象，键是参数名。")
        normalized.append({"asset": path, "params": params})
    return backend.call(
        "set_material_params_batch", pairs=normalized,
        scalars=scalars or {}, dry_run=bool(dry_run))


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


# ---- 删除 / 复制 / 改名：Actor 的生命周期操作 ----

def _tool_delete_actors(
    backend: Backend,
    labels: list,
    dry_run: bool = True,
) -> dict:
    if not labels or not isinstance(labels, (list, tuple)):
        raise ValueError("labels 必须是非空数组，例如 [\"LampA\", \"LampB\"]。"
                         "请先用 list_actors 确认准确的 Actor 名称。")
    cleaned = [str(v).strip() for v in labels if str(v).strip()]
    if not cleaned:
        raise ValueError("labels 里的名称都是空的。请先用 list_actors 确认准确的 Actor 名称。")
    return backend.call("delete_actors", labels=cleaned, dry_run=bool(dry_run))


def _tool_duplicate_actor(
    backend: Backend,
    actor_label: str,
    new_label: str = "",
    offset: list | None = None,
) -> dict:
    if not actor_label or not str(actor_label).strip():
        raise ValueError("actor_label 不能为空。请先用 list_actors 查出准确的 Actor 名称。")
    values = [float(v) for v in (offset or [0.0, 0.0, 0.0])]
    if len(values) != 3:
        raise ValueError("offset 必须是 3 个数字，例如 [200, 0, 0]。")
    return backend.call(
        "duplicate_actor",
        actor_label=str(actor_label).strip(),
        new_label=str(new_label or "").strip(),
        offset=values,
    )


def _tool_rename_actor(backend: Backend, actor_label: str, new_label: str) -> dict:
    if not actor_label or not str(actor_label).strip():
        raise ValueError("actor_label 不能为空。请先用 list_actors 查出准确的 Actor 名称。")
    if not new_label or not str(new_label).strip():
        raise ValueError("new_label 不能为空。要给 Actor 起一个新名字。")
    return backend.call(
        "rename_actor",
        actor_label=str(actor_label).strip(),
        new_label=str(new_label).strip(),
    )


# ---- 属性读写：先看清再改 ----

def _tool_get_actor_props(backend: Backend, actor_label: str, paths: list) -> dict:
    if not actor_label or not str(actor_label).strip():
        raise ValueError("actor_label 不能为空。请先用 list_actors 查出准确的 Actor 名称。")
    if not paths or not isinstance(paths, (list, tuple)):
        raise ValueError(
            "paths 必须是非空数组，元素是属性路径字符串，例如 [\"light_component.intensity\"]。"
            "支持点路径逐层下钻：Actor 本身没有 intensity，强度挂在它的 light_component 上。")
    cleaned = [str(v).strip() for v in paths if str(v).strip()]
    if not cleaned:
        raise ValueError("paths 里的路径都是空的。请给出至少一个属性路径。")
    return backend.call("get_actor_props", actor_label=str(actor_label).strip(), paths=cleaned)


def _tool_set_actor_props(backend: Backend, actor_label: str, properties: dict) -> dict:
    if not actor_label or not str(actor_label).strip():
        raise ValueError("actor_label 不能为空。请先用 list_actors 查出准确的 Actor 名称。")
    if not properties or not isinstance(properties, dict):
        raise ValueError(
            "properties 必须是非空对象，键是属性路径，值是新值，"
            "例如 {\"light_component.intensity\": 8.0}。")
    return backend.call(
        "set_actor_props",
        actor_label=str(actor_label).strip(),
        properties=dict(properties),
    )


def _tool_save_level(backend: Backend) -> dict:
    return backend.call("save_level")


def _tool_focus_viewport(backend: Backend, actor_label: str = "", distance: float = 600.0) -> dict:
    distance = float(distance)
    if distance <= 0:
        raise ValueError("distance 必须大于 0，常用 600（约 6 米）。")
    if distance > 200000:
        raise ValueError("distance 太大了（超过 2 公里），会拍到一个看不见细节的远景。")
    return backend.call(
        "focus_viewport",
        actor_label=str(actor_label or "").strip(),
        distance=distance,
    )


def _triple(value, name: str) -> list:
    """校验并转成 3 个 float。向量参数（位置/旋转/缩放）共用这一份校验。"""
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{name} 必须是 3 个数字的数组，例如 [0, 0, 100]。")
    try:
        return [float(v) for v in value]
    except (TypeError, ValueError):
        raise ValueError(f"{name} 里必须都是数字，收到 {value!r}。")


def _tool_restore_viewport(backend: Backend, location: list, rotation: list) -> dict:
    return backend.call(
        "restore_viewport",
        location=_triple(location, "location"),
        rotation=_triple(rotation, "rotation"),
    )



def _tool_get_selection(backend: Backend) -> dict:
    return backend.call("get_selection")


def _tool_select_actors(backend: Backend, labels: list | None = None,
                        clear: bool = True) -> dict:
    names = [str(v).strip() for v in (labels or []) if str(v).strip()]
    if not names and not clear:
        raise ValueError(
            "labels 为空且 clear=False 什么都不会发生。"
            "要清空选区请传 clear=True；要选中特定 Actor 请传 labels。")
    return backend.call("select_actors", labels=names, clear=bool(clear))


def _tool_align_actors(backend: Backend, labels: list | None = None,
                       axis: str = "z", mode: str = "average") -> dict:
    axis = str(axis or "z").strip().lower()
    if axis not in ("x", "y", "z"):
        raise ValueError(f"axis 只能是 x / y / z，收到 {axis!r}。")
    mode = str(mode or "average").strip().lower()
    if mode not in ("min", "max", "center", "average"):
        raise ValueError(
            f"mode 只能是 min / max / center / average，收到 {mode!r}。"
            "min 对齐到最小坐标、max 到最大、center 到首尾中点、average 到平均值。")
    names = [str(v).strip() for v in (labels or []) if str(v).strip()]
    return backend.call("align_actors", labels=names, axis=axis, mode=mode)


def _tool_transform_actors(
    backend: Backend,
    labels: list | None = None,
    location: list | None = None,
    rotation: list | None = None,
    scale: list | None = None,
    relative: bool = False,
    dry_run: bool = True,
) -> dict:
    if location is None and rotation is None and scale is None:
        raise ValueError(
            "location / rotation / scale 至少要给一个，否则这个调用什么都不会发生。")
    names = [str(v).strip() for v in (labels or []) if str(v).strip()]
    payload = {
        "labels": names,
        "relative": bool(relative),
        "dry_run": bool(dry_run),
    }
    if location is not None:
        payload["location"] = _triple(location, "location")
    if rotation is not None:
        payload["rotation"] = _triple(rotation, "rotation")
    if scale is not None:
        payload["scale"] = _triple(scale, "scale")
    return backend.call("transform_actors", **payload)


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
            name="get_actor_props",
            description=(
                "读取一个 Actor 的任意属性，支持用点号逐层下钻到子组件。"
                "当用户说『这盏灯多亮』『这个模型的缩放是多少』『把它改成…之前先看看现在是什么』时用它。"
                "关键：属性大多不在 Actor 自己身上，而在它的组件上——比如光源强度的真实路径是 "
                "light_component.intensity，直接问 Actor 要 intensity 会报错。"
                "拿不准路径就先用浅的路径（如 light_component）看一层，再往下钻。"
                "返回值里的 errors 会逐条列出哪条路径读失败了，比整体报错有用得多。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "actor_label": {"type": "string", "description": "Actor 名称，须与 list_actors 返回的 label 完全一致。"},
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "属性路径数组，支持点号下钻，如 [\"light_component.intensity\", \"tags\"]。一次可传多条，减少往返。",
                    },
                },
                "required": ["actor_label", "paths"],
            },
            run=bind(_tool_get_actor_props),
        ),
        Tool(
            name="set_actor_props",
            description=(
                "写入一个 Actor 的属性，键同样支持点号下钻（如 light_component.intensity）。"
                "和 set_actor_transform 的分工：那个管位置/旋转/缩放，这个管除此之外的一切属性"
                "（亮度、颜色、阴影开关、组件参数等）。"
                "值支持布尔/数字/字符串，以及 3 元素数组（自动转 Vector）或 4 元素数组（自动转 LinearColor）。"
                "返回值里的 applied 是写完『回读』到的真实值——UE 有大量 setter 会静默忽略非法输入，"
                "所以不要以为传进去就一定生效，要看回读。"
                "不确定属性路径时，先用 get_actor_props 探一层再改。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "actor_label": {"type": "string", "description": "Actor 名称，须与 list_actors 返回的 label 完全一致。"},
                    "properties": {
                        "type": "object",
                        "description": "属性路径到新值的映射，如 {\"light_component.intensity\": 8.0}。可一次改多条。",
                    },
                },
                "required": ["actor_label", "properties"],
            },
            run=bind(_tool_set_actor_props),
        ),
        Tool(
            name="duplicate_actor",
            description=(
                "复制一个已存在的 Actor，可同时指定新名字和位置偏移。"
                "当用户说『再放一个一样的』『复制三份排成一排』时用它，比 spawn_actor 重新配一遍可靠。"
                "offset 是相对原 Actor 的位移（不是绝对坐标）：想往右排 200 厘米就传 [200, 0, 0]。"
                "新名字省略时引擎会自动编号（如 Lamp2），但建议显式命名，否则后面很难引用。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "actor_label": {"type": "string", "description": "要复制的源 Actor 名称，须与 list_actors 一致。"},
                    "new_label": {"type": "string", "description": "副本的新名字。省略则由引擎自动编号。必须与现存的任何 Actor 不重名。"},
                    "offset": {**_VEC3, "description": "相对源 Actor 的位移，单位厘米。省略则原地复制（会重叠在一起）。"},
                },
                "required": ["actor_label"],
            },
            run=bind(_tool_duplicate_actor),
        ),
        Tool(
            name="rename_actor",
            description=(
                "给 Actor 改名（改的是 World Outliner 里显示的名字，不是资产名）。"
                "改名会立刻反映到 list_actors 的返回里，后续调用都要用新名字。"
                "新名字不能和关卡里已有的 Actor 重名，否则会拒绝执行——"
                "因为重名之后所有按名字操作的工具都无法确定该动哪一个。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "actor_label": {"type": "string", "description": "当前的 Actor 名称，须与 list_actors 一致。"},
                    "new_label": {"type": "string", "description": "新名字，必须唯一。"},
                },
                "required": ["actor_label", "new_label"],
            },
            run=bind(_tool_rename_actor),
        ),
        Tool(
            name="delete_actors",
            description=(
                "删除关卡里的 Actor。**默认只预演，不真删**：第一次调用只返回『将会删掉哪些』，"
                "确认无误后再传 dry_run=false 才真正执行。这是刻意的两道门槛，"
                "因为远程执行删掉的 Actor 不进 undo 栈，删错了没法 Ctrl+Z 找回。"
                "一次可以删多个（传名字数组）。会先把所有名字都核对一遍，"
                "只要有一个找不到就整体拒绝，不会删一半留一半。"
                "删除资产文件（.uasset）请用 run_python 调 EditorAssetSubsystem，这个工具只管关卡里的 Actor。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "labels": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要删除的 Actor 名称数组，须与 list_actors 返回的 label 完全一致。",
                    },
                    "dry_run": {
                        "type": "boolean",
                        "description": "true（默认）= 只预演并返回将删除的清单；false = 真正执行删除。",
                    },
                },
                "required": ["labels"],
            },
            run=bind(_tool_delete_actors),
        ),
        Tool(
            name="focus_viewport",
            description=(
                "把编辑器视口相机移到某个 Actor 上对着它看。"
                "典型用法是 screenshot 之前先调用它：截图只截『当前视口看到的东西』，"
                "不先把视口挪过去，截到的可能是一片空地。"
                "省略 actor_label 则对准整个场景的包围盒中心（会自动剔掉地形、天空、雾这类"
                "占满整个世界的背景 Actor，否则中心点会落到十几万单位外的荒野上）。"
                "这是有副作用的操作——它会改变用户正在看的画面。"
                "所以只在真的需要看某个具体对象时才用，不要为了『保险』而每次截图前都调。"
                "返回值里带 previous_location / previous_rotation，"
                "要还原就原样传给 restore_viewport，不要用不带 label 的 focus_viewport 去『还原』。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "actor_label": {"type": "string", "description": "对准哪个 Actor，须与 list_actors 一致。省略则对准整个场景中心。"},
                    "distance": {"type": "number", "description": "相机离目标的距离（厘米），默认 600。小物体用 200–500，大场景用 2000 以上。"},
                },
            },
            run=bind(_tool_focus_viewport),
        ),
        Tool(
            name="restore_viewport",
            description=(
                "把编辑器视口相机精确设回某个坐标。用来撤销 focus_viewport 的副作用："
                "把 focus_viewport 返回的 previous_location / previous_rotation 原样传进来即可。"
                "不要用 focus_viewport 去『还原』——那会重新算一遍场景包围盒，落在哪算哪。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "location": {"type": "array", "items": {"type": "number"}, "description": "相机位置 [x, y, z]，单位厘米。"},
                    "rotation": {"type": "array", "items": {"type": "number"}, "description": "相机旋转 [roll, pitch, yaw]，单位度。"},
                },
                "required": ["location", "rotation"],
            },
            run=bind(_tool_restore_viewport),
        ),
        Tool(
            name="get_selection",
            description=(
                "读出编辑器里当前选中的 Actor 列表。"
                "这是人和 agent 之间最省事的接口：用户在视口里点选一圈，"
                "你调一次这个就知道他指的是哪几个，不用让他把名字一个个打出来。"
                "只读、无参数、开销极小。"
                "如果返回 0 个，说明用户还没选，改用 list_actors 按类/名筛选。"
            ),
            parameters={"type": "object", "properties": {}},
            run=bind(_tool_get_selection),
        ),
        Tool(
            name="select_actors",
            description=(
                "在编辑器里选中指定的 Actor，让用户在视口中直接看到它们被高亮。"
                "用在「我找到了你说的那几个，是不是这些」这种确认场景——"
                "比让用户自己在几十个 Actor 里找要快得多。"
                "clear=True（默认）会先清空原有选区再选；clear=True 且 labels 为空则只清空。"
                "这个操作只改选区，不动场景，不进 undo 栈。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "labels": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要选中的 Actor 名称列表（get_actor_label 的返回值，大小写敏感）。留空配合 clear=True 表示清空选区。",
                    },
                    "clear": {
                        "type": "boolean",
                        "description": "是否先清空现有选区，默认 true。设 false 表示在现有选区上追加。",
                    },
                },
                "required": [],
            },
            run=bind(_tool_select_actors),
        ),
        Tool(
            name="align_actors",
            description=(
                "把一批 Actor 在某个轴上对齐到同一条线。"
                "labels 留空就用编辑器当前选区——这是最常用的用法：用户选好一排东西，说「对齐一下」。"
                "mode 决定对齐的基准：min 到最小坐标、max 到最大、center 到首尾中点、average 到算术平均。"
                "整批包在一个 undo 事务里，编辑器里 Ctrl+Z 能整体撤回。"
                "至少需要 2 个 Actor。只改坐标里指定的那个轴，其余两轴不动。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "labels": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要对齐的 Actor 名称。留空则使用编辑器当前选区。",
                    },
                    "axis": {
                        "type": "string",
                        "enum": ["x", "y", "z"],
                        "description": "在哪根轴上对齐，默认 z（让一排物体站在同一高度）。",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["min", "max", "center", "average"],
                        "description": "对齐基准：min / max / center / average，默认 average。",
                    },
                },
                "required": [],
            },
            run=bind(_tool_align_actors),
        ),
        Tool(
            name="transform_actors",
            description=(
                "批量改一批 Actor 的位置 / 旋转 / 缩放。"
                "labels 留空就用编辑器当前选区。"
                "relative=False（默认）是绝对赋值——所有目标变成同一个坐标；"
                "relative=True 是把给的值当成偏移量叠加，scale 则按比例相乘。"
                "**默认 dry_run=True，只返回计划不动手**，因为一次改一批很容易看错轴；"
                "确认计划无误后再传 dry_run=False。整批在一个 undo 事务里。"
                "只改一个 Actor 请用 set_actor_transform（那个没有 dry_run，直接生效）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "labels": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要变换的 Actor 名称。留空则使用编辑器当前选区。",
                    },
                    "location": {
                        "type": "array", "items": {"type": "number"},
                        "description": "位置 [x, y, z]，单位厘米。relative=True 时是偏移量。",
                    },
                    "rotation": {
                        "type": "array", "items": {"type": "number"},
                        "description": "旋转 [roll, pitch, yaw]，单位度。relative=True 时是增量。",
                    },
                    "scale": {
                        "type": "array", "items": {"type": "number"},
                        "description": "缩放 [x, y, z]。relative=True 时与原值相乘，否则直接赋值。",
                    },
                    "relative": {
                        "type": "boolean",
                        "description": "true=相对偏移（位置相加、缩放相乘），false=绝对赋值。默认 false。",
                    },
                    "dry_run": {
                        "type": "boolean",
                        "description": "true=只返回计划不改场景，默认 true。确认后传 false 才真正执行。",
                    },
                },
                "required": [],
            },
            run=bind(_tool_transform_actors),
        ),
        Tool(
            name="save_level",
            description=(
                "把当前关卡存盘。**不会自动保存**，需要显式调用。"
                "为什么不自动保存：agent 每改一步就落盘，一旦某步改错就再也没有回退余地了，"
                "而编辑器内的撤销栈在远程执行里并不可靠。所以什么时候保存由你判断——"
                "通常是一批改动都做完、并且用 screenshot 确认过效果之后再存。"
                "如果关卡从来没保存过（没有磁盘路径），这个工具会失败并提示需要先手动另存为一次。"
            ),
            parameters={"type": "object", "properties": {}},
            run=bind(_tool_save_level),
        ),
        Tool(
            name="find_assets",
            description=(
                "在项目内容浏览器（Content Browser）里搜索资产文件，返回资产路径**和资产类型**。"
                "当用户说『找个模型/材质/蓝图』『项目里有没有 xx 资源』时用这个。"
                "每条结果都带 class 字段（StaticMesh / Material / Texture2D / Blueprint…），"
                "所以能分清哪个是模型哪个是贴图——找静态网格请传 class_name='StaticMesh'。"
                "返回的是资产路径（如 /Game/Props/SM_Chair.SM_Chair），不是关卡里的 Actor；"
                "要操作关卡里的对象请用 list_actors。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "搜索起始目录，默认 /Game（项目自身内容）。引擎自带内容在 /Engine。"},
                    "name_contains": {"type": "string", "description": "按资产名做包含匹配，如 'Chair'。留空返回目录下全部。"},
                    "class_name": {
                        "type": "string",
                        "description": "按资产类名做包含匹配，如 'StaticMesh' / 'Material' / 'Texture' / 'Blueprint'。留空不限类型。",
                    },
                    "limit": {"type": "integer", "description": "最多返回多少条，默认 50，上限 200。"},
                },
            },
            run=bind(_tool_find_assets),
        ),
        Tool(
            name="rename_asset",
            description=(
                "把资产移动到新路径（改名 = 移动）。例如 /Game/Old/T_Rock → /Game/New/T_Rock_01。"
                "**这是 UE 里最容易出事的操作之一**：资产被别的关卡/蓝图引用时，改名会让引用指向新路径。"
                "已加载的引用会自动更新，没加载的不会。所以批量改名之前先对每个资产调 find_asset_referencers，"
                "确认有多少东西在用旧路径。目标路径已存在时工具会直接拒绝（不覆盖，覆盖会静默丢数据）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "现有资产路径，例如 /Game/Props/SM_Chair"},
                    "destination": {"type": "string", "description": "新路径（含文件名），例如 /Game/Props/Renamed/SM_Chair_01"},
                },
                "required": ["source", "destination"],
            },
            run=bind(_tool_rename_asset),
        ),
        Tool(
            name="rename_assets",
            description=(
                "批量改名：给一批资产路径 + 一条正则 + 替换串，一次改完。"
                "这就是「大纲/贴图批量重命名」那个一直没人解决的问题。"
                "**默认 dry_run=True，只返回改名计划**。pattern 只作用于资产名、不含目录"
                "（例如 r'_\\d+$' 去掉尾号）。一批里只要有一个不存在或目标已撞名，整批不动。"
                "改名不会自动更新未加载资产里存的旧路径，批量前先对目标跑 find_asset_referencers。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "assets": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要改名的资产路径列表，例如 [\"/Game/Tex/T_Rock_01\"]",
                    },
                    "pattern": {
                        "type": "string",
                        "description": "正则，只匹配资产名部分，例如 \"_\\d+$\" 或 \"^(T|M)_\"",
                    },
                    "replacement": {
                        "type": "string",
                        "description": "替换串，支持反引用 \\1。留空则删除匹配到的部分",
                    },
                    "dry_run": {
                        "type": "boolean",
                        "description": "默认 true 只返回计划；false 才真的改名",
                    },
                },
                "required": ["assets", "pattern"],
            },
            run=bind(_tool_rename_assets),
        ),
        Tool(
            name="duplicate_asset",
            description=(
                "复制一个资产到新路径，原件不动。用来做变体（同一张贴图的不同压缩设置、"
                "同一个材质的不同实例）。目标已存在时会拒绝，不覆盖。"
                "复制出来的资产是独立的，改它不影响原件。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "源资产路径"},
                    "destination": {"type": "string", "description": "副本路径"},
                },
                "required": ["source", "destination"],
            },
            run=bind(_tool_duplicate_asset),
        ),
        Tool(
            name="delete_asset",
            description=(
                "删除资产或整个资产目录。**默认 dry_run=True，只返回会删什么。**"
                "这是 Force Delete：不检查有没有被引用，被引用的东西会变成空引用；"
                "也不进撤销栈，删完就没了。所以要真删必须显式传 dry_run: false。"
                "一批里只要有一个路径找不到，整批拒绝，不删一半。"
                "传目录路径时会递归删除里面所有资产（recursive 控制是否递归）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "assets": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要删的资产路径或目录路径列表",
                    },
                    "dry_run": {"type": "boolean", "description": "默认 true，只报告不删"},
                    "recursive": {"type": "boolean", "description": "目录是否递归，默认 true"},
                },
                "required": ["assets"],
            },
            run=bind(_tool_delete_asset),
        ),
        Tool(
            name="find_asset_referencers",
            description=(
                "查有哪些资产引用了目标资产（软引用和硬引用都算）。"
                "**改名或删除资产之前必须先调这个**，否则你无法判断会不会弄坏别人的东西。"
                "返回为空说明没人在用，改名/删除是安全的。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "asset": {"type": "string", "description": "目标资产路径"},
                    "load_assets": {
                        "type": "boolean",
                        "description": "是否加载资产来确认引用，默认 false。慢但更准",
                    },
                },
                "required": ["asset"],
            },
            run=bind(_tool_find_asset_referencers),
        ),
        Tool(
            name="get_asset_props",
            description=(
                "读资产的关键属性（贴图尺寸、压缩设置、sRGB、材质参数、LOD 组等）。"
                "只挑了最常用的只读字段，取不到的字段直接跳过不报错。"
                "要读任意属性或写属性请用 run_python——资产类太多，通用点路径读写没法保证正确。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "asset": {"type": "string", "description": "资产路径"},
                },
                "required": ["asset"],
            },
            run=bind(_tool_get_asset_props),
        ),
        Tool(
            name="get_material_params",
            description=(
                "读材质或材质实例的全部参数：标量、向量、贴图、静态开关，一次给全。"
                "父材质和材质实例都能读，接口是同一套。这是改参数前必须先走的一步——"
                "材质实例上到底有哪些参数名，只能这样枚举出来。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "asset": {"type": "string",
                              "description": "材质或材质实例路径，例如 /Game/Materials/MI_Rock"},
                },
                "required": ["asset"],
            },
            run=bind(_tool_get_material_params),
        ),
        Tool(
            name="set_material_params",
            description=(
                "改一个材质实例的参数并回读确认。父材质本身改不了（用 run_python）。"
                "参数名先过一遍枚举校验：写错名字会整批拒绝，不会静默写进一个不存在的参数。"
                "返回的 readback 是改完重新读回来的值，不是把入参回显。"
                "**改完不会自动存盘**，要落盘用 save_asset / run_python。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "asset": {"type": "string", "description": "材质实例路径"},
                    "scalars": {"type": "object",
                                "description": "标量参数，例如 {\"Roughness\": 0.8}"},
                    "vectors": {"type": "object",
                                "description": "向量参数，值是 3 或 4 个数，例如 {\"Tint\": [1, 0.5, 0.25]}"},
                    "textures": {"type": "object",
                                 "description": "贴图参数，值是贴图资产路径"},
                    "static_switch": {"type": "object",
                                      "description": "静态开关，值是 true / false"},
                    "dry_run": {"type": "boolean",
                                "description": "true 只返回会改什么。默认 false（单目标、有回读，风险可控）"},
                },
                "required": ["asset"],
            },
            run=bind(_tool_set_material_params),
        ),
        Tool(
            name="set_material_params_batch",
            description=(
                "批量给多个材质实例改同一组参数——「同一个材质的一百个实例统一调粗糙度」"
                "这种活就是它。**默认 dry_run=True**。"
                "整批预检：有一个路径不存在、不是材质实例、或参数名对不上，整批不动。"
                "结果里每个实例给的是回读值。改完同样不自动存盘。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "pairs": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": (
                            "目标列表，每项 {\"asset\": \"路径\", \"params\": {\"参数名\": 值}}。"
                            "params 里的值可以是标量也可以是 3/4 个数的向量。"),
                    },
                    "scalars": {"type": "object",
                                "description": "所有目标共用的标量参数，会和每项的 params 合并（后者优先）"},
                    "dry_run": {"type": "boolean",
                                "description": "默认 true 只返回计划；false 才真的改"},
                },
                "required": ["pairs"],
            },
            run=bind(_tool_set_material_params_batch),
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