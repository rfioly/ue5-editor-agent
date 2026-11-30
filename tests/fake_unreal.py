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
        self._props = {}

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

    # UObject 的反射式属性访问。截图模板要靠这两个把组件和贴图塞进 Actor。
    def get_editor_property(self, name, default=None):
        return self._props.get(name, default)

    def set_editor_property(self, name, value):
        self._props[name] = value


class _SceneCaptureComponent2D(Object):
    """只记录被设了哪些属性，capture_scene 时把内容交给 RenderTarget。"""

    def __init__(self, target=None):
        self.props = {}
        self.target = target

    def set_editor_property(self, name, value):
        self.props[name] = value
        if name == "texture_target":
            self.target = value

    def get_editor_property(self, name, default=None):
        return self.props.get(name, default)

    def capture_scene(self):
        if self.target is not None:
            self.target.captured = True


class TextureRenderTarget2D(Object):
    def __init__(self, *args, **kwargs):
        self.props = {"size_x": 1, "size_y": 1}
        self.captured = False

    def set_editor_property(self, name, value):
        self.props[name] = value

    def get_editor_property(self, name, default=None):
        return self.props.get(name, default)


class SceneCapture2D(_Actor):
    def __init__(self, label="SceneCapture2D", cls="SceneCapture2D"):
        super().__init__(label, cls)
        self._props["capture_component2d"] = _SceneCaptureComponent2D()


class _MathLibrary:
    @staticmethod
    def find_look_at_rotation(from_vec, to_vec):
        return Rotator()


class SceneCaptureSource:
    SCS_BASE_COLOR = "SCS_BASE_COLOR"
    SCS_FINAL_COLOR_HDR = "SCS_FINAL_COLOR_HDR"
    SCS_FINAL_COLOR_LDR = "SCS_FINAL_COLOR_LDR"
    SCS_SCENE_COLOR_HDR = "SCS_SCENE_COLOR_HDR"
    SCS_SCENE_DEPTH = "SCS_SCENE_DEPTH"


class TextureRenderTargetFormat:
    RTF_R8 = "RTF_R8"
    RTF_RGBA8 = "RTF_RGBA8"
    RTF_RGBA8_SRGB = "RTF_RGBA8_SRGB"
    RTF_RGBA16F = "RTF_RGBA16F"


class _RenderingLibrary:
    """假的导出器：真的往磁盘写一个最小的合法 PNG，尺寸取 RenderTarget 的属性。

    写真文件（而不是返回假路径）是刻意的——这样截图模板里「导出后检查文件存在
    且非空」那段逻辑在离线测试里也真的被执行到，而不是被短路跳过。
    """

    @staticmethod
    def export_render_target(world, rt, directory, name):
        import os
        import struct
        import zlib

        width = int(rt.get_editor_property("size_x") or 1)
        height = int(rt.get_editor_property("size_y") or 1)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, name)

        def chunk(tag, data):
            return (struct.pack(">I", len(data)) + tag + data
                    + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

        rows = b"".join(b"\x00" + b"\x20\x40\x60" * width for _ in range(height))
        png = (b"\x89PNG\r\n\x1a\n"
               + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(rows, 6))
               + chunk(b"IEND", b""))
        with open(path, "wb") as handle:
            handle.write(png)
        return True


class _ActorSubsystem:
    actors = [_Actor("Floor", "StaticMeshActor"), _Actor("Sun", "DirectionalLight")]

    def __init__(self):
        self.actors = list(type(self).actors)

    def get_all_level_actors(self):
        return list(self.actors)

    def spawn_actor_from_class(self, cls, loc, rot):
        _Actor._counter += 1
        if isinstance(cls, type) and issubclass(cls, _Actor):
            actor = cls()
        else:
            actor = _Actor(f"New_{_Actor._counter}", getattr(cls, "__name__", "Actor"))
        actor.set_actor_location(loc)
        self.actors.append(actor)
        return actor

    def destroy_actor(self, actor):
        if actor in self.actors:
            self.actors.remove(actor)
            return True
        return False


def make_duplicate_label_sub():
    """造一个含同名 Actor 的子系统，用来测歧义检测。"""
    sub = _ActorSubsystem()
    sub.actors = [_Actor("Dup", "PointLight"), _Actor("Dup", "PointLight")]
    return sub


class _UnrealEditorSubsystem:
    def __init__(self):
        # 截图模板会先问视口相机；真引擎里没聚焦时会返回 None，
        # 这里的默认值代表"视口可用"，另有 None 的变体用来测包围盒兜底。
        self.viewport_camera = (Vector(-200.0, 0.0, 92.0), Rotator(0.0, 0.0, 180.0))

    def get_editor_world(self):
        return types.SimpleNamespace(get_path_name=lambda: "/Game/Maps/Fake.Fake")

    def get_level_viewport_camera_info(self):
        return self.viewport_camera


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

    @staticmethod
    def convert_relative_path_to_full(path):
        return str(path).replace("\\", "/")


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


def install(actor_subsystem=None, editor_subsystem=None) -> types.ModuleType:
    """把假 unreal 装进 sys.modules，返回模块对象。

    actor_subsystem:  可选，替换默认的关卡子系统（测歧义等场景时用）。
    editor_subsystem: 可选，替换默认的编辑器子系统（测视口相机拿不到时的兜底）。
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
    module.MathLibrary = _MathLibrary
    module.RenderingLibrary = _RenderingLibrary
    module.SceneCaptureSource = SceneCaptureSource
    module.TextureRenderTargetFormat = TextureRenderTargetFormat
    module.TextureRenderTarget2D = TextureRenderTarget2D
    module.SceneCapture2D = SceneCapture2D
    module.PointLight = type("PointLight", (Object,), {})
    module.StaticMeshActor = type("StaticMeshActor", (Object,), {})

    _subsystems = {
        module.EditorActorSubsystem: actor_subsystem or _ActorSubsystem(),
        module.UnrealEditorSubsystem: editor_subsystem or _UnrealEditorSubsystem(),
    }
    module.get_editor_subsystem = lambda cls: _subsystems.get(cls)
    module.load_class = lambda outer, path: None
    module.register_slate_post_tick_callback = lambda fn: object()
    # new_object 必须返回真正的新实例：截图模板靠它拿一个"不进关卡包"的 RenderTarget
    module.new_object = lambda cls, *args, **kwargs: cls(*args, **kwargs)

    sys.modules["unreal"] = module
    return module


def uninstall() -> None:
    sys.modules.pop("unreal", None)