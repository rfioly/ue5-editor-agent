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


class LinearColor:
    def __init__(self, r=0.0, g=0.0, b=0.0, a=1.0):
        self.r, self.g, self.b, self.a = float(r), float(g), float(b), float(a)


class Rotator:
    def __init__(self, roll=0.0, pitch=0.0, yaw=0.0):
        self.roll, self.pitch, self.yaw = float(roll), float(pitch), float(yaw)


class _PropBag:
    """按名字存属性的小容器，模拟「组件」这一层。

    真引擎里属性大多不在 Actor 身上而在组件上（光源强度在 light_component 上），
    点路径下钻就是靠这里撑起来的。没有它，get_actor_props / set_actor_props
    两个模板的第二段路径根本走不到。
    """

    def __init__(self, values=None):
        self._values = dict(values or {})

    def get_editor_property(self, name, default=None):
        if name not in self._values:
            raise Exception(f"Failed to find property '{name}'")
        return self._values[name]

    def set_editor_property(self, name, value):
        self._values[name] = value


class _Actor:
    _counter = 0

    def __init__(self, label="Actor", cls="Actor"):
        self._label = label
        self._cls = cls
        self._loc = Vector()
        self._rot = Rotator()
        self._scale = Vector(1.0, 1.0, 1.0)
        self._props = {"light_component": _PropBag({"intensity": 6.0, "cast_shadows": True})}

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

    # 旋转和缩放必须真的存下来：批量对齐/变换的模板会「先读原值、算新值、再写」，
    # 桩里如果 set 是空实现，测试就只能验「没抛异常」，验不出算得对不对。
    def get_actor_rotation(self):
        return self._rot

    def set_actor_rotation(self, rot, teleport=False):
        self._rot = rot

    def get_actor_scale3d(self):
        return self._scale

    def set_actor_scale3d(self, vec):
        self._scale = vec

    # UObject 的反射式属性访问。截图模板要靠这两个把组件和贴图塞进 Actor。
    def get_editor_property(self, name, default=None):
        if name not in self._props:
            if default is not None:
                return default
            raise Exception(f"Failed to find property '{name}' for attribute '{name}' on '{self._cls}'")
        return self._props[name]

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


class _MathHelper:
    @staticmethod
    def find_look_at_rotation(from_vec, to_vec):
        return Rotator()


class _LevelEditorSubsystem:
    """视口相机 API 的假实现。

    注意真引擎里 get_level_viewport_camera_info **必须传 viewport_config_key**，
    不传会 TypeError。这里签名带上参数就是为了让漏传的模板在离线测试里也炸掉，
    而不是等上线才发现。
    """

    def __init__(self):
        self.camera = (Vector(-200.0, 0.0, 92.0), Rotator(0.0, 0.0, 180.0))
        self.fov = 90.0
        self.saved_current_level = True
        self.saved_all_dirty = None
        self.invalidated = 0

    def get_active_viewport_config_key(self):
        return "FourPanes2x2.Viewport 1.Viewport1"

    def get_level_viewport_camera_info(self, viewport_config_key):
        if not viewport_config_key:
            raise TypeError("missing required argument 'viewport_config_key'")
        return self.camera

    def set_level_viewport_camera_info(self, location, rotation, viewport_config_key):
        if not viewport_config_key:
            raise TypeError("missing required argument 'viewport_config_key'")
        self.camera = (location, rotation)
        return True

    def get_level_viewport_fov(self, viewport_config_key):
        return self.fov

    def set_level_viewport_fov(self, fov, viewport_config_key):
        self.fov = fov
        return True

    def editor_invalidate_viewports(self):
        self.invalidated += 1

    def save_current_level(self):
        return self.saved_current_level

    def save_all_dirty_levels(self):
        return self.saved_all_dirty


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
        # 必须 deepcopy：类属性里的 Actor 实例是共享的，浅拷贝只复制了列表，
        # 里面还是同一批对象。而改名/改属性是就地修改对象 —— 浅拷贝会让一个测试
        # 把 Floor 改名成「地板」，后面所有测试都找不到 Floor 了（实际踩过）。
        import copy

        self.actors = copy.deepcopy(type(self).actors)
        self.selected: list = []

    def get_all_level_actors(self):
        return list(self.actors)

    # ---- 选区 ----
    # 真引擎的选区是「对象引用」而不是 label，桩也照抄这一点：
    # 如果桩用 label 存选区，改名之后选区就断了，而真引擎里选区是跟着对象走的。
    def get_selected_level_actors(self):
        return [a for a in self.selected if a in self.actors]

    def set_selected_level_actors(self, actors):
        # 真引擎这个方法会先清空再选中（docstring: "Clear the current world editor
        # selection and select the provided actors"），桩必须照抄，否则「追加」
        # 会被测成分替换 —— 线上就成了点第二个把第一个丢掉。
        self.selected = list(actors)

    def set_actor_selection_state(self, actor, should_be_selected):
        if should_be_selected:
            if actor not in self.selected:
                self.selected.append(actor)
        elif actor in self.selected:
            self.selected.remove(actor)

    def clear_actor_selection_set(self):
        self.selected = []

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

    def duplicate_actor(self, actor, to_world=None, offset=None):
        import copy

        dup = copy.deepcopy(actor)
        if offset is not None:
            dup._loc = Vector(actor._loc.x + offset.x,
                              actor._loc.y + offset.y,
                              actor._loc.z + offset.z)
        dup._rot = Rotator(actor._rot.roll, actor._rot.pitch, actor._rot.yaw)
        dup._scale = Vector(actor._scale.x, actor._scale.y, actor._scale.z)
        # 引擎的自动编号行为：同名会加后缀，这里简化成直接追加计数，够测试用
        _Actor._counter += 1
        dup._label = f"{actor._label}{_Actor._counter}"
        self.actors.append(dup)
        return dup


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


class _AssetData:
    """AssetRegistry 返回的单条记录。模板读的是 package_name 和 asset_class_path。"""

    def __init__(self, path, cls):
        self.package_name = path
        self.asset_class_path = types.SimpleNamespace(asset_name=cls)
        self.asset_class = cls


class _AssetRegistry:
    def __init__(self, entries):
        self._entries = entries

    def get_assets_by_path(self, path, recursive=True):
        return [e for e in self._entries if str(e.package_name).startswith(path)]

    def get_assets_by_class(self, top_level_path, search_sub_classes=True):
        return list(self._entries)


class _AssetRegistryHelpers:
    entries = [
        _AssetData("/Game/Props/SM_Chair", "StaticMesh"),
        _AssetData("/Game/Mats/M_Rock", "Material"),
        _AssetData("/Game/Tex/T_Grid", "Texture2D"),
    ]

    @staticmethod
    def get_asset_registry():
        import types as _types

        return _AssetRegistry(list(_AssetRegistryHelpers.entries))


class _FakeAssetSubsystem:
    """假 EditorAssetSubsystem。

    路径语义刻意与真引擎对齐：
    - does_asset_exist 认带 ".AssetName" 后缀和不带的两种写法；
    - rename_asset 是 2 个参数（实测 5.8.2 传第 3 个会 TypeError）；
    - delete_asset 是 Force Delete，不检查引用；
    - delete_directory 只在目录空了才移除目录本身。
    """

    def __init__(self, assets=None, referencers=None, material_params=None):
        self.assets: dict[str, object] = dict(assets or {
            "/Game/Props/SM_Chair": {"class": "StaticMesh"},
            "/Game/Mats/M_Rock": {"class": "Material"},
            "/Game/Mats/MI_Rock_A": {"class": "MaterialInstanceConstant"},
            "/Game/Mats/MI_Rock_B": {"class": "MaterialInstanceConstant"},
            "/Game/Tex/T_Grid": {"class": "Texture2D"},
        })
        self.dirs: set[str] = {"/Game"}
        self.referencers: dict[str, list[str]] = dict(referencers or {})
        # 材质参数表：键是去后缀的资产路径，值是 {scalar/vector/texture/static_switch: dict}
        self.material_params: dict[str, dict] = dict(material_params or {
            "/Game/Mats/M_Rock": {
                "scalar": {"Roughness": 0.5, "Metallic": 0.0},
                "vector": {"Tint": [1.0, 0.5, 0.25, 1.0]},
                "texture": {"Albedo": "/Engine/EngineResources/DefaultTexture"},
                "static_switch": {"UseTint": False},
            },
            "/Game/Mats/MI_Rock_A": {
                "scalar": {"Roughness": 0.5, "Metallic": 0.0},
                "vector": {"Tint": [1.0, 0.5, 0.25, 1.0]},
                "texture": {"Albedo": "/Engine/EngineResources/DefaultTexture"},
                "static_switch": {"UseTint": False},
            },
            "/Game/Mats/MI_Rock_B": {
                "scalar": {"Roughness": 0.25, "Metallic": 0.0},
                "vector": {"Tint": [0.5, 0.5, 0.5, 1.0]},
                "texture": {"Albedo": "/Engine/EngineResources/DefaultTexture"},
                "static_switch": {"UseTint": True},
            },
        })

    # -- 辅助 --
    @staticmethod
    def _bare(path: str) -> str:
        return str(path or "").split(".")[0]

    def does_asset_exist(self, path):
        return self._bare(path) in self.assets

    def does_directory_exist(self, path):
        want = str(path or "").rstrip("/")
        return any(d == want or d.startswith(want + "/") for d in self.dirs)

    def make_directory(self, path):
        self.dirs.add(str(path or "").rstrip("/"))
        return True

    def list_assets(self, directory, recursive=True, include_folder=False):
        prefix = str(directory or "").rstrip("/") + "/"
        out = [p + "." + p.rsplit("/", 1)[-1] for p in self.assets if p.startswith(prefix)]
        if not recursive:
            out = [p for p in out if "/" not in p[len(prefix):]]
        return out

    # -- 资产 --
    def rename_asset(self, source_asset_path, destination_asset_path):
        src, dst = self._bare(source_asset_path), self._bare(destination_asset_path)
        if src not in self.assets:
            return False
        item = self.assets.pop(src)
        self.assets[dst] = item
        if src in self.referencers:
            self.referencers[dst] = self.referencers.pop(src)
        return True

    def duplicate_asset(self, source_asset_path, destination_asset_path):
        src, dst = self._bare(source_asset_path), self._bare(destination_asset_path)
        if src not in self.assets or dst in self.assets:
            return None
        self.assets[dst] = dict(self.assets[src])
        return object()

    def delete_asset(self, asset_path_to_delete):
        return self.assets.pop(self._bare(asset_path_to_delete), None) is not None

    def delete_directory(self, directory_path):
        prefix = str(directory_path or "").rstrip("/") + "/"
        hit = [p for p in self.assets if p.startswith(prefix)]
        for p in hit:
            del self.assets[p]
        self.dirs = {d for d in self.dirs if not d.startswith(prefix[:-1])} or {"/Game"}
        return True

    def save_asset(self, asset_to_save, only_if_is_dirty=True):
        return self.does_asset_exist(asset_to_save)

    def find_asset_data(self, asset_path):
        bare = self._bare(asset_path)
        if bare not in self.assets:
            return None
        return _AssetData(bare, self.assets[bare]["class"])

    def find_package_referencers_for_asset(self, asset_path, load_assets_to_confirm=False):
        return list(self.referencers.get(self._bare(asset_path), []))

    def load_asset(self, asset_path):
        bare = self._bare(asset_path)
        if bare not in self.assets:
            return None
        return _FakeAssetObject(bare, self.assets[bare]["class"])


class _FakeAssetObject:
    """假资产对象，只需要 get_class() / get_path_name() 和有限的 get_editor_property。

    刻意对齐真引擎：Texture2D 的尺寸没有 "dimensions" 属性（5.8 实测不存在），
    只能走 blueprint_get_size_x/y。桩要照抄这个形状，否则模板在离线上过了、
    上真机就 AttributeError。
    """

    def __init__(self, path, cls):
        self._path = path
        self._cls = cls
        self._props = {"srgb": True, "compression_settings": "TC_DEFAULT"}

    def get_class(self):
        return types.SimpleNamespace(get_name=lambda: self._cls)

    def get_path_name(self):
        return self._path + "." + self._path.rsplit("/", 1)[-1]

    def blueprint_get_size_x(self):
        if not self._cls.startswith("Texture"):
            raise AttributeError("blueprint_get_size_x")
        return 64

    def blueprint_get_size_y(self):
        if not self._cls.startswith("Texture"):
            raise AttributeError("blueprint_get_size_y")
        return 64

    def get_num_triangles(self, lod=0):
        if not self._cls.endswith("Mesh") and self._cls != "StaticMesh":
            raise AttributeError("get_num_triangles")
        return 12

    def get_editor_property(self, name, *args):
        if name in self._props:
            return self._props[name]
        if args:
            return args[0]
        raise Exception(f"Failed to find property '{name}' on '{self._cls}'")


class _FakeMaterialEditingLibrary:
    """假 MaterialEditingLibrary（静态方法库）。

    刻意照抄真引擎的两个怪行为：
    1. set_material_instance_*_parameter_value 写成功了也可能返回 False ——
       5.8.2 实测确实如此，所以这里恒返回 False，逼模板用回读判成败。
    2. 读不存在的参数名不报错，返回默认值 1.0 —— 所以模板必须先枚举参数名。
    参数表挂在 _FakeAssetSubsystem 上，这样"写进去"能被后续读取看到。
    """

    def __init__(self, asset_subsystem):
        self._eas = asset_subsystem

    # -- 参数名枚举 --
    def _names(self, obj, kind):
        params = self._eas.material_params.get(self._eas._bare(obj.get_path_name()))
        return list(((params or {}).get(kind) or {}).keys())

    def get_scalar_parameter_names(self, obj):
        return self._names(obj, "scalar")

    def get_vector_parameter_names(self, obj):
        return self._names(obj, "vector")

    def get_texture_parameter_names(self, obj):
        return self._names(obj, "texture")

    def get_static_switch_parameter_names(self, obj):
        return self._names(obj, "static_switch")

    # -- 读 --
    def _get(self, obj, kind, name):
        params = self._eas.material_params.get(self._eas._bare(obj.get_path_name())) or {}
        # 真引擎：不存在的参数名不抛异常，返回默认值
        return (params.get(kind) or {}).get(str(name), 1.0 if kind == "scalar" else None)

    def get_material_instance_scalar_parameter_value(self, obj, name):
        return self._get(obj, "scalar", name)

    def get_material_instance_vector_parameter_value(self, obj, name):
        return self._get(obj, "vector", name)

    def get_material_instance_texture_parameter_value(self, obj, name):
        return self._get(obj, "texture", name)

    def get_material_instance_static_switch_parameter_value(self, obj, name):
        return self._get(obj, "static_switch", name)

    # -- 写（恒返回 False，对齐真机实测） --
    def _set(self, obj, kind, name, value):
        bare = self._eas._bare(obj.get_path_name())
        params = self._eas.material_params.setdefault(bare, {})
        params.setdefault(kind, {})[str(name)] = value
        return False

    def set_material_instance_scalar_parameter_value(self, obj, name, value):
        return self._set(obj, "scalar", name, float(value))

    def set_material_instance_vector_parameter_value(self, obj, name, value):
        if isinstance(value, LinearColor):
            value = [value.r, value.g, value.b, value.a]
        return self._set(obj, "vector", name, list(value))

    def set_material_instance_texture_parameter_value(self, obj, name, value):
        return self._set(obj, "texture", name, str(value))

    def set_material_instance_static_switch_parameter_value(self, obj, name, value):
        return self._set(obj, "static_switch", name, bool(value))

    def update_material_instance(self, obj):
        return None   # 真引擎返回 None


def install(actor_subsystem=None, editor_subsystem=None,
           level_subsystem=None, asset_subsystem=None) -> types.ModuleType:
    """把假 unreal 装进 sys.modules，返回模块对象。

    actor_subsystem:  可选，替换默认的关卡子系统（测歧义等场景时用）。
    editor_subsystem: 可选，替换默认的编辑器子系统（测视口相机拿不到时的兜底）。
    level_subsystem:  可选，替换默认的关卡编辑器子系统（测保存/视口失败路径）。
    asset_subsystem:  可选，替换默认的资产子系统（测改名/删除/引用查询）。
    """
    module = types.ModuleType("unreal")
    module.Object = Object
    module.Vector = Vector
    module.Rotator = Rotator
    module.LinearColor = LinearColor
    module.EditorActorSubsystem = type("EditorActorSubsystem", (), {})
    module.UnrealEditorSubsystem = type("UnrealEditorSubsystem", (), {})
    module.LevelEditorSubsystem = type("LevelEditorSubsystem", (), {})
    module.EditorAssetSubsystem = type("EditorAssetSubsystem", (), {})
    module.ScopedEditorTransaction = _ScopedEditorTransaction
    module.Paths = _Paths
    module.SystemLibrary = _SystemLibrary
    module.EditorAssetLibrary = _EditorAssetLibrary
    module.AssetRegistryHelpers = _AssetRegistryHelpers
    module.ToolsetRegistry = _ToolsetRegistry
    module.MathLibrary = _MathLibrary
    module.MathHelper = _MathHelper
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
        module.LevelEditorSubsystem: level_subsystem or _LevelEditorSubsystem(),
        module.EditorAssetSubsystem: asset_subsystem or _FakeAssetSubsystem(),
    }
    # MaterialEditingLibrary 是静态函数库，不是 EditorSubsystem ——
    # get_editor_subsystem(它) 在真引擎上直接 TypeError，所以这样直接挂上去。
    _eas = _subsystems[module.EditorAssetSubsystem]
    module.MaterialEditingLibrary = _FakeMaterialEditingLibrary(_eas)
    module.get_editor_subsystem = lambda cls: _subsystems.get(cls)
    module.load_class = lambda outer, path: None
    module.register_slate_post_tick_callback = lambda fn: object()
    # new_object 必须返回真正的新实例：截图模板靠它拿一个"不进关卡包"的 RenderTarget
    module.new_object = lambda cls, *args, **kwargs: cls(*args, **kwargs)

    sys.modules["unreal"] = module
    return module


def uninstall() -> None:
    sys.modules.pop("unreal", None)