"""Backend 实现：通过 UE 官方的 Python Remote Execution 通道驱动编辑器。

为什么用它而不是自己写 HTTP 桥接：
1. 官方内置，**不需要往 UE 项目里放任何文件**，零侵入；
2. 不需要写 C++ 插件、不需要编译；
3. 通道由引擎自己维护，跨版本更稳。

工作方式：每个操作拼一段自包含的 Python 源码发给编辑器执行，
在编辑器里用哨兵前缀把结果打成 JSON 打到日志里，我们在外面从日志里捞出来。
"自包含"是刻意的——UE 的远程命令每次执行的作用域不一定共享，
所以不依赖任何上次遗留的变量，避免状态残留。

【代码模板注意】所有模板一律用 string.Template 的 $占位符，
绝不用 str.format —— 因为生成的 Python 代码里全是花括号（字典字面量），
和 format 的占位符语法冲突，之前就是在这里踩了坑。
"""

from __future__ import annotations

import json
from string import Template
from typing import Any

from .base import Backend, BackendError

SENTINEL = "@@UE5AGENT@@"

# try 块之前的公共部分：定义结果回传函数
_PRELUDE = Template(
    "import json as _json\n"
    "def _emit(_p):\n"
    '    print("$sentinel" + _json.dumps(_p, ensure_ascii=False, default=str))\n'
).substitute(sentinel=SENTINEL)

# try 的收尾：成功就回传 _result，异常就把类型/消息/堆栈一起回传
_WRAPPER_TAIL = """except Exception as _e:
    import traceback as _tb
    _emit({"ok": False, "error": "%s: %s" % (type(_e).__name__, _e),
           "traceback": _tb.format_exc()})
else:
    _emit(_result)
"""


def build(operation_body: str) -> str:
    """把操作体缩进进 try 块，拼出完整可执行代码。"""
    indented = "\n".join(
        ("    " + line) if line.strip() else line
        for line in operation_body.strip("\n").split("\n")
    )
    return (
        _PRELUDE
        + '_result = {"ok": False, "error": "未执行"}\n'
        + "try:\n"
        + indented
        + "\n"
        + _WRAPPER_TAIL
    )


def render(template_body: str, **kwargs: Any) -> str:
    """用 $占位符渲染操作体，再拼成完整代码。"""
    return build(Template(template_body).substitute(**kwargs))


def _s(value: Any) -> str:
    """把字符串嵌进生成的代码里。

    用 ensure_ascii=False 是刻意的：否则中文会变成 \\uXXXX，
    生成的代码读起来一团糟，出了问题没法直接看。生成代码可读性对调试很重要。
    """
    return json.dumps(str(value), ensure_ascii=False)


# ---------------------------------------------------------------------------
# 各操作在编辑器里执行的代码（$xxx 是占位符，其余花括号是正常 Python 语法）
# ---------------------------------------------------------------------------

BODY_GET_EDITOR_STATE = build("""
import unreal
world = None
try:
    _ues = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
    if _ues:
        world = _ues.get_editor_world()
except Exception:
    pass
_actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors()
_ppath = unreal.Paths.get_project_file_path().replace("\\\\", "/")
_pname = _ppath.rstrip("/").split("/")[-1]
if _pname.endswith(".uproject"):
    _pname = _pname[:-len(".uproject")]
_result = {
    "ok": True,
    "result": {
        "engine_version": unreal.SystemLibrary.get_engine_version(),
        "project_name": _pname,
        "project_dir": unreal.Paths.project_dir(),
        "current_level": world.get_path_name() if world else "(未知)",
        "actor_count": len(_actors),
        "is_mock": False,
    },
}
""")

TPL_LIST_ACTORS = """
import unreal
_cf = $class_filter
_nc = $name_contains
_limit = $limit
_cf = _cf.lower()
_nc = _nc.lower()
_matched = []
for _a in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors():
    try:
        _label = _a.get_actor_label()
        _cls = _a.get_class().get_name()
    except Exception:
        continue
    if _cf and _cf not in _cls.lower():
        continue
    if _nc and _nc not in _label.lower():
        continue
    _loc = _a.get_actor_location()
    _matched.append({
        "label": _label,
        "class": _cls,
        "location": [round(_loc.x, 3), round(_loc.y, 3), round(_loc.z, 3)],
    })
    if len(_matched) >= _limit:
        break
_result = {"ok": True,
           "result": {"total_matched": len(_matched), "actors": _matched}}
"""

TPL_SPAWN_ACTOR = """
import unreal
_class_name = $class_name
_loc = $location
_rot = $rotation
_label = $label
if _class_name.startswith("/"):
    _cls = unreal.EditorAssetLibrary.load_blueprint_class(_class_name)
    if _cls is None:
        raise ValueError("无法从路径加载蓝图类：" + _class_name)
else:
    _cls = getattr(unreal, _class_name, None)
    if not (isinstance(_cls, type) and issubclass(_cls, unreal.Object)):
        _cls = unreal.load_class(None, "/Script/Engine." + _class_name)
    if _cls is None:
        raise ValueError("找不到类 '%s'。请填引擎 C++ 类名，如 PointLight / StaticMeshActor。"
                         % _class_name)
_subsys = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
with unreal.ScopedEditorTransaction("UE5 Agent: Spawn " + _class_name):
    _actor = _subsys.spawn_actor_from_class(
        _cls,
        unreal.Vector(_loc[0], _loc[1], _loc[2]),
        unreal.Rotator(_rot[0], _rot[1], _rot[2]))
    if _actor is None:
        raise RuntimeError("spawn_actor_from_class 返回 None，生成失败")
    if _label:
        _actor.set_actor_label(_label)
_l = _actor.get_actor_location()
_result = {"ok": True, "result": {
    "spawned": {
        "label": _actor.get_actor_label(),
        "class": _actor.get_class().get_name(),
        "location": [round(_l.x, 3), round(_l.y, 3), round(_l.z, 3)],
    },
    "actor_count": len(_subsys.get_all_level_actors()),
}}
"""

TPL_SET_ACTOR_TRANSFORM = """
import unreal
_label = $actor_label
_loc = $location
_rot = $rotation
_scl = $scale
_subsys = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_matches = []
for _a in _subsys.get_all_level_actors():
    try:
        if _a.get_actor_label() == _label:
            _matches.append(_a)
    except Exception:
        continue
if not _matches:
    raise ValueError("当前关卡找不到名为 '%s' 的 Actor，请先用 list_actors 确认名称" % _label)
# 关卡里允许存在同名 Actor（set_actor_label 不会自动去重）。
# 如果这里不检查，就会静默改到第一个匹配上，属于最难查的那类错误。
if len(_matches) > 1:
    _locs = []
    for _m in _matches:
        _p = _m.get_actor_location()
        _locs.append("[%.0f, %.0f, %.0f]" % (_p.x, _p.y, _p.z))
    raise ValueError(
        "关卡里有 %d 个 Actor 都叫 '%s'（位置：%s），无法确定改哪一个。"
        "请先删掉重复的，或改用唯一的名称。" % (len(_matches), _label, " / ".join(_locs)))
_actor = _matches[0]

_applied = []
with unreal.ScopedEditorTransaction("UE5 Agent: Transform " + _label):
    if _loc is not None:
        _t = unreal.Vector(_loc[0], _loc[1], _loc[2])
        try:
            _actor.set_actor_location(_t, False, True)
        except TypeError:
            _actor.set_actor_location(_t, False)
        _applied.append("location")
    if _rot is not None:
        _t = unreal.Rotator(_rot[0], _rot[1], _rot[2])
        try:
            _actor.set_actor_rotation(_t, False)
        except TypeError:
            _actor.set_actor_rotation(_t)
        _applied.append("rotation")
    if _scl is not None:
        _actor.set_actor_scale3d(unreal.Vector(_scl[0], _scl[1], _scl[2]))
        _applied.append("scale")
_l = _actor.get_actor_location()
_result = {"ok": True, "result": {
    "updated": {
        "label": _actor.get_actor_label(),
        "class": _actor.get_class().get_name(),
        "location": [round(_l.x, 3), round(_l.y, 3), round(_l.z, 3)],
    },
    "applied": _applied,
}}
"""

TPL_SCREENSHOT = """
import unreal
import os as _os

_width = $width
_height = $height
_out_dir = $out_dir
_file = $file_name
_fov = $fov

_sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
_actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_world = _sub.get_editor_world()

# 目录：给了就用给的，没给就落到 <项目>/Saved/Screenshots/ue5_agent/
if _out_dir:
    _dir = _out_dir
else:
    _dir = unreal.Paths.convert_relative_path_to_full(
        unreal.Paths.project_saved_dir() + "Screenshots/ue5_agent")
if not _os.path.isdir(_dir):
    _os.makedirs(_dir)

# 相机：优先用编辑器视口当前的视角，这样截到的就是"人正在看的那一屏"。
# 视口 API 拿不到时退回场景包围盒中心，保证不会因为视口没聚焦就整个失败。
_cam_source = "viewport"
try:
    _loc, _rot = _sub.get_level_viewport_camera_info()
    if _loc is None or _rot is None:
        raise ValueError("视口相机为空")
except Exception:
    _cam_source = "scene_bounds"
    _xs, _ys, _zs = [], [], []
    for _a in _actors.get_all_level_actors():
        try:
            _p = _a.get_actor_location()
        except Exception:
            continue
        _xs.append(_p.x)
        _ys.append(_p.y)
        _zs.append(_p.z)
    if not _xs:
        raise ValueError("关卡里没有任何带位置的 Actor，无法确定取景范围")
    _cx = (min(_xs) + max(_xs)) / 2.0
    _cy = (min(_ys) + max(_ys)) / 2.0
    _cz = (min(_zs) + max(_zs)) / 2.0
    _span = max(max(_xs) - min(_xs), max(_ys) - min(_ys), max(_zs) - min(_zs))
    _dist = max(600.0, _span * 0.75)
    _loc = unreal.Vector(_cx + _dist, _cy + _dist * 0.8, _cz + _dist * 0.55)
    _rot = unreal.MathLibrary.find_look_at_rotation(
        _loc, unreal.Vector(_cx, _cy, _cz))

# 渲染目标用 transient 对象，不写进关卡包 —— 截完即弃，不留垃圾资产。
_rt = unreal.new_object(unreal.TextureRenderTarget2D)
_rt.set_editor_property("size_x", _width)
_rt.set_editor_property("size_y", _height)
_rt.set_editor_property("render_target_format", unreal.TextureRenderTargetFormat.RTF_RGBA8)

_cap = _actors.spawn_actor_from_class(unreal.SceneCapture2D, _loc, _rot)
if _cap is None:
    raise RuntimeError("生成 SceneCapture2D 失败")
try:
    _comp = _cap.get_editor_property("capture_component2d")
    _comp.set_editor_property("texture_target", _rt)
    # FINAL_COLOR_LDR 是"已经过色调映射的最终画面"，和人眼在视口里看到的一致；
    # 用 SCENE_COLOR_HDR 会得到线性空间的原图，导出的 png 会整体发暗。
    _comp.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR)
    _comp.set_editor_property("fov_angle", _fov)
    _comp.capture_scene()
    unreal.RenderingLibrary.export_render_target(_world, _rt, _dir, _file)
finally:
    # 无论成败都要把临时 Actor 删掉，否则每截一张图关卡里就多一个垃圾
    _actors.destroy_actor(_cap)

_path = _os.path.join(_dir, _file).replace("\\\\", "/")
if not _os.path.exists(_path):
    raise RuntimeError("导出后没找到文件：" + _path)
_size = _os.path.getsize(_path)
if _size <= 0:
    raise RuntimeError("导出的图片是空文件：" + _path)
_result = {"ok": True, "result": {
    "path": _path,
    "width": _width,
    "height": _height,
    "bytes": _size,
    "camera_source": _cam_source,
    "camera_location": [round(_loc.x, 2), round(_loc.y, 2), round(_loc.z, 2)],
    "camera_rotation": [round(_rot.roll, 2), round(_rot.pitch, 2), round(_rot.yaw, 2)],
    "level": _world.get_path_name() if _world else "",
}}
"""

TPL_FIND_ASSETS = """
import unreal
_path = $path
_key = $name_contains
_limit = $limit
_key = _key.lower()
_found = unreal.EditorAssetLibrary.list_assets(_path, recursive=True, include_folder=False)
_hits = []
for _item in _found:
    _s = str(_item)
    if _key and _key not in _s.lower():
        continue
    _hits.append(_s)
    if len(_hits) >= _limit:
        break
_result = {"ok": True, "result": {"total_matched": len(_hits), "assets": _hits}}
"""

TPL_RUN_PYTHON = """
import unreal
import io
import contextlib as _ctx
_code = $code
_buf = io.StringIO()
_ns = {"unreal": unreal, "__name__": "__ue5_agent__"}
_val = None
with _ctx.redirect_stdout(_buf):
    try:
        _val = eval(compile(_code, "<ue5_agent>", "eval"), _ns)
    except SyntaxError:
        exec(compile(_code, "<ue5_agent>", "exec"), _ns)
        _val = None
_result = {"ok": True, "result": {
    "stdout": _buf.getvalue(),
    "value": None if _val is None else repr(_val),
}}
"""

# ---- ToolsetRegistry：Epic 官方的工具注册表 ----

BODY_LIST_TOOLSETS = build("""
import json as _j
import unreal
_raw = unreal.ToolsetRegistry.get_all_toolset_json_schemas()
_schemas = _j.loads(_raw)
_rows = []
for _ts in _schemas:
    _tools = _ts.get("tools") or []
    _rows.append({
        "name": _ts.get("name"),
        "version": _ts.get("version"),
        "description": (_ts.get("description") or "")[:200],
        "tool_count": len(_tools),
        "tool_names": [t.get("name") for t in _tools],
    })
_rows.sort(key=lambda r: -r["tool_count"])
_result = {
    "ok": True,
    "result": {
        "toolset_count": len(_rows),
        "total_tool_count": sum(r["tool_count"] for r in _rows),
        "toolsets": _rows,
    },
}
""")

TPL_GET_TOOLSET_SCHEMA = """
import json as _j
import unreal
_name = $toolset_name
_schemas = _j.loads(unreal.ToolsetRegistry.get_all_toolset_json_schemas())
_hit = None
for _ts in _schemas:
    if _ts.get("name") == _name:
        _hit = _ts
        break
if _hit is None:
    _avail = [_ts.get("name") for _ts in _schemas]
    raise ValueError("没有名为 '%s' 的 toolset。现有：%s" % (_name, _avail))
_result = {"ok": True, "result": _hit}
"""

TPL_CALL_TOOLSET_TOOL = """
import json as _j
import time as _t
import unreal
_ts = $toolset_name
_tool = $tool_name
_args = _j.dumps($arguments, ensure_ascii=False)
_ar = unreal.ToolsetRegistry.execute_tool(_ts, _tool, _args)
_deadline = _t.time() + 60.0
while not getattr(_ar, "is_complete", True) and _t.time() < _deadline:
    _t.sleep(0.05)
_err = getattr(_ar, "error", None)
if _err:
    raise RuntimeError("工具执行失败：%s" % _err)
try:
    _val = _ar.get_value_as_json_string()
except Exception:
    _val = getattr(_ar, "value", None)
_result = {"ok": True, "result": {"tool": _tool, "value": _val}}
"""


class RemoteExecutionBackend(Backend):
    """走 UE 官方 Python Remote Execution 的后端。"""

    name = "remote_exec"

    def __init__(self, connect_timeout: float = 3.0, command_timeout: float = 120.0,
                 verbose: bool = False):
        self.connect_timeout = connect_timeout
        self.command_timeout = command_timeout
        self.verbose = verbose
        self._session: Any = None

    # -- 连接管理 --------------------------------------------------------
    def _ensure_session(self):
        if self._session is not None:
            return self._session
        # 延迟导入，避免没装 UE 的环境里 import 时出错
        import sys
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent.parent
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from ue5_remote import EditorSession

        session = EditorSession(timeout=self.connect_timeout, verbose=self.verbose)
        session.connect()
        self._session = session
        return session

    def close(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None

    # -- 核心 ------------------------------------------------------------
    def call(self, op: str, **kwargs: Any) -> dict:
        body = self._build_body(op, kwargs)
        try:
            session = self._ensure_session()
            data = session.run(body, "ExecuteFile", self.command_timeout)
        except BackendError:
            raise
        except Exception as exc:  # noqa: BLE001
            # 连接类失败就丢弃 session，下次重连（编辑器重启后能自愈）
            self.close()
            raise BackendError(f"远程执行失败（{op}）：{exc}") from exc

        if not data.get("success"):
            raise BackendError(
                f"UE 侧执行 '{op}' 抛异常：\n{self._render_output(data)[:2000]}"
            )

        payload = self._extract_payload(data.get("output") or [])
        if payload is None:
            raise BackendError(
                f"UE 侧执行 '{op}' 没有返回结果。原始输出：{self._render_output(data)[:500]}"
            )
        if not payload.get("ok"):
            message = payload.get("error") or "未知错误"
            if payload.get("traceback"):
                message += f"\n{payload['traceback']}"
            raise BackendError(f"UE 侧执行 '{op}' 出错：{message}")
        return payload.get("result") or {}

    # -- 辅助 ------------------------------------------------------------
    def _build_body(self, op: str, kwargs: dict) -> str:
        if op == "get_editor_state":
            return BODY_GET_EDITOR_STATE
        if op == "list_actors":
            return render(TPL_LIST_ACTORS,
                          class_filter=_s(kwargs.get("class_filter") or ""),
                          name_contains=_s(kwargs.get("name_contains") or ""),
                          limit=int(kwargs.get("limit") or 50))
        if op == "spawn_actor":
            return render(TPL_SPAWN_ACTOR,
                          class_name=_s(kwargs.get("class_name") or ""),
                          location=json.dumps([float(v) for v in (kwargs.get("location") or [0, 0, 0])]),
                          rotation=json.dumps([float(v) for v in (kwargs.get("rotation") or [0, 0, 0])]),
                          label=_s(kwargs.get("label") or ""))
        if op == "set_actor_transform":
            def vec(key):
                value = kwargs.get(key)
                return json.dumps([float(v) for v in value]) if value else "None"
            return render(TPL_SET_ACTOR_TRANSFORM,
                          actor_label=_s(kwargs.get("actor_label") or ""),
                          location=vec("location"), rotation=vec("rotation"), scale=vec("scale"))
        if op == "screenshot":
            return render(TPL_SCREENSHOT,
                          width=int(kwargs.get("width") or 800),
                          height=int(kwargs.get("height") or 450),
                          out_dir=_s(kwargs.get("output_dir") or ""),
                          file_name=_s(kwargs.get("file_name") or "ue5_agent_viewport.png"),
                          fov=float(kwargs.get("fov") or 90.0))
        if op == "find_assets":
            return render(TPL_FIND_ASSETS,
                          path=_s(kwargs.get("path") or "/Game"),
                          name_contains=_s(kwargs.get("name_contains") or ""),
                          limit=int(kwargs.get("limit") or 50))
        if op == "run_python":
            return render(TPL_RUN_PYTHON, code=_s(kwargs.get("code") or ""))
        if op == "list_toolsets":
            return BODY_LIST_TOOLSETS
        if op == "get_toolset_schema":
            return render(TPL_GET_TOOLSET_SCHEMA,
                          toolset_name=_s(kwargs.get("toolset_name") or ""))
        if op == "call_toolset_tool":
            toolset_name = str(kwargs.get("toolset_name") or "")
            tool_name = str(kwargs.get("tool_name") or "")
            # execute_tool 要的是【短名】，不能带 toolset 前缀。
            # 实测：传 "ToolsetRegistry.AgentSkillToolset.ListSkills" 会报
            # "Unknown tool ..."；传 "ListSkills" 才成功。
            # 而 get_all_toolset_json_schemas / get_toolset_schema 里给出的是完整名，
            # 所以这里统一把前缀剥掉，让模型两种写法都能用。
            prefix = toolset_name + "."
            short_name = tool_name[len(prefix):] if tool_name.startswith(prefix) else tool_name
            return render(TPL_CALL_TOOLSET_TOOL,
                          toolset_name=_s(toolset_name),
                          tool_name=_s(short_name),
                          arguments=json.dumps(kwargs.get("arguments") or {}, ensure_ascii=False))
        raise BackendError(f"远程执行后端不支持的操作：{op}")

    @staticmethod
    def _render_output(data: dict) -> str:
        return "\n".join(
            f"[{entry.get('type')}] {entry.get('output')}"
            for entry in (data.get("output") or [])
        )

    @staticmethod
    def _extract_payload(output: list[dict]) -> dict | None:
        """从日志里捞出哨兵标记后面那截 JSON（按花括号配平截取，防止和后续日志粘连）。"""
        for entry in output:
            text = entry.get("output") or ""
            idx = text.find(SENTINEL)
            if idx < 0:
                continue
            candidate = text[idx + len(SENTINEL):]
            start = candidate.find("{")
            if start < 0:
                continue
            depth = 0
            in_string = False
            escaped = False
            for i, ch in enumerate(candidate[start:], start):
                if in_string:
                    if escaped:
                        escaped = False
                    elif ch == "\\":
                        escaped = True
                    elif ch == '"':
                        in_string = False
                    continue
                if ch == '"':
                    in_string = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(candidate[start:i + 1])
                        except json.JSONDecodeError:
                            break
        return None