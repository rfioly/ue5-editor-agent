"""MockBackend：内存里的假 UE5，用于「没装引擎」时验证整个 agent 闭环。

它实现的操作与真实桥接完全一致，所以：
- 现在就能验证 agent 循环、工具层、多步任务、错误处理是否正确；
- 装了 UE5 之后，只需把 backend 从 mock 换成 remote_exec，上层代码零改动。
"""

from __future__ import annotations

import copy
import json
import os
import struct
import tempfile
import zlib
from typing import Any

from .base import Backend, BackendError


def _write_gradient_png(path: str, width: int, height: int) -> None:
    """用标准库手写一张 RGB 渐变 PNG。

    只为离线演示和测试服务：让「截图工具返回了一个真实存在的图片」这件事
    在没有引擎的机器上也能端到端验证。用 zlib + struct 手搓，避免引入 Pillow。
    """
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # 每行的 filter type：0 = None
        for x in range(width):
            raw.append((x * 255) // max(1, width - 1))
            raw.append((y * 255) // max(1, height - 1))
            raw.append(140)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", header)
           + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
           + chunk(b"IEND", b""))
    with open(path, "wb") as handle:
        handle.write(png)


def _default_level() -> list[dict]:
    return [
        {"label": "Floor", "class": "StaticMeshActor", "location": [0.0, 0.0, 0.0]},
        {"label": "DirectionalLight", "class": "DirectionalLight", "location": [0.0, 0.0, 1000.0]},
        {"label": "SkyAtmosphere", "class": "SkyAtmosphere", "location": [0.0, 0.0, 0.0]},
    ]


class MockBackend(Backend):
    """假引擎。可以注入故障来测试 agent 的容错路径。"""

    name = "mock"

    def __init__(self, level: list[dict] | None = None, fail_ops: set[str] | None = None):
        self.level: list[dict] = copy.deepcopy(level or _default_level())
        self.fail_ops = fail_ops or set()
        self.assets = [
            "/Game/StarterContent/Props/SM_Chair.SM_Chair",
            "/Game/StarterContent/Props/SM_TableRound.SM_TableRound",
            "/Game/StarterContent/Materials/M_Rock.M_Rock",
            "/Game/StarterContent/Blueprints/BP_Light.BP_Light",
        ]
        self.spawn_count = 0
        self.call_log: list[tuple[str, dict]] = []

    # ---- 供测试断言用 ----
    def actor_labels(self) -> list[str]:
        return [a["label"] for a in self.level]

    def call(self, op: str, **kwargs: Any) -> dict:
        self.call_log.append((op, kwargs))
        if op in self.fail_ops:
            raise BackendError(f"[mock] 注入的故障：{op}")

        handler = getattr(self, f"_op_{op}", None)
        if handler is None:
            raise BackendError(f"[mock] 不支持的操作：{op}")
        return handler(**kwargs)

    # ---- 各操作实现 ----
    def _op_get_editor_state(self, **_: Any) -> dict:
        return {
            "engine_version": "5.4.4-0+++UE5+Release-5.4 (mock)",
            "project_name": "MockProject",
            "project_dir": "C:/MockProject/",
            "current_level": "/Game/Maps/DemoMap",
            "actor_count": len(self.level),
            "is_mock": True,
        }

    def _op_list_actors(self, class_filter: str = "", name_contains: str = "", limit: int = 50) -> dict:
        actors = self.level
        if class_filter:
            actors = [a for a in actors if class_filter.lower() in a["class"].lower()]
        if name_contains:
            actors = [a for a in actors if name_contains.lower() in a["label"].lower()]
        return {"total_matched": len(actors), "actors": actors[:limit]}

    def _op_spawn_actor(
        self,
        class_name: str,
        location: list[float] | None = None,
        rotation: list[float] | None = None,
        label: str = "",
    ) -> dict:
        if not class_name:
            raise BackendError("[mock] 缺少参数 class_name")
        loc = [float(v) for v in (location or [0.0, 0.0, 0.0])]
        if len(loc) != 3:
            raise BackendError(f"[mock] location 必须是 3 个数字，收到 {location}")
        self.spawn_count += 1
        entry = {
            "label": label or f"{class_name}_{self.spawn_count}",
            "class": class_name,
            "location": loc,
        }
        self.level.append(entry)
        return {"spawned": entry, "actor_count": len(self.level)}

    def _op_set_actor_transform(
        self,
        actor_label: str,
        location: list[float] | None = None,
        rotation: list[float] | None = None,
        scale: list[float] | None = None,
    ) -> dict:
        target = next((a for a in self.level if a["label"] == actor_label), None)
        if target is None:
            raise BackendError(f"[mock] 找不到名为 '{actor_label}' 的 Actor")
        if location is not None:
            if len(location) != 3:
                raise BackendError("[mock] location 必须是 3 个数字")
            target["location"] = [float(v) for v in location]
        return {"updated": target, "rotation": rotation, "scale": scale}

    def _op_find_assets(self, path: str = "/Game", name_contains: str = "", limit: int = 50) -> dict:
        found = [a for a in self.assets if a.startswith(path)]
        if name_contains:
            found = [a for a in found if name_contains.lower() in a.lower()]
        return {"total_matched": len(found), "assets": found[:limit]}

    def _op_run_python(self, code: str) -> dict:
        # mock 里不真执行代码，只回显，避免测试期间产生副作用
        return {"stdout": "", "result": None,
                "note": f"[mock] 收到 {len(code)} 字符代码，未执行"}

    def _op_screenshot(self, width: int = 800, height: int = 450,
                       output_dir: str = "", file_name: str = "ue5_agent_viewport.png",
                       fov: float = 90.0) -> dict:
        """真的写出一张 PNG，但画面是程序生成的渐变，不是引擎渲染。

        这么做而不是返回假路径，是为了让「拿到路径 → 打开文件」这一段在离线
        状态下也是真的可验证的：路径存在、字节数非零、能被图片查看器打开。
        """
        width = int(width)
        height = int(height)
        if width < 16 or height < 16:
            raise BackendError("[mock] width / height 不能小于 16")
        if width > 4096 or height > 4096:
            raise BackendError("[mock] width / height 不能大于 4096")
        directory = output_dir or os.path.join(tempfile.gettempdir(), "ue5_agent_mock")
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, file_name or "ue5_agent_viewport.png")
        _write_gradient_png(path, width, height)
        return {
            "path": path.replace("\\", "/"),
            "width": width,
            "height": height,
            "bytes": os.path.getsize(path),
            "camera_source": "mock",
            "camera_location": [0.0, 0.0, 0.0],
            "camera_rotation": [0.0, 0.0, 0.0],
            "level": "/Game/Maps/DemoMap",
            "note": "[mock] 这是程序生成的占位图，不是引擎渲染结果",
            "fov": fov,
        }

    # ---- ToolsetRegistry（模拟 UE 5.8 的真实情况：只注册了少数 toolset）----
    def _op_list_toolsets(self, **_: Any) -> dict:
        toolsets = [
            {
                "name": "ToolsetRegistry.AgentSkillToolset",
                "version": "1.0",
                "description": "提供用于列出、读取和创建/更新技能的工具。",
                "tool_count": 4,
                "tool_names": [
                    "ToolsetRegistry.AgentSkillToolset.UpdateSkill",
                    "ToolsetRegistry.AgentSkillToolset.ListSkills",
                    "ToolsetRegistry.AgentSkillToolset.GetSkills",
                    "ToolsetRegistry.AgentSkillToolset.CreateSkill",
                ],
            },
            {
                "name": "aimodule_toolset.toolsets.behavior_tree.BehaviorTreeTools",
                "version": "1.0",
                "description": "Inspect BehaviorTree (BT) assets.",
                "tool_count": 7,
                "tool_names": ["aimodule_toolset.toolsets.behavior_tree.BehaviorTreeTools.GetTree"],
            },
        ]
        return {
            "toolset_count": len(toolsets),
            "total_tool_count": sum(t["tool_count"] for t in toolsets),
            "toolsets": toolsets,
        }

    def _op_get_toolset_schema(self, toolset_name: str) -> dict:
        known = {t["name"] for t in self._op_list_toolsets()["toolsets"]}
        if toolset_name not in known:
            raise BackendError(f"[mock] 没有名为 '{toolset_name}' 的 toolset，现有：{sorted(known)}")
        return {
            "name": toolset_name,
            "version": "1.0",
            "tools": [
                {
                    "name": toolset_name + ".ListSkills",
                    "description": "获取项目中所有 AgentSkills 的摘要。",
                    "inputSchema": {"type": "object"},
                    "outputSchema": {"type": "object", "properties": {
                        "returnValue": {"type": "object", "description": "技能路径到描述的字典"}}},
                }
            ],
        }

    def _op_call_toolset_tool(self, toolset_name: str, tool_name: str,
                              arguments: dict | None = None) -> dict:
        if not toolset_name or not tool_name:
            raise BackendError("[mock] toolset_name / tool_name 不能为空")
        return {
            "tool": tool_name,
            "value": json.dumps({"returnValue": {"/Game/Skills/MySkill.MySkill_C": "示例技能"}},
                                ensure_ascii=False),
            "arguments_echo": arguments or {},
        }