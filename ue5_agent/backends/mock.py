"""MockBackend：内存里的假 UE5，用于「没装引擎」时验证整个 agent 闭环。

它实现的操作与真实桥接完全一致，所以：
- 现在就能验证 agent 循环、工具层、多步任务、错误处理是否正确；
- 装了 UE5 之后，只需把 backend 从 mock 换成 bridge，上层代码零改动。
"""

from __future__ import annotations

import copy
import json
from typing import Any

from .base import Backend, BackendError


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