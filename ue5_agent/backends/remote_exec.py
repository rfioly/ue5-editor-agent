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

# ---- 选区：编辑器里选了什么，agent 就能操作什么 ----
# 这是人和 agent 之间最自然的一个接口：用户在视口里 Ctrl+点一圈，
# 然后说"把这些对齐/挪一下/重新选一批"，不用先口述一堆 label。
TPL_GET_SELECTION = """
import unreal
_subsys = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_sel = _subsys.get_selected_level_actors()
_picked = []
for _a in _sel:
    try:
        _p = _a.get_actor_location()
        _picked.append({
            "label": _a.get_actor_label(),
            "class": _a.get_class().get_name(),
            "location": [round(_p.x, 3), round(_p.y, 3), round(_p.z, 3)],
        })
    except Exception:
        continue
_result = {"ok": True, "result": {
    "count": len(_picked),
    "actors": _picked,
    "note": (_picked and "这些是编辑器里当前选中的 Actor。"
             or "编辑器里当前没有选中任何 Actor，请先在视口里点选，或改用 list_actors。"),
}}
"""

# labels 为空且 clear 为真时清空选区；labels 非空时先把选区清掉再选新的（clear 默认真）。
TPL_SELECT_ACTORS = """
import unreal
_labels = $labels
_clear = $clear
_subsys = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
if _clear and not _labels:
    _subsys.clear_actor_selection_set()
    _result = {"ok": True, "result": {
        "count": 0, "selected": [], "note": "已清空选区。",
    }}
else:
    _by_label = {}
    for _a in _subsys.get_all_level_actors():
        try:
            _by_label.setdefault(_a.get_actor_label(), []).append(_a)
        except Exception:
            continue
    _targets = []
    _missing = []
    _ambiguous = []
    for _lb in _labels:
        _hit = _by_label.get(_lb) or []
        if not _hit:
            _missing.append(_lb)
        elif len(_hit) > 1:
            _ambiguous.append("%s(x%d)" % (_lb, len(_hit)))
        else:
            _targets.append(_hit[0])
    if _missing or _ambiguous:
        raise ValueError(
            "选区没有改变。找不到：%s；重名无法确定：%s。请先用 list_actors 确认。"
            % (", ".join(_missing) or "无", ", ".join(_ambiguous) or "无"))
    # set_selected_level_actors 的 docstring 是 "Clear the current world editor
    # selection and select the provided actors" —— 它是替换，不是追加。
    # 想往现有选区上加东西，只能逐个 set_actor_selection_state(actor, True)。
    if _clear:
        _subsys.clear_actor_selection_set()
    if _targets:
        if _clear:
            _subsys.set_selected_level_actors(_targets)
        else:
            for _t in _targets:
                _subsys.set_actor_selection_state(_t, True)
    _now = _subsys.get_selected_level_actors()
    _result = {"ok": True, "result": {
        "count": len(_now),
        "selected": [{"label": _a.get_actor_label(),
                      "class": _a.get_class().get_name()} for _a in _now],
        "note": "已在编辑器里选中这些 Actor，用户现在能直接在视口里看到它们被高亮。",
    }}
"""

# ---- 批量对齐 ----
# labels 空 = 用当前选区；axis = x/y/z；mode 决定对齐基准。
# 一次改多个 Actor，所以整个操作包在一个 undo 事务里，Ctrl+Z 能整体撤回。
TPL_ALIGN_ACTORS = """
import unreal
_labels = $labels
_axis = $axis
_mode = $mode
_subsys = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
# 参数校验放在取目标之前：否则传个错 axis，报出来的却是「只有 0 个 Actor」，
# 调用方会去查场景而不是查自己的参数。
if _axis not in ("x", "y", "z"):
    raise ValueError("axis 只能是 x / y / z，收到 '%s'" % _axis)
if _mode not in ("min", "max", "center", "average"):
    raise ValueError("mode 只能是 min / max / center / average，收到 '%s'" % _mode)
if _labels:
    _by_label = {}
    for _a in _subsys.get_all_level_actors():
        try:
            _by_label.setdefault(_a.get_actor_label(), []).append(_a)
        except Exception:
            continue
    _actors = []
    _missing = []
    for _lb in _labels:
        _hit = _by_label.get(_lb) or []
        if not _hit:
            _missing.append(_lb)
        else:
            _actors.extend(_hit)
    if _missing:
        raise ValueError("以下 Actor 找不到：%s。请先用 list_actors 确认。" % ", ".join(_missing))
else:
    _actors = list(_subsys.get_selected_level_actors())
if len(_actors) < 2:
    raise ValueError(
        "对齐至少要 2 个 Actor，当前只有 %d 个。请在视口里多选几个，或传 labels。"
        % len(_actors))
_ai = {"x": 0, "y": 1, "z": 2}[_axis]
_locs = []
for _a in _actors:
    _p = _a.get_actor_location()
    _locs.append([_p.x, _p.y, _p.z])
_values = [row[_ai] for row in _locs]
if _mode == "min":
    _target = min(_values)
elif _mode == "max":
    _target = max(_values)
elif _mode == "center":
    _target = (min(_values) + max(_values)) / 2.0
else:
    _target = sum(_values) / float(len(_values))
_moved = []
with unreal.ScopedEditorTransaction("UE5 Agent: 对齐 %d 个 Actor" % len(_actors)):
    for _i, _a in enumerate(_actors):
        _new = list(_locs[_i])
        _new[_ai] = _target
        _a.set_actor_location(unreal.Vector(_new[0], _new[1], _new[2]), False, True)
        _moved.append({"label": _a.get_actor_label(),
                       "from": [round(v, 3) for v in _locs[_i]],
                       "to": [round(v, 3) for v in _new]})
_result = {"ok": True, "result": {
    "axis": _axis, "mode": _mode,
    # 保留 6 位：average 模式下 3 位会把 63.3333… 截成 63.333，
    # 调用方拿这个回写时会和实际写入值差一点，看起来像"对齐没对齐干净"。
    "target": round(_target, 6),
    "count": len(_moved),
    "moved": _moved,
    "note": "整批在一个 undo 事务里，编辑器里 Ctrl+Z 可以整体撤回。",
}}
"""

# ---- 批量变换 ----
# 与单目标 set_actor_transform 的区别：这里有 dry_run、有事务、可以相对移动。
TPL_TRANSFORM_ACTORS = """
import unreal
_labels = $labels
_dloc = $location
_drot = $rotation
_dscl = $scale
_relative = $relative
_dry = $dry_run
_subsys = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
if _labels:
    _by_label = {}
    for _a in _subsys.get_all_level_actors():
        try:
            _by_label.setdefault(_a.get_actor_label(), []).append(_a)
        except Exception:
            continue
    _actors = []
    _missing = []
    for _lb in _labels:
        _hit = _by_label.get(_lb) or []
        if not _hit:
            _missing.append(_lb)
        else:
            _actors.extend(_hit)
    if _missing:
        raise ValueError("以下 Actor 找不到：%s。请先用 list_actors 确认。" % ", ".join(_missing))
else:
    _actors = list(_subsys.get_selected_level_actors())
if not _actors:
    raise ValueError("没有任何目标：既没传 labels，编辑器里也没有选中 Actor。")
if _dloc is None and _drot is None and _dscl is None:
    raise ValueError("location / rotation / scale 至少要给一个，否则这个调用什么都不会发生。")
_plan = []
for _a in _actors:
    _p = _a.get_actor_location()
    _r = _a.get_actor_rotation()
    _s = _a.get_actor_scale3d()
    _entry = {
        "label": _a.get_actor_label(),
        "location": [round(_p.x, 3), round(_p.y, 3), round(_p.z, 3)],
        "rotation": [round(_r.roll, 3), round(_r.pitch, 3), round(_r.yaw, 3)],
        "scale": [round(_s.x, 3), round(_s.y, 3), round(_s.z, 3)],
    }
    if _dloc is not None:
        _entry["location_after"] = ([round(_entry["location"][_i] + _dloc[_i], 3) for _i in range(3)]
                                    if _relative
                                    else [round(float(v), 3) for v in _dloc])
    if _drot is not None:
        _entry["rotation_after"] = ([round(_entry["rotation"][_i] + _drot[_i], 3) for _i in range(3)]
                                    if _relative
                                    else [round(float(v), 3) for v in _drot])
    if _dscl is not None:
        _entry["scale_after"] = ([round(_entry["scale"][_i] * _dscl[_i], 3) for _i in range(3)]
                                 if _relative
                                 else [round(float(v), 3) for v in _dscl])
    _plan.append(_entry)
if _dry:
    _result = {"ok": True, "result": {
        "dry_run": True, "relative": _relative,
        "count": len(_plan), "would_change": _plan,
        "note": "这是预演，什么都没改。确认后传 dry_run=False 才真正执行。",
    }}
else:
    with unreal.ScopedEditorTransaction("UE5 Agent: 变换 %d 个 Actor" % len(_actors)):
        for _i, _a in enumerate(_actors):
            _e = _plan[_i]
            if "location_after" in _e:
                _a.set_actor_location(unreal.Vector(*_e["location_after"]), False, True)
            if "rotation_after" in _e:
                _a.set_actor_rotation(unreal.Rotator(*_e["rotation_after"]), False)
            if "scale_after" in _e:
                _a.set_actor_scale3d(unreal.Vector(*_e["scale_after"]))
    _applied = []
    for _a in _actors:
        _p = _a.get_actor_location()
        _applied.append({"label": _a.get_actor_label(),
                         "location": [round(_p.x, 3), round(_p.y, 3), round(_p.z, 3)]})
    _result = {"ok": True, "result": {
        "dry_run": False, "relative": _relative,
        "count": len(_applied), "applied": _applied,
        "note": "整批在一个 undo 事务里，编辑器里 Ctrl+Z 可以整体撤回。",
    }}
"""

# 下面这几个模板共用同一种开头：按 label 找唯一 Actor，判重后拒绝。
# 重复 label 在 UE 里是合法的（set_actor_label 不会去重），每个模板都必须自己判重，
# 否则就会静默改到第一个匹配上——最难查的那类 bug。所以这里刻意重复而不是抽公共函数：
# 模板是发给编辑器执行的独立源码，抽出去反而要靠 render 二次拼装，更容易出错。

# ---- 删除 ----
# 默认 dry_run，只报告"会删掉什么"；真正执行要显式传 dry_run=False。
# 删 Actor 是不可撤销的（UE 的 undo 栈在 Remote Execution 里不保证生效），
# 所以这一步刻意多一道门槛。
TPL_DELETE_ACTORS = """
import unreal
_labels = $labels
_dry = $dry_run
_subsys = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_by_label = {}
for _a in _subsys.get_all_level_actors():
    try:
        _by_label.setdefault(_a.get_actor_label(), []).append(_a)
    except Exception:
        continue
_targets = []
_missing = []
for _lb in _labels:
    _hit = _by_label.get(_lb) or []
    if not _hit:
        _missing.append(_lb)
        continue
    _targets.extend(_hit)
if _missing:
    raise ValueError(
        "以下 Actor 在当前关卡里找不到：%s。请先用 list_actors 确认准确名称（大小写敏感）。"
        % ", ".join(_missing))
_plan = []
for _a in _targets:
    _p = _a.get_actor_location()
    _plan.append({
        "label": _a.get_actor_label(),
        "class": _a.get_class().get_name(),
        "location": [round(_p.x, 3), round(_p.y, 3), round(_p.z, 3)],
    })
_before = len(_subsys.get_all_level_actors())
if _dry:
    _result = {"ok": True, "result": {
        "dry_run": True,
        "would_delete": _plan,
        "count": len(_plan),
        "actor_count_before": _before,
        "actor_count_after": _before,
        "note": "这是预演，什么都没删。确认无误后传 dry_run=False 再调一次才真正执行。",
    }}
else:
    with unreal.ScopedEditorTransaction("UE5 Agent: 删除 %d 个 Actor" % len(_plan)):
        for _a in _targets:
            _subsys.destroy_actor(_a)
    _after = len(_subsys.get_all_level_actors())
    _result = {"ok": True, "result": {
        "dry_run": False,
        "deleted": _plan,
        "count": len(_plan),
        "actor_count_before": _before,
        "actor_count_after": _after,
        "note": "已删除。这个操作不进 undo 栈，删了就回不来了。",
    }}
"""

# ---- 复制 ----
TPL_DUPLICATE_ACTOR = """
import unreal
_label = $actor_label
_new_label = $new_label
_offset = $offset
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
if len(_matches) > 1:
    raise ValueError(
        "关卡里有 %d 个 Actor 都叫 '%s'，无法确定复制哪一个。请先删掉重复的。"
        % (len(_matches), _label))
_src = _matches[0]
with unreal.ScopedEditorTransaction("UE5 Agent: 复制 " + _label):
    _dup = _subsys.duplicate_actor(
        _src, None, unreal.Vector(_offset[0], _offset[1], _offset[2]))
    if _dup is None:
        raise RuntimeError("duplicate_actor 返回 None，复制失败")
    if _new_label:
        _dup.set_actor_label(_new_label)
_p = _dup.get_actor_location()
_result = {"ok": True, "result": {
    "source": _label,
    "duplicated": {
        "label": _dup.get_actor_label(),
        "class": _dup.get_class().get_name(),
        "location": [round(_p.x, 3), round(_p.y, 3), round(_p.z, 3)],
    },
    "actor_count": len(_subsys.get_all_level_actors()),
}}
"""

# ---- 改名 ----
TPL_RENAME_ACTOR = """
import unreal
_label = $actor_label
_new_label = $new_label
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
if len(_matches) > 1:
    raise ValueError(
        "关卡里有 %d 个 Actor 都叫 '%s'，无法确定改哪一个。请先删掉重复的。"
        % (len(_matches), _label))
_actor = _matches[0]
_old = _actor.get_actor_label()
with unreal.ScopedEditorTransaction("UE5 Agent: 改名 " + _old):
    _actor.set_actor_label(_new_label)
_now = _actor.get_actor_label()
if _now != _new_label:
    raise RuntimeError("改名没生效：期望 '%s'，实际 '%s'" % (_new_label, _now))
_result = {"ok": True, "result": {
    "old_label": _old, "new_label": _now,
    "class": _actor.get_class().get_name(),
}}
"""

# ---- 读属性 ----
# 支持点路径逐层下钻，例如 "light_component.intensity"。
# 这条是照着 LightComponent 那条链实测出来的：Actor 本身没有 intensity，
# 强度在它的 light_component 上，而 Remote Execution 拿不到编辑器 UI 里的属性面板。
TPL_GET_ACTOR_PROPS = """
import unreal
_label = $actor_label
_paths = $paths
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
if len(_matches) > 1:
    raise ValueError("关卡里有 %d 个 Actor 都叫 '%s'，无法确定读哪一个。" % (len(_matches), _label))
_actor = _matches[0]


def _walk(_obj, _path):
    _cur = _obj
    for _seg in _path.split("."):
        if _cur is None:
            raise ValueError("属性路径 '%s' 中途取到 None" % _path)
        _cur = _cur.get_editor_property(_seg)
    return _cur


def _plain(_v):
    if _v is None or isinstance(_v, (bool, int, float, str)):
        return _v
    for _attr in ("x", "y", "z"):
        if hasattr(_v, _attr):
            try:
                return [_plain(getattr(_v, _attr)) for _attr in ("x", "y", "z")]
            except Exception:
                break
    for _attr in ("roll", "pitch", "yaw"):
        if hasattr(_v, _attr):
            try:
                return {_attr: _plain(getattr(_v, _attr)) for _attr in ("roll", "pitch", "yaw")}
            except Exception:
                break
    try:
        return [_plain(x) for x in _v]
    except Exception:
        pass
    return repr(_v)


_got = {}
_errors = {}
for _pth in _paths:
    try:
        _got[_pth] = _plain(_walk(_actor, _pth))
    except Exception as _ex:
        _errors[_pth] = "%s: %s" % (type(_ex).__name__, _ex)
_result = {"ok": True, "result": {
    "label": _actor.get_actor_label(),
    "class": _actor.get_class().get_name(),
    "properties": _got,
    "errors": _errors,
}}
"""

# ---- 写属性 ----
# 值支持 bool / int / float / str / 3 或 4 元素数组。
# 写完一定回读一次再报成功，因为 UE 的属性 setter 里有一堆会静默忽略非法值的实现。
TPL_SET_ACTOR_PROPS = """
import unreal
_label = $actor_label
_props = $properties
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
if len(_matches) > 1:
    raise ValueError("关卡里有 %d 个 Actor 都叫 '%s'，无法确定改哪一个。" % (len(_matches), _label))
_actor = _matches[0]


def _owner_and_name(_root, _path):
    _segs = _path.split(".")
    _cur = _root
    for _seg in _segs[:-1]:
        _cur = _cur.get_editor_property(_seg)
    return _cur, _segs[-1]


def _coerce(_v):
    if isinstance(_v, list):
        if len(_v) == 3:
            return unreal.Vector(float(_v[0]), float(_v[1]), float(_v[2]))
        if len(_v) == 4:
            return unreal.LinearColor(float(_v[0]), float(_v[1]), float(_v[2]), float(_v[3]))
        raise ValueError("数组属性只支持 3 元素（Vector）或 4 元素（LinearColor），收到 %d 个" % len(_v))
    return _v


_applied = {}
_failed = {}
with unreal.ScopedEditorTransaction("UE5 Agent: 设置属性 " + _label):
    for _pth in sorted(_props.keys()):
        try:
            _owner, _name = _owner_and_name(_actor, _pth)
            _owner.set_editor_property(_name, _coerce(_props[_pth]))
            _readback = _owner.get_editor_property(_name)
            if _readback is None or isinstance(_readback, (bool, int, float, str)):
                _applied[_pth] = _readback
            else:
                _applied[_pth] = repr(_readback)[:120]
        except Exception as _ex:
            _failed[_pth] = "%s: %s" % (type(_ex).__name__, _ex)
if _failed and not _applied:
    raise ValueError("所有属性都没写成功：%s" % _failed)
_result = {"ok": True, "result": {
    "label": _actor.get_actor_label(),
    "applied": _applied,
    "failed": _failed,
    "note": "applied 里的值是写完回读到的实际值，不是你以为写进去的值。",
}}
"""

# ---- 保存关卡 ----
# 不自动保存是刻意的：agent 每改一步就存盘，一旦改错就没有回退余地。
# 所以保存是一个显式动作，由模型（或人）决定什么时候落盘。
TPL_SAVE_LEVEL = """
import unreal
_subsys = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
_single = False
_try_one = None
try:
    _single = bool(_subsys.save_current_level())
except Exception as _ex:
    _try_one = "%s: %s" % (type(_ex).__name__, _ex)
_all = None
_try_all = None
if not _single:
    try:
        _all = bool(_subsys.save_all_dirty_levels())
    except Exception as _ex:
        _try_all = "%s: %s" % (type(_ex).__name__, _ex)
if not _single and not _all:
    raise RuntimeError(
        "保存失败。save_current_level -> %s；save_all_dirty_levels -> %s。"
        "常见原因：这个关卡从来没保存过（没有磁盘路径），需要先手动「另存为」一次。"
        % (_try_one or _single, _try_all or _all))
_result = {"ok": True, "result": {
    "saved_current": _single,
    "saved_all_dirty": _all,
    "note": "已落盘。保存之后关卡修改就不可用 Ctrl+Z 撤销了，这一条由调用方自己负责。",
}}
"""

# ---- 对准视口 ----
# 截图只截"当前视口看到的东西"，所以 agent 想看某个 Actor 就得先把视口挪过去。
# 单独做成工具而不是塞进 screenshot：挪视口会改变人正在看的画面，是副作用，
# 不该在"我只是想截个图"的时候偷偷发生。
TPL_FOCUS_VIEWPORT = """
import unreal
import math as _math
_label = $actor_label
_lvl = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
_subsys = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_matches = []
if _label:
    for _a in _subsys.get_all_level_actors():
        try:
            if _a.get_actor_label() == _label:
                _matches.append(_a)
        except Exception:
            continue
    if not _matches:
        raise ValueError("当前关卡找不到名为 '%s' 的 Actor，请先用 list_actors 确认名称" % _label)
    if len(_matches) > 1:
        raise ValueError("关卡里有 %d 个 Actor 都叫 '%s'，无法确定对准哪一个。" % (len(_matches), _label))
    _target = _matches[0]
    _c = _target.get_actor_location()
    _center = unreal.Vector(_c.x, _c.y, _c.z)
else:
    _target = None
    # 算包围盒时必须剔掉「背景类」Actor。世界分区关卡里 Landscape 会到
    # -100800~75600，把这些算进去得到的中心点是 12 万单位外的荒野，
    # 视口一挪过去就再也看不见自己做的东西了（实机验证踩过）。
    _bg = ("landscape", "skyatmosphere", "exponentialheightfog",
           "worldpartitionminimap", "skylight")
    _xs, _ys, _zs = [], [], []
    _fallback_xs, _fallback_ys, _fallback_zs = [], [], []
    for _a in _subsys.get_all_level_actors():
        try:
            _p = _a.get_actor_location()
        except Exception:
            continue
        _cn = ""
        try:
            _cn = _a.get_class().get_name().lower()
        except Exception:
            pass
        _fallback_xs.append(_p.x)
        _fallback_ys.append(_p.y)
        _fallback_zs.append(_p.z)
        if any(_b in _cn for _b in _bg):
            continue
        _xs.append(_p.x)
        _ys.append(_p.y)
        _zs.append(_p.z)
    if not _xs:
        _xs, _ys, _zs = _fallback_xs, _fallback_ys, _fallback_zs
    if not _xs:
        raise ValueError("关卡里没有任何带位置的 Actor，无法确定对准哪里")
    _center = unreal.Vector((min(_xs) + max(_xs)) / 2.0,
                            (min(_ys) + max(_ys)) / 2.0,
                            (min(_zs) + max(_zs)) / 2.0)

_dist = $distance
_key = _lvl.get_active_viewport_config_key()
_prev_loc, _prev_rot = _lvl.get_level_viewport_camera_info(_key)
_prev_fov = _lvl.get_level_viewport_fov(_key)
# 固定用一个略高的斜俯视角：既能看清物体轮廓，又不会正对着某个面拍成一片死黑。
_yaw = 180.0
_pitch = -25.0
_dx = _math.cos(_math.radians(_yaw)) * _math.cos(_math.radians(_pitch)) * _dist
_dy = _math.sin(_math.radians(_yaw)) * _math.cos(_math.radians(_pitch)) * _dist
_dz = _math.sin(_math.radians(-_pitch)) * _dist
_loc = unreal.Vector(_center.x + _dx, _center.y + _dy, _center.z + _dz)
_rot = unreal.MathHelper.find_look_at_rotation(_loc, _center) if hasattr(unreal, "MathHelper") else None
if _rot is None:
    _rot = unreal.MathLibrary.find_look_at_rotation(_loc, _center)
_lvl.set_level_viewport_camera_info(_loc, _rot, _key)
_lvl.editor_invalidate_viewports()
_new_loc, _new_rot = _lvl.get_level_viewport_camera_info(_key)
_result = {"ok": True, "result": {
    "target": _target.get_actor_label() if _target is not None else "(整个关卡)",
    "camera_location": [round(_new_loc.x, 2), round(_new_loc.y, 2), round(_new_loc.z, 2)],
    "camera_rotation": [round(_new_rot.roll, 2), round(_new_rot.pitch, 2), round(_new_rot.yaw, 2)],
    "previous_location": [round(_prev_loc.x, 2), round(_prev_loc.y, 2), round(_prev_loc.z, 2)],
    "previous_rotation": [round(_prev_rot.roll, 2), round(_prev_rot.pitch, 2), round(_prev_rot.yaw, 2)],
    "note": "视口已经挪走了。要把相机原样放回去，把这里的 previous_location / "
            "previous_rotation 原封不动传回本工具即可（不要用不带 label 的调用去「还原」，"
            "那会重新框一遍整个场景，落在哪算哪）。",
}}
"""

TPL_RESTORE_VIEWPORT = """
import unreal
_loc_raw = $location
_rot_raw = $rotation
_lvl = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
_key = _lvl.get_active_viewport_config_key()
_prev_loc, _prev_rot = _lvl.get_level_viewport_camera_info(_key)
_loc = unreal.Vector(float(_loc_raw[0]), float(_loc_raw[1]), float(_loc_raw[2]))
_rot = unreal.Rotator(float(_rot_raw[0]), float(_rot_raw[1]), float(_rot_raw[2]))
_lvl.set_level_viewport_camera_info(_loc, _rot, _key)
_lvl.editor_invalidate_viewports()
_new_loc, _new_rot = _lvl.get_level_viewport_camera_info(_key)
_result = {"ok": True, "result": {
    "camera_location": [round(_new_loc.x, 2), round(_new_loc.y, 2), round(_new_loc.z, 2)],
    "camera_rotation": [round(_new_rot.roll, 2), round(_new_rot.pitch, 2), round(_new_rot.yaw, 2)],
    "previous_location": [round(_prev_loc.x, 2), round(_prev_loc.y, 2), round(_prev_loc.z, 2)],
    "previous_rotation": [round(_prev_rot.roll, 2), round(_prev_rot.pitch, 2), round(_prev_rot.yaw, 2)],
    "note": "相机已按给定坐标还原。",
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
    # 同样的坑：把 Landscape / 天空盒算进包围盒，中心点会落在十几万单位外的荒野。
    _bg = ("landscape", "skyatmosphere", "exponentialheightfog",
           "worldpartitionminimap", "skylight")
    _xs, _ys, _zs = [], [], []
    _fb_x, _fb_y, _fb_z = [], [], []
    for _a in _actors.get_all_level_actors():
        try:
            _p = _a.get_actor_location()
        except Exception:
            continue
        _fb_x.append(_p.x)
        _fb_y.append(_p.y)
        _fb_z.append(_p.z)
        _cn = ""
        try:
            _cn = _a.get_class().get_name().lower()
        except Exception:
            pass
        if any(_b in _cn for _b in _bg):
            continue
        _xs.append(_p.x)
        _ys.append(_p.y)
        _zs.append(_p.z)
    if not _xs:
        _xs, _ys, _zs = _fb_x, _fb_y, _fb_z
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
_cls = $class_name
_limit = $limit
_key = _key.lower()
_cls = _cls.lower()

# 走 AssetRegistry 而不是 EditorAssetLibrary.list_assets：
# list_assets 只给路径，看不出类型，模型拿到一堆 /Game/xxx 没法判断哪个是材质、
# 哪个是贴图。AssetRegistry 能同时给 class 和 path，且支持按类过滤。
_reg = unreal.AssetRegistryHelpers.get_asset_registry()
_found = _reg.get_assets_by_path(_path, True)
_hits = []
_class_names = {}
_matched = 0
for _ad in _found:
    try:
        _pkg = str(_ad.package_name)
        _cls_name = str(_ad.asset_class_path.asset_name) if hasattr(_ad, "asset_class_path") else str(_ad.asset_class)
    except Exception:
        continue
    if _cls and _cls not in _cls_name.lower():
        continue
    if _key and _key not in _pkg.lower():
        continue
    # 统计要在截断之前做：只看前 limit 条会让人以为整个目录就这么多资产，
    # 而 class_summary 也会偏成「前 N 条的类型分布」，那是误导。
    _matched += 1
    _class_names[_cls_name] = _class_names.get(_cls_name, 0) + 1
    if len(_hits) < _limit:
        _hits.append({"path": _pkg, "class": _cls_name})
_result = {"ok": True, "result": {
    "total_matched": _matched,
    "returned": len(_hits),
    "truncated": _matched > len(_hits),
    "assets": _hits,
    "class_summary": dict(sorted(_class_names.items(), key=lambda kv: -kv[1])),
    "note": "path 是资产路径（不带 .AssetName 后缀），配合 class 字段一起看。" +
            ("结果被 limit 截断，total_matched 才是真实匹配数。" if _matched > len(_hits) else ""),
}}
"""

TPL_RENAME_ASSET = """
import unreal
_src = $source
_dst = $destination
_eas = unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)

if not _eas.does_asset_exist(_src):
    raise ValueError("资产不存在：%s。请先用 find_assets 确认真实路径（不带 .AssetName 后缀）。" % _src)
if _eas.does_asset_exist(_dst):
    # 覆盖已有资产会造成静默丢数据，这里直接拒绝。
    raise ValueError("目标已存在：%s。换个名字，或先用 delete_asset 清掉。" % _dst)

_ok = _eas.rename_asset(_src, _dst)
if not _ok:
    raise RuntimeError("重命名返回 False：%s -> %s。常见原因是磁盘只读或文件被其它程序占用。" % (_src, _dst))
# 回读确认，不只信返回值 —— 实测过 delete_asset 返回 False 但其实删掉了的情况。
_existed_now = _eas.does_asset_exist(_dst)
_still_old = _eas.does_asset_exist(_src)
if not _existed_now or _still_old:
    raise RuntimeError("重命名报告的返回值与磁盘状态不一致：目标存在=%s，源仍存在=%s。"
                       % (_existed_now, _still_old))
_result = {"ok": True, "result": {
    "source": _src, "destination": _dst, "renamed": True,
    "note": "移动会让引用它的关卡/蓝图指向新路径，但只对已被加载的资产自动生效；"
            "用 find_asset_referencers 确认有没有别处还在用旧路径。",
}}
"""

TPL_DUPLICATE_ASSET = """
import unreal
_src = $source
_dst = $destination
_eas = unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)

if not _eas.does_asset_exist(_src):
    raise ValueError("资产不存在：%s。请先用 find_assets 确认真实路径。" % _src)
if _eas.does_asset_exist(_dst):
    raise ValueError("目标已存在：%s。duplicate 不会覆盖，请换个名字。" % _dst)

_obj = _eas.duplicate_asset(_src, _dst)
if _obj is None:
    raise RuntimeError("复制返回 None：%s -> %s。目录不存在或磁盘只读。" % (_src, _dst))
_ok = _eas.does_asset_exist(_dst)
if not _ok:
    raise RuntimeError("复制调用没报错，但目标资产不存在：%s" % _dst)
_result = {"ok": True, "result": {
    "source": _src, "destination": _dst, "duplicated": True,
    "note": "副本是独立资产，改它不影响原件。",
}}
"""

TPL_RENAME_ASSETS = """
import unreal
import re as _re
_paths = $assets
_pattern = $pattern
_replacement = $replacement
_dry = $dry_run
_eas = unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)

if not _paths:
    raise ValueError("assets 不能为空，请给出要改名的资产路径列表。")
if not _pattern:
    raise ValueError("pattern 不能为空，请给出要匹配的正则（只作用于资产名，不含目录）。")

try:
    _rx = _re.compile(_pattern)
except Exception as _e:
    raise ValueError("pattern 不是合法正则：%s" % _e)

_plan = []
_missing = []
_conflicts = []
_seen_targets = {}
for _p in _paths:
    _p = str(_p).split(".")[0]
    if not _eas.does_asset_exist(_p):
        _missing.append(_p)
        continue
    _dir, _sep, _name = _p.rpartition("/")
    _new_name = _rx.sub(_replacement, _name)
    if _new_name == _name:
        continue  # 没匹配上，不动它，也不算失败
    _dst = _dir + "/" + _new_name
    if _eas.does_asset_exist(_dst) or _eas.does_directory_exist(_dst):
        _conflicts.append({"source": _p, "destination": _dst, "reason": "磁盘上已存在"})
        continue
    # 批次内部也要查重：pattern 写宽了会让多个资产收敛到同一个名字。
    # 这种情况必须整批拒绝，否则真跑时只有第一个成功、其余全部失败。
    if _dst in _seen_targets:
        _conflicts.append({"source": _p, "destination": _dst,
                           "reason": "与本批次 %s 撞同一个目标名" % _seen_targets[_dst]})
        continue
    _seen_targets[_dst] = _p
    _plan.append({"source": _p, "destination": _dst,
                  "old_name": _name, "new_name": _new_name})

if _missing:
    raise ValueError("这些资产不存在，整批不动：%s。请先用 find_assets 确认真实路径。" % _missing)
if _conflicts:
    raise ValueError("这些目标会被撞掉，整批不动（覆盖会静默丢数据）：%s。"
                     "把 pattern 收窄一点，让每个资产改出来的名字互不相同。" % _conflicts)

if _dry:
    _result = {"ok": True, "result": {
        "dry_run": True, "count": len(_plan),
        "plan": _plan[:100],
        "skipped": len(_paths) - len(_plan) - len(_missing),
        "note": "预演。要真的改名，把 dry_run 设成 false。改名后引用只对已加载资产自动更新，"
                "先对每个目标跑 find_asset_referencers。",
    }}
else:
    _renamed = []
    _failed = []
    for _item in _plan:
        try:
            _ok = _eas.rename_asset(_item["source"], _item["destination"])
            # 回读确认：实测过返回值与磁盘状态不一致的情况。
            _exists_now = _eas.does_asset_exist(_item["destination"])
            _still_old = _eas.does_asset_exist(_item["source"])
            if _ok and _exists_now and not _still_old:
                _renamed.append(_item)
            else:
                _failed.append({"source": _item["source"],
                                "destination": _item["destination"],
                                "returned": bool(_ok),
                                "target_exists": bool(_exists_now),
                                "source_still_exists": bool(_still_old)})
        except Exception as _e:
            _failed.append({"source": _item["source"],
                            "destination": _item["destination"],
                            "error": str(_e).split("\\n")[0][:200]})
    if not _renamed:
        raise RuntimeError("一个都没改成。失败详情：%s" % _failed[:5])
    _result = {"ok": True, "result": {
        "dry_run": False, "renamed_count": len(_renamed), "failed_count": len(_failed),
        "renamed": _renamed[:100], "failed": _failed[:20],
        "note": "改名已落盘。被其它资产引用的旧路径不会自动更新到未加载的资产里。",
    }}
"""

TPL_DELETE_ASSET = """
import unreal
_paths = $assets
_dry = $dry_run
_recursive = $recursive
_eas = unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)

if not _paths:
    raise ValueError("assets 不能为空，请给出要删的资产路径列表。")

# 目录删除走另一条路：delete_directory 是递归的，而 delete_asset 只删单个包。
_plan = []
_missing = []
for _p in _paths:
    _p = str(_p)
    if _eas.does_asset_exist(_p):
        _plan.append({"path": _p, "kind": "asset"})
    elif _eas.does_directory_exist(_p):
        _contents = list(_eas.list_assets(_p, _recursive, False))
        _plan.append({"path": _p, "kind": "directory",
                      "asset_count": len(_contents),
                      "sample": _contents[:5]})
    else:
        _missing.append(_p)

if _missing:
    # 整批拒绝，不删一半 —— 调用方没法判断当前处于什么状态。
    raise ValueError("以下路径既不是资产也不是目录，整批操作已取消：%s" % "、".join(_missing))

if _dry:
    _result = {"ok": True, "result": {
        "dry_run": True, "count": len(_plan), "would_delete": _plan,
        "note": "预演。要真的删，把 dry_run 设成 false。注意这一步不进撤销栈。",
    }}
else:
    _done, _failed = [], []
    for _item in _plan:
        try:
            if _item["kind"] == "asset":
                _ok = _eas.delete_asset(_item["path"])
            else:
                _ok = _eas.delete_directory(_item["path"])
            if not _ok:
                _failed.append({"path": _item["path"], "error": "接口返回 False"})
            else:
                _done.append(_item["path"])
        except Exception as _e:
            _failed.append({"path": _item["path"], "error": str(_e)})
    if not _done:
        raise RuntimeError("一条都没删成：%s" % _failed)
    _result = {"ok": True, "result": {
        "dry_run": False, "deleted": _done, "failed": _failed,
        "note": "已删除，不可撤销。有 failed 的话逐条看 error。",
    }}
"""

TPL_LIST_ASSET_REFERENCERS = """
import unreal
_path = $asset
_load = $load_assets
_eas = unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)
if not _eas.does_asset_exist(_path):
    raise ValueError("资产不存在：%s" % _path)
_refs = _eas.find_package_referencers_for_asset(_path, _load)
_refs = [str(_r) for _r in _refs]
_result = {"ok": True, "result": {
    "asset": _path,
    "referencer_count": len(_refs),
    "referencers": _refs[:50],
    "truncated": len(_refs) > 50,
    "note": ("没有其它资产引用它，改名或删除是安全的。"
             if not _refs else
             "这些资产引用了它。改名会自动更新引用（仅限已加载的），"
             "但删除会让它们变成空引用。"),
}}
"""

TPL_GET_ASSET_PROPS = """
import unreal
_path = $asset
_eas = unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)
if not _eas.does_asset_exist(_path):
    raise ValueError("资产不存在：%s。请先用 find_assets 确认真实路径。" % _path)
_obj = _eas.load_asset(_path)
if _obj is None:
    raise RuntimeError("加载失败：%s" % _path)

def _plain(_v):
    try:
        if _v is None or isinstance(_v, (str, int, float, bool)):
            return _v
        if hasattr(_v, "x") and hasattr(_v, "y") and hasattr(_v, "z"):
            return [round(float(_v.x), 4), round(float(_v.y), 4), round(float(_v.z), 4)]
        if hasattr(_v, "r") and hasattr(_v, "g") and hasattr(_v, "b"):
            return [round(float(_v.r), 4), round(float(_v.g), 4), round(float(_v.b), 4)]
        # 枚举（如 TextureCompressionSettings）取名字比取数字有用
        if hasattr(_v, "name") and type(_v).__name__.startswith(("Texture", "Enum")):
            return str(_v.name)
        if hasattr(_v, "__iter__") and not hasattr(_v, "get_path_name"):
            return [_plain(_i) for _i in list(_v)[:32]]
        if hasattr(_v, "get_path_name"):
            return str(_v.get_path_name())
        return repr(_v)
    except Exception:
        return repr(_v)

_props = {}
_errors = {}

def _take(_attr, _label=None):
    try:
        _props[_label or _attr] = _plain(_obj.get_editor_property(_attr))
    except Exception as _e:
        _errors[_label or _attr] = str(_e).split("\\n")[0][:160]

_cls_name = ""
try:
    _cls_name = _obj.get_class().get_name()
except Exception:
    pass
_props["class"] = _cls_name
_props["path"] = str(_obj.get_path_name())

# 按类分派：不同资产类根本没有共同字段，硬取一堆会得到一片 MISSING。
if _cls_name in ("Texture2D", "TextureCube", "TextureRenderTarget2D"):
    # 尺寸必须走 blueprint_get_size_*，直接 get_editor_property("dimensions") 在 5.8 上不存在。
    try:
        _props["size"] = [int(_obj.blueprint_get_size_x()), int(_obj.blueprint_get_size_y())]
    except Exception as _e:
        _errors["size"] = str(_e).split("\\n")[0][:160]
    for _a in ("srgb", "compression_settings", "lod_group", "never_stream",
               "num_cinematic_mip_levels", "address_x", "address_y", "filter"):
        _take(_a)
elif _cls_name in ("Material", "MaterialInstanceConstant", "MaterialInstance"):
    for _a in ("base_material", "parent", "two_sided", "opacity_mask_clip_value",
               "blend_mode", "shading_model"):
        _take(_a)
    # 参数值没有公开的枚举接口（MaterialLibrary.get_*_parameter_names 在 5.8 不存在），
    # 只能把整个数组读出来——有就是有，没有就空。
    for _a in ("scalar_parameter_values", "vector_parameter_values",
               "texture_parameter_values", "static_switch_parameter_values"):
        _take(_a)
elif _cls_name in ("StaticMesh", "SkeletalMesh"):
    for _a in ("lod_group", "num_lods", "nanite_settings", "static_materials",
               "skeletal_materials"):
        _take(_a)
    try:
        _props["triangle_count"] = int(_obj.get_num_triangles(0))
    except Exception:
        pass
    try:
        _props["lod_count"] = int(_obj.get_num_lods())
    except Exception:
        pass
elif _cls_name == "Blueprint":
    for _a in ("blueprint_type", "generated_class", "parent_class"):
        _take(_a)
else:
    # 未知类：给几个所有资产都有的字段，再列出它自己声明的可见属性名。
    for _a in ("asset_import_data",):
        _take(_a)
    try:
        _names = [n for n in dir(_obj) if not n.startswith("_")]
        _props["available_methods"] = _names[:60]
    except Exception:
        pass

_result = {"ok": True, "result": {
    "asset": _path,
    "class": _cls_name,
    "properties": _props,
    "errors": _errors,
    "note": ("取不到的字段放进 errors 不算失败——资产类之间字段差异很大，"
             "工具会按类只取有意义的那些。要读任意属性请用 run_python。"),
}}
"""

TPL_GET_MATERIAL_PARAMS = """
import unreal
_asset = $asset
_eas = unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)
_mel = unreal.MaterialEditingLibrary

_asset = str(_asset).split(".")[0]
if not _eas.does_asset_exist(_asset):
    raise ValueError("资产不存在：%s。请先用 find_assets 确认真实路径。" % _asset)
_obj = _eas.load_asset(_asset)
_cls = _obj.get_class().get_name()

# 父材质（Material）与材质实例（MaterialInstanceConstant）都能查，接口是同一套。
_out = {"asset": _asset, "class": _cls, "scalar": {}, "vector": {}, "texture": {},
        "static_switch": {}}
_errors = {}

def _plain(_v):
    if _v is None or isinstance(_v, (str, int, float, bool)):
        return _v
    if hasattr(_v, "r") and hasattr(_v, "g") and hasattr(_v, "b"):
        return [round(float(_v.r), 4), round(float(_v.g), 4), round(float(_v.b), 4),
                round(float(getattr(_v, "a", 1.0)), 4)]
    if hasattr(_v, "get_path_name"):
        return str(_v.get_path_name())
    if isinstance(_v, (list, tuple)):
        return [_plain(_x) for _x in _v]
    return repr(_v)

for _kind, _namer, _getter in (
    ("scalar", _mel.get_scalar_parameter_names, _mel.get_material_instance_scalar_parameter_value),
    ("vector", _mel.get_vector_parameter_names, _mel.get_material_instance_vector_parameter_value),
    ("texture", _mel.get_texture_parameter_names, _mel.get_material_instance_texture_parameter_value),
    ("static_switch", _mel.get_static_switch_parameter_names,
     _mel.get_material_instance_static_switch_parameter_value),
):
    try:
        _names = [str(_n) for _n in _namer(_obj)]
    except Exception as _e:
        _errors[_kind] = str(_e).split("\\n")[0][:160]
        continue
    for _n in _names:
        try:
            _out[_kind][_n] = _plain(_getter(_obj, _n))
        except Exception as _e:
            _errors["%s.%s" % (_kind, _n)] = str(_e).split("\\n")[0][:160]

_out["total"] = sum(len(_out[_k]) for _k in ("scalar", "vector", "texture", "static_switch"))
_out["errors"] = _errors
_out["note"] = ("这是当前生效的值（材质实例已覆盖的取覆盖值，没覆盖的取父材质默认值）。"
                "要改请用 set_material_params。")

_result = {"ok": True, "result": _out}
"""

TPL_SET_MATERIAL_PARAMS = """
import unreal
_asset = $asset
_scalars = $scalars
_vectors = $vectors
_textures = $textures
_switches = $switches
_dry = $dry_run
_eas = unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)
_mel = unreal.MaterialEditingLibrary

_asset = str(_asset).split(".")[0]
if not _eas.does_asset_exist(_asset):
    raise ValueError("资产不存在：%s。请先用 find_assets 确认真实路径。" % _asset)
_obj = _eas.load_asset(_asset)
_cls = _obj.get_class().get_name()
if _cls not in ("MaterialInstanceConstant", "MaterialInstance", "MaterialInstanceDynamic"):
    raise ValueError(
        "只能改材质实例的参数，当前是 %s。要改父材质本身请用 run_python。" % _cls)

# 先枚举当前参数名：查不存在的名字不会报错，只会返回默认值，
# 那种「静默成功」比报错危险得多，所以在动手之前就把名字挡住。
_known = {}
for _kind, _namer in (
    ("scalar", _mel.get_scalar_parameter_names),
    ("vector", _mel.get_vector_parameter_names),
    ("texture", _mel.get_texture_parameter_names),
    ("static_switch", _mel.get_static_switch_parameter_names),
):
    try:
        _known[_kind] = set(str(_n) for _n in _namer(_obj))
    except Exception:
        _known[_kind] = set()

_requests = []
for _n, _v in (_scalars or {}).items():
    _requests.append(("scalar", str(_n), _v))
for _n, _v in (_vectors or {}).items():
    _requests.append(("vector", str(_n), _v))
for _n, _v in (_textures or {}).items():
    _requests.append(("texture", str(_n), str(_v)))
for _n, _v in (_switches or {}).items():
    _requests.append(("static_switch", str(_n), bool(_v)))

if not _requests:
    raise ValueError("没有给出任何要改的参数。用 scalars / vectors / textures / static_switch 之一。")

_unknown = [{"kind": _k, "name": _n} for _k, _n, _v in _requests if _n not in _known[_k]]
if _unknown:
    raise ValueError(
        "这些参数在这个材质实例上不存在，一个都不改：%s。现有参数：%s"
        % (_unknown, {_k: sorted(_v) for _k, _v in _known.items() if _v}))

if _dry:
    _result = {"ok": True, "result": {
        "dry_run": True, "asset": _asset, "class": _cls,
        "would_change": [{"kind": _k, "name": _n, "value": repr(_v)} for _k, _n, _v in _requests],
        "count": len(_requests),
        "note": "预演。要真的改，把 dry_run 设成 false。",
    }}
else:
    def _flat(_v):
        if _v is None or isinstance(_v, (bool, int, float, str)):
            return _v
        if hasattr(_v, "r") and hasattr(_v, "g") and hasattr(_v, "b"):
            return [round(float(_v.r), 4), round(float(_v.g), 4), round(float(_v.b), 4),
                    round(float(getattr(_v, "a", 1.0)), 4)]
        if hasattr(_v, "get_path_name"):
            return str(_v.get_path_name())
        return repr(_v)

    _applied = []
    _failed = []
    _readers = {
        "scalar": _mel.get_material_instance_scalar_parameter_value,
        "vector": _mel.get_material_instance_vector_parameter_value,
        "texture": _mel.get_material_instance_texture_parameter_value,
        "static_switch": _mel.get_material_instance_static_switch_parameter_value,
    }
    _setters = {
        "scalar": _mel.set_material_instance_scalar_parameter_value,
        "vector": _mel.set_material_instance_vector_parameter_value,
        "texture": _mel.set_material_instance_texture_parameter_value,
        "static_switch": _mel.set_material_instance_static_switch_parameter_value,
    }
    for _k, _n, _v in _requests:
        try:
            _arg = _v
            if _k == "vector":
                if isinstance(_v, (list, tuple)):
                    if len(_v) == 3:
                        _arg = unreal.LinearColor(float(_v[0]), float(_v[1]), float(_v[2]), 1.0)
                    elif len(_v) == 4:
                        _arg = unreal.LinearColor(float(_v[0]), float(_v[1]),
                                                 float(_v[2]), float(_v[3]))
                    else:
                        raise ValueError("vector 参数要 3 或 4 个数，收到 %d 个" % len(_v))
            elif _k == "texture":
                _arg = _eas.load_asset(str(_v))
                if _arg is None:
                    raise ValueError("贴图加载失败：%s" % _v)
            # 注意：实测这个 setter 经常返回 False 但其实写成功了，
            # 所以返回值只记录、不据此判定成败——成败一律以回读为准。
            _returned = _setters[_k](_obj, _n, _arg)
            _back = _readers[_k](_obj, _n)
            _applied.append({"kind": _k, "name": _n, "returned": bool(_returned),
                             "readback": _flat(_back)})
        except Exception as _e:
            _failed.append({"kind": _k, "name": _n,
                            "error": str(_e).split("\\n")[0][:200]})
    if not _applied:
        raise RuntimeError("一个参数都没改成功：%s" % _failed[:5])
    try:
        _mel.update_material_instance(_obj)
        _updated = True
    except Exception:
        _updated = False
    _result = {"ok": True, "result": {
        "dry_run": False, "asset": _asset, "class": _cls,
        "applied": _applied, "failed": _failed,
        "updated": _updated,
        "note": ("参数已写进材质实例但**还没存盘**，要落盘请调 save_asset。"
                 "readback 是改完之后重新读回来的值，不是把入参回显。"),
    }}
"""

TPL_SET_MATERIAL_PARAMS_BATCH = """
import unreal
_pairs = $pairs
_scalars = $scalars
_vectors = $vectors
_dry = $dry_run
_eas = unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)
_mel = unreal.MaterialEditingLibrary

if not _pairs:
    raise ValueError("pairs 不能为空，给一组 {asset, params} 对象。")

_plan = []
_missing = []
_not_mi = []
_unknown = []
for _item in _pairs:
    _asset = str(_item.get("asset") or "").split(".")[0]
    if not _asset or not _eas.does_asset_exist(_asset):
        _missing.append(_asset or "(空路径)")
        continue
    _obj = _eas.load_asset(_asset)
    _cls = _obj.get_class().get_name()
    if _cls not in ("MaterialInstanceConstant", "MaterialInstance"):
        _not_mi.append({"asset": _asset, "class": _cls})
        continue
    _known = set()
    for _namer in (_mel.get_scalar_parameter_names, _mel.get_vector_parameter_names):
        try:
            _known |= set(str(_n) for _n in _namer(_obj))
        except Exception:
            pass
    _want = dict(_scalars or {})
    _want.update(_item.get("params") or {})
    _bad = [str(_k) for _k in _want if str(_k) not in _known]
    if _bad:
        _unknown.append({"asset": _asset, "unknown": _bad, "known": sorted(_known)})
        continue
    _plan.append({"asset": _asset, "params": {str(_k): _v for _k, _v in _want.items()}})

if _missing:
    raise ValueError("这些资产不存在，整批不动：%s。请先用 find_assets 确认真实路径。" % _missing)
if _not_mi:
    raise ValueError("这些不是材质实例，整批不动：%s" % _not_mi)
if _unknown:
    raise ValueError("这些参数名不存在，整批不动：%s" % _unknown)
if not _plan:
    raise ValueError("没有任何可改的材质实例。")

if _dry:
    _result = {"ok": True, "result": {
        "dry_run": True, "count": len(_plan),
        "plan": [{"asset": _p["asset"], "params": {k: repr(v) for k, v in _p["params"].items()}}
                 for _p in _plan[:100]],
        "note": "预演。要真的改，把 dry_run 设成 false。",
    }}
else:
    def _flat(_v):
        if _v is None or isinstance(_v, (bool, int, float, str)):
            return _v
        if hasattr(_v, "r") and hasattr(_v, "g") and hasattr(_v, "b"):
            return [round(float(_v.r), 4), round(float(_v.g), 4), round(float(_v.b), 4),
                    round(float(getattr(_v, "a", 1.0)), 4)]
        if hasattr(_v, "get_path_name"):
            return str(_v.get_path_name())
        return repr(_v)

    _applied = []
    _failed = []
    for _p in _plan:
        _obj = _eas.load_asset(_p["asset"])
        _one = {}
        for _n, _v in _p["params"].items():
            try:
                if isinstance(_v, (list, tuple)):
                    if len(_v) not in (3, 4):
                        raise ValueError("vector 参数要 3 或 4 个数")
                    _arg = unreal.LinearColor(*[float(_x) for _x in _v]) if len(_v) == 4 else \
                        unreal.LinearColor(float(_v[0]), float(_v[1]), float(_v[2]), 1.0)
                    _setter = _mel.set_material_instance_vector_parameter_value
                    _reader = _mel.get_material_instance_vector_parameter_value
                else:
                    _arg = float(_v)
                    _setter = _mel.set_material_instance_scalar_parameter_value
                    _reader = _mel.get_material_instance_scalar_parameter_value
                _setter(_obj, _n, _arg)   # 返回值不可信，一律回读
                _one[_n] = _flat(_reader(_obj, _n))
            except Exception as _e:
                _one[_n] = "ERROR: %s" % str(_e).split("\\n")[0][:120]
        try:
            _mel.update_material_instance(_obj)
        except Exception:
            pass
        if any(str(_x).startswith("ERROR:") for _x in _one.values()):
            _failed.append({"asset": _p["asset"], "results": _one})
        else:
            _applied.append({"asset": _p["asset"], "results": _one})
    if not _applied:
        raise RuntimeError("一个都没改成功：%s" % _failed[:3])
    _result = {"ok": True, "result": {
        "dry_run": False, "applied_count": len(_applied), "failed_count": len(_failed),
        "applied": _applied[:100], "failed": _failed[:20],
        "note": ("参数已写进材质实例但**还没存盘**，要落盘请用 save_asset。"
                 "结果是回读值，不是入参回显。"),
    }}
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
                          class_name=_s(kwargs.get("class_name") or ""),
                          limit=int(kwargs.get("limit") or 50))
        if op == "run_python":
            return render(TPL_RUN_PYTHON, code=_s(kwargs.get("code") or ""))
        if op == "rename_asset":
            return render(TPL_RENAME_ASSET,
                          source=_s(kwargs.get("source") or ""),
                          destination=_s(kwargs.get("destination") or ""))
        if op == "duplicate_asset":
            return render(TPL_DUPLICATE_ASSET,
                          source=_s(kwargs.get("source") or ""),
                          destination=_s(kwargs.get("destination") or ""))
        if op == "rename_assets":
            assets = [str(v) for v in (kwargs.get("assets") or [])]
            return render(TPL_RENAME_ASSETS,
                          assets=json.dumps(assets, ensure_ascii=False),
                          pattern=_s(kwargs.get("pattern") or ""),
                          replacement=_s(kwargs.get("replacement") or ""),
                          dry_run=bool(kwargs.get("dry_run", True)))
        if op == "delete_asset":
            assets = [str(v) for v in (kwargs.get("assets") or [])]
            return render(TPL_DELETE_ASSET,
                          assets=json.dumps(assets, ensure_ascii=False),
                          dry_run=bool(kwargs.get("dry_run", True)),
                          recursive=bool(kwargs.get("recursive", True)))
        if op == "find_asset_referencers":
            return render(TPL_LIST_ASSET_REFERENCERS,
                          asset=_s(kwargs.get("asset") or ""),
                          load_assets=bool(kwargs.get("load_assets", False)))
        if op == "get_asset_props":
            return render(TPL_GET_ASSET_PROPS, asset=_s(kwargs.get("asset") or ""))
        if op == "get_material_params":
            return render(TPL_GET_MATERIAL_PARAMS, asset=_s(kwargs.get("asset") or ""))
        if op == "set_material_params":
            return render(
                TPL_SET_MATERIAL_PARAMS,
                asset=_s(kwargs.get("asset") or ""),
                scalars=json.dumps(kwargs.get("scalars") or {}, ensure_ascii=False, default=str),
                vectors=json.dumps(kwargs.get("vectors") or {}, ensure_ascii=False, default=str),
                textures=json.dumps(kwargs.get("textures") or {}, ensure_ascii=False, default=str),
                switches=json.dumps(kwargs.get("static_switch") or {}, ensure_ascii=False, default=str),
                dry_run=bool(kwargs.get("dry_run", True)))
        if op == "set_material_params_batch":
            return render(
                TPL_SET_MATERIAL_PARAMS_BATCH,
                pairs=json.dumps(kwargs.get("pairs") or [], ensure_ascii=False, default=str),
                scalars=json.dumps(kwargs.get("scalars") or {}, ensure_ascii=False, default=str),
                vectors=json.dumps(kwargs.get("vectors") or {}, ensure_ascii=False, default=str),
                dry_run=bool(kwargs.get("dry_run", True)))
        if op == "get_selection":
            return build(TPL_GET_SELECTION)
        if op == "select_actors":
            labels = [str(v) for v in (kwargs.get("labels") or [])]
            return render(TPL_SELECT_ACTORS,
                          labels=json.dumps(labels, ensure_ascii=False),
                          clear=bool(kwargs.get("clear", True)))
        if op == "align_actors":
            labels = [str(v) for v in (kwargs.get("labels") or [])]
            return render(TPL_ALIGN_ACTORS,
                          labels=json.dumps(labels, ensure_ascii=False),
                          axis=_s(kwargs.get("axis") or "z"),
                          mode=_s(kwargs.get("mode") or "average"))
        if op == "transform_actors":
            labels = [str(v) for v in (kwargs.get("labels") or [])]

            def _vec3(key):
                value = kwargs.get(key)
                return json.dumps([float(v) for v in value]) if value else "None"

            return render(TPL_TRANSFORM_ACTORS,
                          labels=json.dumps(labels, ensure_ascii=False),
                          location=_vec3("location"), rotation=_vec3("rotation"),
                          scale=_vec3("scale"),
                          relative=bool(kwargs.get("relative", False)),
                          dry_run=bool(kwargs.get("dry_run", True)))
        if op == "delete_actors":
            labels = [str(v) for v in (kwargs.get("labels") or [])]
            return render(TPL_DELETE_ACTORS,
                          labels=json.dumps(labels, ensure_ascii=False),
                          dry_run=bool(kwargs.get("dry_run", True)))
        if op == "duplicate_actor":
            return render(TPL_DUPLICATE_ACTOR,
                          actor_label=_s(kwargs.get("actor_label") or ""),
                          new_label=_s(kwargs.get("new_label") or ""),
                          offset=json.dumps([float(v) for v in (kwargs.get("offset") or [0, 0, 0])]))
        if op == "rename_actor":
            return render(TPL_RENAME_ACTOR,
                          actor_label=_s(kwargs.get("actor_label") or ""),
                          new_label=_s(kwargs.get("new_label") or ""))
        if op == "get_actor_props":
            paths = [str(v) for v in (kwargs.get("paths") or [])]
            return render(TPL_GET_ACTOR_PROPS,
                          actor_label=_s(kwargs.get("actor_label") or ""),
                          paths=json.dumps(paths, ensure_ascii=False))
        if op == "set_actor_props":
            return render(TPL_SET_ACTOR_PROPS,
                          actor_label=_s(kwargs.get("actor_label") or ""),
                          properties=json.dumps(kwargs.get("properties") or {},
                                                ensure_ascii=False, default=str))
        if op == "save_level":
            return build(TPL_SAVE_LEVEL)
        if op == "focus_viewport":
            return render(TPL_FOCUS_VIEWPORT,
                          actor_label=_s(kwargs.get("actor_label") or ""),
                          distance=float(kwargs.get("distance") or 600.0))
        if op == "restore_viewport":
            return render(TPL_RESTORE_VIEWPORT,
                          location=json.dumps(list(kwargs.get("location") or [])),
                          rotation=json.dumps(list(kwargs.get("rotation") or [])))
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