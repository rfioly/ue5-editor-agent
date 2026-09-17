"""一个够用的假 unreal 模块，让生成的代码能在离线环境下真正跑起来。

为什么值得写：只做 compile() 只能发现语法错误。之前那个花括号 bug 是**运行时**才炸的
（{{"a":1}} 生成的是"含字典的集合" → TypeError: unhashable type），
语法完全合法。注入这个假模块后就能真跑一遍，把这类问题在离线阶段拦住。
"""

from __future__ import annotations

import sys
import types


class Object:
    pass


class Vector:
    def __init__(self, x=0.0, y=0.0, z=0.0):
        self.x, self.y, self.z = float(x), float(y), float(z)


class Rotator:
    def __init__(self, roll=0.0, pitch=0.0, yaw=0.0):
        self.roll, self.pitch, self.yaw = float(roll), float(pitch), float(yaw)


class _Actor:
    _counter = 0

    def __init__(self, label="Actor", cls="Actor"):
        self._label = label
        self._cls = cls
        self._loc = Vector()

    def get_actor_label(self):
        return self._label

    def set_actor_label(self, label):
        self._label = label

    def get_class(self):
        return types.SimpleNamespace(get_name=lambda: self._cls)

    def get_actor_location(self):
        return self._loc

    def set_actor_location(self, vec, sweep=False, teleport=False):
        self._loc = vec

    def set_actor_rotation(self, rot, teleport=False):
        pass

    def set_actor_scale3d(self, vec):
        pass


class _ActorSubsystem:
    actors = [_Actor("Floor", "StaticMeshActor"), _Actor("Sun", "DirectionalLight")]

    def get_all_level_actors(self):
        return list(self.actors)

    def spawn_actor_from_class(self, cls, loc, rot):
        _Actor._counter += 1
        actor = _Actor(f"New_{_Actor._counter}", getattr(cls, "__name__", "Actor"))
        actor.set_actor_location(loc)
        self.actors.append(actor)
        return actor


def make_duplicate_label_sub():
    """造一个含同名 Actor 的子系统，用来测歧义检测。"""
    sub = _ActorSubsystem()
    sub.actors = [_Actor("Dup", "PointLight"), _Actor("Dup", "PointLight")]
    return sub


class _UnrealEditorSubsystem:
    def get_editor_world(self):
        return types.SimpleNamespace(get_path_name=lambda: "/Game/Maps/Fake.Fake")


class _Paths:
    @staticmethod
    def get_project_file_path():
        return "C:/Fake/FakeProject.uproject"

    @staticmethod
    def project_dir():
        return "C:/Fake/"

    @staticmethod
    def project_saved_dir():
        return "C:/Fake/Saved/"


class _SystemLibrary:
    @staticmethod
    def get_engine_version():
        return "5.8.2-0+++UE5+Release-5.8 (fake)"


class _EditorAssetLibrary:
    @staticmethod
    def list_assets(path, recursive=True, include_folder=False):
        return ["/Game/Props/SM_Chair.SM_Chair", "/Game/Mats/M_Rock.M_Rock"]

    @staticmethod
    def load_blueprint_class(path):
        return None


class _AsyncResult:
    is_complete = True
    error = None
    value = '{"returnValue": {}}'

    def get_value_as_json_string(self):
        return self.value


class _ToolsetRegistry:
    @staticmethod
    def get_all_toolset_json_schemas():
        import json
        return json.dumps([{
            "name": "ToolsetRegistry.AgentSkillToolset",
            "version": "1.0",
            "description": "fake",
            "tools": [{"name": "ToolsetRegistry.AgentSkillToolset.ListSkills"}],
        }], ensure_ascii=False)

    @staticmethod
    def execute_tool(toolset, tool, args):
        return _AsyncResult()


class _ScopedEditorTransaction:
    def __init__(self, label=""):
        self.label = label

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def install(actor_subsystem=None) -> types.ModuleType:
    """把假 unreal 装进 sys.modules，返回模块对象。

    actor_subsystem: 可选，替换默认的关卡子系统（测歧义等场景时用）。
    """
    module = types.ModuleType("unreal")
    module.Object = Object
    module.Vector = Vector
    module.Rotator = Rotator
    module.EditorActorSubsystem = type("EditorActorSubsystem", (), {})
    module.UnrealEditorSubsystem = type("UnrealEditorSubsystem", (), {})
    module.ScopedEditorTransaction = _ScopedEditorTransaction
    module.Paths = _Paths
    module.SystemLibrary = _SystemLibrary
    module.EditorAssetLibrary = _EditorAssetLibrary
    module.ToolsetRegistry = _ToolsetRegistry
    module.PointLight = type("PointLight", (Object,), {})
    module.StaticMeshActor = type("StaticMeshActor", (Object,), {})

    _subsystems = {
        module.EditorActorSubsystem: actor_subsystem or _ActorSubsystem(),
        module.UnrealEditorSubsystem: _UnrealEditorSubsystem(),
    }
    module.get_editor_subsystem = lambda cls: _subsystems.get(cls)
    module.load_class = lambda outer, path: None
    module.register_slate_post_tick_callback = lambda fn: object()

    sys.modules["unreal"] = module
    return module


def uninstall() -> None:
    sys.modules.pop("unreal", None)