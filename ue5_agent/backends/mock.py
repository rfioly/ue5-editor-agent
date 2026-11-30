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
    """三层场景：地面、平行光、天空。rotation 与 scale 都写全。

    批量对齐/变换要读改 rotation 和 scale，缺字段的桩会让「先读后写」的模板
    在离线就 KeyError——而真机上是不会的，那种差异比测试失败更难查。
    """
    return [
        {"label": "Floor", "class": "StaticMeshActor",
         "location": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0]},
        {"label": "DirectionalLight", "class": "DirectionalLight",
         "location": [0.0, 0.0, 1000.0], "rotation": [0.0, -45.0, 0.0], "scale": [1.0, 1.0, 1.0]},
        {"label": "SkyAtmosphere", "class": "SkyAtmosphere",
         "location": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0]},
    ]


# 这些类在真关卡里会横跨整个世界（Landscape 常常是 -10 万 ~ 7 万），
# 算包围盒时必须剔掉，否则中心点会落在十几万单位外的荒野上。
_BACKGROUND_CLASSES = ("landscape", "skyatmosphere", "exponentialheightfog",
                       "worldpartitionminimap", "skylight")


def _is_background_class(class_name: str) -> bool:
    lowered = (class_name or "").lower()
    return any(token in lowered for token in _BACKGROUND_CLASSES)


def _default_props() -> dict[str, dict]:
    """每个 label 一份嵌套属性树，模拟 Actor -> 组件 -> 属性 的点路径下钻。

    单独存一张表而不是塞进 level 里，是因为 level 的每条记录会原样进
    list_actors 的返回，属性混进去会让那个工具的输出变胖、也看不出重点。
    """
    return {
        "Floor": {"tags": [], "mobility": "Static", "light_component": {}},
        "DirectionalLight": {
            "tags": [],
            "mobility": "Movable",
            "light_component": {"intensity": 6.0, "attenuation_radius": 0.0, "cast_shadows": True},
        },
        "SkyAtmosphere": {"tags": [], "mobility": "Static", "light_component": {}},
    }


def _default_assets() -> list[dict]:
    """假资产表：带 class，因为 find_assets 的卖点就是让模型分得清类型。

    路径刻意不带 ".AssetName" 后缀 —— 真实后端的 find_assets 返回的是
    AssetData.package_name，形态就是这样。带后缀的写法仍然能查（does_asset_exist
    两种都认），但工具吐出来的必须和真引擎长得一样，否则测试过了上线出错。
    """
    return [
        {"path": "/Game/StarterContent/Props/SM_Chair", "class": "StaticMesh"},
        {"path": "/Game/StarterContent/Props/SM_TableRound", "class": "StaticMesh"},
        {"path": "/Game/StarterContent/Materials/M_Rock", "class": "Material"},
        {"path": "/Game/StarterContent/Blueprints/BP_Light", "class": "Blueprint"},
        {"path": "/Game/Textures/T_Grid", "class": "Texture2D"},
        {"path": "/Game/StarterContent/Materials/MI_Rock_A", "class": "MaterialInstanceConstant"},
        {"path": "/Game/StarterContent/Materials/MI_Rock_B", "class": "MaterialInstanceConstant"},
    ]


def _default_material_params() -> dict[str, dict]:
    """假材质参数表：父材质 + 两个实例，覆盖 scalar / vector / texture / switch 四类。

    两个实例的初始值不同，这样「批量改参」的测试才验得出来是不是每一条都改了。
    """
    def _params(roughness: float, tint: list[float], use_tint: bool) -> dict:
        return {
            "scalar": {"Roughness": roughness, "Metallic": 0.0},
            "vector": {"Tint": tint},
            "texture": {"Albedo": "/Engine/EngineResources/DefaultTexture"},
            "static_switch": {"UseTint": use_tint},
        }

    return {
        "/Game/StarterContent/Materials/M_Rock": _params(0.5, [1.0, 0.5, 0.25, 1.0], False),
        "/Game/StarterContent/Materials/MI_Rock_A": _params(0.5, [1.0, 0.5, 0.25, 1.0], False),
        "/Game/StarterContent/Materials/MI_Rock_B": _params(0.25, [0.5, 0.5, 0.5, 1.0], True),
    }


def _default_referencers() -> dict[str, list[str]]:
    """假引用表：给 find_asset_referencers 一个非空样本，好让测试能验两条分支。"""
    return {
        "/Game/StarterContent/Materials/M_Rock": [
            "/Game/StarterContent/Props/SM_Chair",
            "/Game/Maps/DemoMap",
        ],
    }


class MockBackend(Backend):
    """假引擎。可以注入故障来测试 agent 的容错路径。"""

    name = "mock"

    def __init__(self, level: list[dict] | None = None, fail_ops: set[str] | None = None):
        self.level: list[dict] = copy.deepcopy(level or _default_level())
        self.fail_ops = fail_ops or set()
        self.assets: list[dict] = _default_assets()
        self.asset_referencers: dict[str, list[str]] = _default_referencers()
        self.props: dict[str, dict] = _default_props()
        self.material_params: dict[str, dict] = _default_material_params()
        self.selection: list[str] = []
        self.spawn_count = 0
        self.saved_count = 0
        self.viewport_camera: tuple[list[float], list[float]] = (
            [-200.0, 0.0, 92.0], [0.0, 0.0, 180.0])
        self.call_log: list[tuple[str, dict]] = []

    # ---- 供测试断言用 ----
    def actor_labels(self) -> list[str]:
        return [a["label"] for a in self.level]

    def _find(self, actor_label: str) -> dict:
        """按 label 找唯一 Actor，找不到 / 撞名都抛错。

        撞名这条不是洁癖：UE 允许两个 Actor 同名（set_actor_label 不去重），
        真实后端会直接拒绝操作，mock 必须复现同样的行为，否则测试里过得去的
        代码上线就会静默改错对象。
        """
        hits = [a for a in self.level if a["label"] == actor_label]
        if not hits:
            raise BackendError(
                f"[mock] 找不到名为 '{actor_label}' 的 Actor，请先用 list_actors 确认名称")
        if len(hits) > 1:
            raise BackendError(
                f"[mock] 有 {len(hits)} 个 Actor 都叫 '{actor_label}'，无法确定操作哪一个")
        return hits[0]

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
            "rotation": [float(v) for v in (rotation or [0.0, 0.0, 0.0])],
            "scale": [1.0, 1.0, 1.0],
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

    def _op_find_assets(self, path: str = "/Game", name_contains: str = "",
                        class_name: str = "", limit: int = 50) -> dict:
        found = [a for a in self.assets if a["path"].startswith(path)]
        if name_contains:
            found = [a for a in found if name_contains.lower() in a["path"].lower()]
        if class_name:
            found = [a for a in found if class_name.lower() in a["class"].lower()]
        total = len(found)
        summary: dict[str, int] = {}
        for item in found:
            summary[item["class"]] = summary.get(item["class"], 0) + 1
        return {
            "total_matched": total,
            "returned": len(found[:limit]),
            "truncated": total > limit,
            "assets": found[:limit],
            "class_summary": dict(sorted(summary.items(), key=lambda kv: -kv[1])),
            "note": "[mock] 假资产表，不是真的项目内容",
        }

    def _op_run_python(self, code: str) -> dict:
        # mock 里不真执行代码，只回显，避免测试期间产生副作用
        return {"stdout": "", "result": None,
                "note": f"[mock] 收到 {len(code)} 字符代码，未执行"}

    # ---- 资产操作 ----
    def _find_asset(self, path: str) -> dict:
        """按路径找唯一资产，语义必须与真实后端一致：找不到报错、不猜。"""
        want = str(path or "").strip()
        if not want:
            raise BackendError("资产路径不能为空。请先用 find_assets 拿到真实路径。")
        # 允许带 ".AssetName" 后缀，真实后端的 does_asset_exist 两种都认。
        bare = want.split(".")[0]
        exact = [a for a in self.assets if a["path"].split(".")[0] == bare]
        if not exact:
            raise BackendError(
                f"资产不存在：{want}。请先用 find_assets 确认真实路径（不带 .AssetName 后缀）。")
        return exact[0]

    def _op_rename_asset(self, source: str = "", destination: str = "") -> dict:
        item = self._find_asset(source)
        dst = str(destination or "").strip()
        if not dst:
            raise BackendError("destination 不能为空。")
        if any(a["path"] == dst for a in self.assets):
            raise BackendError(f"目标已存在：{dst}。换个名字，或先删掉它。")
        item["path"] = dst
        return {"source": source, "destination": dst, "renamed": True,
                "note": "[mock] 假资产表，只改了内存里的路径"}

    def _op_rename_assets(
        self,
        assets: list[str] = None,
        pattern: str = "",
        replacement: str = "",
        dry_run: bool = True,
    ) -> dict:
        """批量改名。行为对齐真后端：整批拒绝、dry_run 默认、只改名字不改目录。"""
        import re

        paths = [str(p) for p in (assets or [])]
        if not paths:
            raise BackendError("assets 不能为空，请给出要改名的资产路径列表。")
        if not pattern:
            raise BackendError("pattern 不能为空，请给出要匹配的正则（只作用于资产名）。")
        try:
            rx = re.compile(pattern)
        except Exception as exc:
            raise BackendError(f"pattern 不是合法正则：{exc}") from exc

        plan = []
        missing = []
        conflicts = []
        seen_targets = {}
        known = {a["path"].split(".")[0]: a for a in self.assets}
        for raw in paths:
            p = raw.split(".")[0]
            if p not in known:
                missing.append(p)
                continue
            directory, _, name = p.rpartition("/")
            new_name = rx.sub(replacement, name)
            if new_name == name:
                continue
            dst = directory + "/" + new_name
            if dst in known:
                conflicts.append(
                    {"source": p, "destination": dst, "reason": "磁盘上已存在"}
                )
                continue
            if dst in seen_targets:
                conflicts.append(
                    {
                        "source": p,
                        "destination": dst,
                        "reason": f"与本批次 {seen_targets[dst]} 撞同一个目标名",
                    }
                )
                continue
            seen_targets[dst] = p
            plan.append(
                {"source": p, "destination": dst, "old_name": name, "new_name": new_name}
            )

        if missing:
            raise BackendError(
                f"这些资产不存在，整批不动：{missing}。请先用 find_assets 确认真实路径。"
            )
        if conflicts:
            raise BackendError(
                "这些目标会被撞掉，整批不动（覆盖会静默丢数据）："
                f"{conflicts}。把 pattern 收窄一点，让每个资产改出来的名字互不相同。"
            )

        if dry_run:
            return {
                "dry_run": True,
                "count": len(plan),
                "plan": plan[:100],
                "skipped": len(paths) - len(plan) - len(missing),
                "note": "[mock] 预演。要真的改名，把 dry_run 设成 false。",
            }

        for item in plan:
            known[item["source"]]["path"] = item["destination"]
            known[item["destination"]] = known.pop(item["source"])
        return {
            "dry_run": False,
            "renamed_count": len(plan),
            "failed_count": 0,
            "renamed": plan[:100],
            "failed": [],
            "note": "[mock] 假资产表，只改了内存里的路径",
        }

    def _op_duplicate_asset(self, source: str = "", destination: str = "") -> dict:
        item = self._find_asset(source)
        dst = str(destination or "").strip()
        if not dst:
            raise BackendError("destination 不能为空。")
        if any(a["path"] == dst for a in self.assets):
            raise BackendError(f"目标已存在：{dst}。duplicate 不会覆盖。")
        self.assets.append({"path": dst, "class": item["class"]})
        return {"source": source, "destination": dst, "duplicated": True,
                "note": "[mock] 假资产表"}

    def _op_delete_asset(self, assets: list[str] | None = None,
                         dry_run: bool = True, recursive: bool = True) -> dict:
        paths = [str(p) for p in (assets or [])]
        if not paths:
            raise BackendError("assets 不能为空。")
        bare = lambda p: str(p).split(".")[0]  # noqa: E731
        plan, missing = [], []
        for p in paths:
            key = bare(p)
            hit = [a for a in self.assets if bare(a["path"]) == key]
            if hit:
                plan.append({"path": p, "kind": "asset"})
                continue
            children = [a for a in self.assets
                        if bare(a["path"]).startswith(key.rstrip("/") + "/")]
            if children:
                plan.append({"path": p, "kind": "directory",
                             "asset_count": len(children),
                             "sample": [c["path"] for c in children[:5]]})
                continue
            missing.append(p)
        if missing:
            raise BackendError(
                "以下路径既不是资产也不是目录，整批操作已取消：" + "、".join(missing))
        if dry_run:
            return {"dry_run": True, "count": len(plan), "would_delete": plan,
                    "note": "[mock] 预演，什么都没删"}
        done, failed = [], []
        for item in plan:
            if item["kind"] == "asset":
                key = bare(item["path"])
                self.assets = [a for a in self.assets if bare(a["path"]) != key]
            else:
                prefix = bare(item["path"]).rstrip("/") + "/"
                self.assets = [a for a in self.assets
                               if not bare(a["path"]).startswith(prefix)]
            done.append(item["path"])
        return {"dry_run": False, "deleted": done, "failed": failed,
                "note": "[mock] 假资产表"}

    def _op_find_asset_referencers(self, asset: str = "", load_assets: bool = False) -> dict:
        self._find_asset(asset)
        refs = list(self.asset_referencers.get(str(asset).split(".")[0], []))
        return {"asset": asset, "referencer_count": len(refs),
                "referencers": refs[:50], "truncated": len(refs) > 50,
                "note": "[mock] 假引用表"}

    def _op_get_asset_props(self, asset: str = "") -> dict:
        item = self._find_asset(asset)
        return {"properties": {"asset": item["path"], "class": item["class"]},
                "note": "[mock] 假资产表"}

    # ---- 材质实例参数 ----
    def _op_get_material_params(self, asset: str = "") -> dict:
        item = self._find_asset(asset)
        if item["class"] not in ("MaterialInstanceConstant", "MaterialInstance",
                                 "Material"):
            raise BackendError(
                f"只能读材质/材质实例的参数，{item['path']} 是 {item['class']}。")
        params = self.material_params.get(item["path"])
        if params is None:
            raise BackendError(
                f"{item['path']} 上没有任何参数。"
                "父材质里没有 Scalar/Vector/Texture/Switch 参数时就是这样。")
        out = {
            "asset": item["path"], "class": item["class"],
            "scalar": dict(params.get("scalar") or {}),
            "vector": {k: list(v) for k, v in (params.get("vector") or {}).items()},
            "texture": dict(params.get("texture") or {}),
            "static_switch": dict(params.get("static_switch") or {}),
        }
        out["total"] = sum(len(out[k]) for k in
                           ("scalar", "vector", "texture", "static_switch"))
        out["errors"] = {}
        out["note"] = "[mock] 假参数表"
        return out

    def _op_set_material_params(
        self,
        asset: str = "",
        scalars: dict | None = None,
        vectors: dict | None = None,
        textures: dict | None = None,
        static_switch: dict | None = None,
        dry_run: bool = True,
    ) -> dict:
        item = self._find_asset(asset)
        if item["class"] not in ("MaterialInstanceConstant", "MaterialInstance"):
            raise BackendError(
                f"只能改材质实例的参数，当前是 {item['class']}。要改父材质本身请用 run_python。")
        current = self.material_params.get(item["path"])
        if current is None:
            raise BackendError(f"{item['path']} 上没有任何参数。")

        requests = []
        for kind, given in (("scalar", scalars), ("vector", vectors),
                            ("texture", textures), ("static_switch", static_switch)):
            for name, value in (given or {}).items():
                requests.append((kind, str(name), value))
        if not requests:
            raise BackendError("没有给出任何要改的参数。")

        known = {k: set((current.get(k) or {}).keys()) for k in
                 ("scalar", "vector", "texture", "static_switch")}
        unknown = [{"kind": k, "name": n} for k, n, _v in requests if n not in known[k]]
        if unknown:
            raise BackendError(
                f"这些参数在这个材质实例上不存在，一个都不改：{unknown}。"
                f"现有参数：{ {k: sorted(v) for k, v in known.items() if v} }")

        if dry_run:
            return {
                "dry_run": True, "asset": item["path"], "class": item["class"],
                "would_change": [{"kind": k, "name": n, "value": repr(v)}
                                 for k, n, v in requests],
                "count": len(requests),
                "note": "[mock] 预演。要真的改，把 dry_run 设成 false。",
            }

        applied = []
        for kind, name, value in requests:
            if kind == "vector":
                if not isinstance(value, (list, tuple)) or len(value) not in (3, 4):
                    raise BackendError("vector 参数要 3 或 4 个数")
                stored = [float(v) for v in value]
                if len(stored) == 3:
                    stored.append(1.0)
            elif kind == "scalar":
                stored = float(value)
            elif kind == "static_switch":
                stored = bool(value)
            else:
                stored = str(value)
            current[kind][name] = stored
            applied.append({"kind": kind, "name": name, "returned": False,
                            "readback": (stored if not isinstance(stored, list)
                                         else [round(float(v), 4) for v in stored])})
        return {
            "dry_run": False, "asset": item["path"], "class": item["class"],
            "applied": applied, "failed": [], "updated": True,
            "note": "[mock] 假参数表。注意 returned 恒为 False——"
                    "真机上这个 setter 也经常返回 False 但其实写成功了，成败以回读为准。",
        }

    def _op_set_material_params_batch(
        self,
        pairs: list | None = None,
        scalars: dict | None = None,
        vectors: dict | None = None,
        dry_run: bool = True,
    ) -> dict:
        pairs = list(pairs or [])
        if not pairs:
            raise BackendError("pairs 不能为空，给一组 {asset, params} 对象。")

        plan = []
        missing = []
        not_mi = []
        unknown = []
        for raw in pairs:
            path = str((raw or {}).get("asset") or "").split(".")[0]
            if not path:
                missing.append("(空路径)")
                continue
            match = [a for a in self.assets if a["path"].split(".")[0] == path]
            if not match:
                missing.append(path)
                continue
            cls = match[0]["class"]
            if cls not in ("MaterialInstanceConstant", "MaterialInstance"):
                not_mi.append({"asset": path, "class": cls})
                continue
            current = self.material_params.get(path) or {}
            known = set()
            for kind in ("scalar", "vector"):
                known |= set((current.get(kind) or {}).keys())
            want = dict(scalars or {})
            want.update((raw or {}).get("params") or {})
            bad = [str(k) for k in want if str(k) not in known]
            if bad:
                unknown.append({"asset": path, "unknown": bad, "known": sorted(known)})
                continue
            plan.append({"asset": path, "params": {str(k): v for k, v in want.items()}})

        if missing:
            raise BackendError(f"这些资产不存在，整批不动：{missing}。")
        if not_mi:
            raise BackendError(f"这些不是材质实例，整批不动：{not_mi}")
        if unknown:
            raise BackendError(f"这些参数名不存在，整批不动：{unknown}")
        if not plan:
            raise BackendError("没有任何可改的材质实例。")

        if dry_run:
            return {
                "dry_run": True, "count": len(plan),
                "plan": [{"asset": p["asset"],
                          "params": {k: repr(v) for k, v in p["params"].items()}}
                         for p in plan[:100]],
                "note": "[mock] 预演。要真的改，把 dry_run 设成 false。",
            }

        applied = []
        for p in plan:
            current = self.material_params[p["asset"]]
            results = {}
            for name, value in p["params"].items():
                if isinstance(value, (list, tuple)):
                    stored = [float(v) for v in value]
                    if len(stored) == 3:
                        stored.append(1.0)
                    current.setdefault("vector", {})[name] = stored
                    results[name] = [round(float(v), 4) for v in stored]
                else:
                    stored = float(value)
                    current.setdefault("scalar", {})[name] = stored
                    results[name] = stored
            applied.append({"asset": p["asset"], "results": results})
        return {
            "dry_run": False, "applied_count": len(applied), "failed_count": 0,
            "applied": applied[:100], "failed": [],
            "note": "[mock] 假参数表",
        }

    # ---- 删除 / 复制 / 改名 ----
    # ---- 选区 / 批量对齐 / 批量变换 ----
    def _op_get_selection(self, **_: Any) -> dict:
        picked = []
        for label in self.selection:
            hit = [a for a in self.level if a["label"] == label]
            if hit:
                picked.append({"label": hit[0]["label"], "class": hit[0]["class"],
                               "location": list(hit[0]["location"])})
        note = ("[mock] 编辑器里当前选中的 Actor" if picked
                else "[mock] 编辑器里当前没有选中任何 Actor")
        return {"count": len(picked), "actors": picked, "note": note}

    def _op_select_actors(self, labels: list[str] | None = None, clear: bool = True) -> dict:
        labels = [str(v) for v in (labels or [])]
        if not labels:
            if not clear:
                # 既没给名字又不许清空：什么都没发生，直说。
                return {"count": len(self.selection),
                        "selected": [{"label": lb, "class": self._find(lb)["class"]}
                                     for lb in self.selection],
                        "note": "[mock] labels 为空且 clear=False，选区保持原样"}
            self.selection = []
            return {"count": 0, "selected": [], "note": "[mock] 已清空选区"}
        # 先全部校验，再动选区：半途失败留下一个残缺选区比直接报错更难查。
        for lb in labels:
            self._find(lb)
        if clear:
            self.selection = []
        for lb in labels:
            if lb not in self.selection:
                self.selection.append(lb)
        return {"count": len(self.selection),
                "selected": [{"label": lb, "class": self._find(lb)["class"]}
                             for lb in self.selection],
                "note": "[mock] 已在编辑器里选中这些 Actor"}

    def _resolve_targets(self, labels: list[str] | None) -> list[dict]:
        """labels 为空 = 用当前选区。这是对齐/变换两个工具共同的取目标规则。"""
        labels = [str(v) for v in (labels or [])]
        if labels:
            return [self._find(lb) for lb in labels]
        if not self.selection:
            raise BackendError(
                "[mock] 没有任何目标：既没传 labels，编辑器里也没有选中 Actor")
        return [self._find(lb) for lb in self.selection]

    def _op_align_actors(self, labels: list[str] | None = None,
                         axis: str = "z", mode: str = "average") -> dict:
        if axis not in ("x", "y", "z"):
            raise BackendError(f"[mock] axis 只能是 x / y / z，收到 '{axis}'")
        if mode not in ("min", "max", "center", "average"):
            raise BackendError(
                f"[mock] mode 只能是 min / max / center / average，收到 '{mode}'")
        targets = self._resolve_targets(labels)
        if len(targets) < 2:
            raise BackendError(
                f"[mock] 对齐至少要 2 个 Actor，当前只有 {len(targets)} 个")
        ai = {"x": 0, "y": 1, "z": 2}[axis]
        values = [t["location"][ai] for t in targets]
        if mode == "min":
            target_value = min(values)
        elif mode == "max":
            target_value = max(values)
        elif mode == "center":
            target_value = (min(values) + max(values)) / 2.0
        else:
            target_value = sum(values) / float(len(values))
        moved = []
        for actor in targets:
            before = list(actor["location"])
            after = list(before)
            after[ai] = target_value
            actor["location"] = after
            moved.append({"label": actor["label"],
                          "from": [round(v, 3) for v in before],
                          "to": [round(v, 3) for v in after]})
        return {"axis": axis, "mode": mode, "target": round(target_value, 6),
                "count": len(moved), "moved": moved, "note": "[mock] 已对齐"}

    def _op_transform_actors(
        self,
        labels: list[str] | None = None,
        location: list[float] | None = None,
        rotation: list[float] | None = None,
        scale: list[float] | None = None,
        relative: bool = False,
        dry_run: bool = True,
    ) -> dict:
        def triple(value, field):
            if value is None:
                return None
            if len(value) != 3:
                raise BackendError(f"[mock] {field} 必须是 3 个数字")
            return [float(v) for v in value]

        dloc = triple(location, "location")
        drot = triple(rotation, "rotation")
        dscl = triple(scale, "scale")
        if dloc is None and drot is None and dscl is None:
            raise BackendError(
                "[mock] location / rotation / scale 至少要给一个")
        targets = self._resolve_targets(labels)
        plan = []
        for actor in targets:
            entry = {
                "label": actor["label"],
                "location": list(actor["location"]),
                "rotation": list(actor.get("rotation") or [0.0, 0.0, 0.0]),
                "scale": list(actor.get("scale") or [1.0, 1.0, 1.0]),
            }
            if dloc is not None:
                entry["location_after"] = (
                    [round(entry["location"][i] + dloc[i], 3) for i in range(3)]
                    if relative else [round(v, 3) for v in dloc])
            if drot is not None:
                entry["rotation_after"] = (
                    [round(entry["rotation"][i] + drot[i], 3) for i in range(3)]
                    if relative else [round(v, 3) for v in drot])
            if dscl is not None:
                entry["scale_after"] = (
                    [round(entry["scale"][i] * dscl[i], 3) for i in range(3)]
                    if relative else [round(v, 3) for v in dscl])
            plan.append(entry)
        if dry_run:
            return {"dry_run": True, "relative": relative, "count": len(plan),
                    "would_change": plan, "note": "[mock] 预演，什么都没改"}
        for actor, entry in zip(targets, plan):
            if "location_after" in entry:
                actor["location"] = list(entry["location_after"])
            if "rotation_after" in entry:
                actor["rotation"] = list(entry["rotation_after"])
            if "scale_after" in entry:
                actor["scale"] = list(entry["scale_after"])
        applied = [{"label": a["label"], "location": list(a["location"])} for a in targets]
        return {"dry_run": False, "relative": relative,
                "count": len(applied), "applied": applied, "note": "[mock] 已变换"}

    def _op_delete_actors(self, labels: list[str] | None = None, dry_run: bool = True) -> dict:
        labels = [str(v) for v in (labels or [])]
        if not labels:
            raise BackendError("[mock] labels 不能为空")
        targets = [self._find(lb) for lb in labels]
        plan = [{"label": a["label"], "class": a["class"], "location": a["location"]} for a in targets]
        before = len(self.level)
        if dry_run:
            return {"dry_run": True, "would_delete": plan, "count": len(plan),
                    "actor_count_before": before, "actor_count_after": before,
                    "note": "[mock] 预演，什么都没删"}
        for actor in targets:
            self.level.remove(actor)
            self.props.pop(actor["label"], None)
        return {"dry_run": False, "deleted": plan, "count": len(plan),
                "actor_count_before": before, "actor_count_after": len(self.level),
                "note": "[mock] 已删除"}

    def _op_duplicate_actor(self, actor_label: str, new_label: str = "",
                            offset: list[float] | None = None) -> dict:
        src = self._find(actor_label)
        delta = [float(v) for v in (offset or [0.0, 0.0, 0.0])]
        if len(delta) != 3:
            raise BackendError("[mock] offset 必须是 3 个数字")
        self.spawn_count += 1
        label = new_label or f"{actor_label}{self.spawn_count}"
        if any(a["label"] == label for a in self.level):
            raise BackendError(f"[mock] 已经有叫 '{label}' 的 Actor 了")
        dup = {
            "label": label,
            "class": src["class"],
            "location": [src["location"][i] + delta[i] for i in range(3)],
            "rotation": list(src.get("rotation") or [0.0, 0.0, 0.0]),
            "scale": list(src.get("scale") or [1.0, 1.0, 1.0]),
        }
        self.level.append(dup)
        self.props[label] = copy.deepcopy(self.props.get(actor_label, {}))
        return {"source": actor_label, "duplicated": dup, "actor_count": len(self.level)}

    def _op_rename_actor(self, actor_label: str, new_label: str) -> dict:
        if not new_label:
            raise BackendError("[mock] new_label 不能为空")
        actor = self._find(actor_label)
        if any(a["label"] == new_label for a in self.level):
            raise BackendError(f"[mock] 已经有叫 '{new_label}' 的 Actor 了，改名会造成重名")
        old = actor["label"]
        actor["label"] = new_label
        if old in self.props:
            self.props[new_label] = self.props.pop(old)
        return {"old_label": old, "new_label": actor["label"], "class": actor["class"]}

    # ---- 属性读写 ----
    def _op_get_actor_props(self, actor_label: str, paths: list[str] | None = None) -> dict:
        actor = self._find(actor_label)
        tree = self.props.get(actor["label"], {})
        got: dict[str, Any] = {}
        errors: dict[str, str] = {}
        for path in (paths or []):
            cursor: Any = tree
            try:
                for seg in str(path).split("."):
                    if not isinstance(cursor, dict):
                        raise KeyError(f"'{seg}' 的上一层不是对象")
                    cursor = cursor[seg]
                got[str(path)] = cursor
            except Exception as exc:
                errors[str(path)] = f"{type(exc).__name__}: {exc}"
        return {"label": actor["label"], "class": actor["class"],
                "properties": got, "errors": errors}

    def _op_set_actor_props(self, actor_label: str, properties: dict | None = None) -> dict:
        actor = self._find(actor_label)
        properties = properties or {}
        if not properties:
            raise BackendError("[mock] properties 不能为空")
        tree = self.props.setdefault(actor["label"], {})
        applied: dict[str, Any] = {}
        failed: dict[str, str] = {}
        for path, value in properties.items():
            segs = str(path).split(".")
            cursor: Any = tree
            try:
                for seg in segs[:-1]:
                    cursor = cursor[seg]
                if not isinstance(cursor, dict):
                    raise KeyError(f"'{segs[-1]}' 的上一层不是对象")
                cursor[segs[-1]] = value
                applied[str(path)] = cursor[segs[-1]]
            except Exception as exc:
                failed[str(path)] = f"{type(exc).__name__}: {exc}"
        if failed and not applied:
            raise BackendError(f"[mock] 所有属性都没写成功：{failed}")
        return {"label": actor["label"], "applied": applied, "failed": failed,
                "note": "[mock] applied 是写完回读到的值"}

    # ---- 保存 ----
    def _op_save_level(self, **_: Any) -> dict:
        self.saved_count += 1
        return {"saved_current": True, "saved_all_dirty": None,
                "note": f"[mock] 假装保存了，累计 {self.saved_count} 次"}

    # ---- 对准视口 ----
    def _op_focus_viewport(self, actor_label: str = "", distance: float = 600.0) -> dict:
        distance = float(distance)
        if distance <= 0:
            raise BackendError("[mock] distance 必须大于 0")
        if actor_label:
            actor = self._find(actor_label)
            center, target = actor["location"], actor["label"]
        else:
            if not self.level:
                raise BackendError("[mock] 关卡里没有任何 Actor，无法确定对准哪里")
            # 剔掉地形/天空/雾这类占满整个世界的背景 Actor，理由见真实模板。
            usable = [a for a in self.level
                      if not _is_background_class(a.get("class", ""))] or self.level
            xs = [a["location"][0] for a in usable]
            ys = [a["location"][1] for a in usable]
            zs = [a["location"][2] for a in usable]
            center = [(min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0,
                      (min(zs) + max(zs)) / 2.0]
            target = "(整个关卡)"
        previous = self.viewport_camera
        # 和真实模板同一套构图：yaw=180 背面看过去，pitch=-25 略微俯视
        import math
        yaw, pitch = 180.0, -25.0
        loc = [
            center[0] + math.cos(math.radians(yaw)) * math.cos(math.radians(pitch)) * distance,
            center[1] + math.sin(math.radians(yaw)) * math.cos(math.radians(pitch)) * distance,
            center[2] + math.sin(math.radians(-pitch)) * distance,
        ]
        self.viewport_camera = (loc, [0.0, pitch, yaw])
        return {
            "target": target,
            "camera_location": [round(v, 2) for v in loc],
            "camera_rotation": [0.0, pitch, yaw],
            "previous_location": [round(v, 2) for v in previous[0]],
            "previous_rotation": [round(v, 2) for v in previous[1]],
            "note": "[mock] 视口状态已改，可用 restore_viewport 传 previous_* 恢复",
        }

    # ---- 还原视口 ----
    def _op_restore_viewport(self, location: list = None, rotation: list = None) -> dict:
        def _triple(value, name):
            if not isinstance(value, (list, tuple)) or len(value) != 3:
                raise BackendError(f"[mock] {name} 必须是 3 个数字的数组")
            try:
                return [float(v) for v in value]
            except (TypeError, ValueError):
                raise BackendError(f"[mock] {name} 里必须都是数字，收到 {value!r}")

        loc = _triple(location, "location")
        rot = _triple(rotation, "rotation")
        previous = self.viewport_camera
        self.viewport_camera = (loc, rot)
        return {
            "camera_location": [round(v, 2) for v in loc],
            "camera_rotation": [round(v, 2) for v in rot],
            "previous_location": [round(v, 2) for v in previous[0]],
            "previous_rotation": [round(v, 2) for v in previous[1]],
            "note": "[mock] 相机已按给定坐标还原",
        }

    # ---- 截图 ----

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