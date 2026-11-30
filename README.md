# UE5 Editor Agent

[![ci](https://github.com/rfioly/ue5-editor-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/rfioly/ue5-editor-agent/actions/workflows/ci.yml)
[![license](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![python](https://img.shields.io/badge/python-3.9%2B-blue.svg)](pyproject.toml)

**Drive the Unreal Engine 5 editor from an LLM agent — zero-install, no C++ plugin.**

An AI agent that operates the UE5 editor in natural language. Tell it *"add a point light at
(500, 0, 300) and show me what it looks like"* and it actually does it inside the running editor,
then takes a screenshot so it can verify the result itself.

It talks to the editor over Epic's built-in **Python Remote Execution** channel, which means:
no C++ plugin to compile, no files dropped into your project, no `.uproject` edits. Works with
DeepSeek / OpenAI / any OpenAI-compatible model, and exposes the same tool set as an **MCP server**
so Claude Code / Cursor / Trae can drive the editor too.

31 tools · 145 tests, zero third-party dependencies · verified against UE 5.8.2 on Windows.

Beyond spawning and moving actors, it can rename and duplicate them, read and write properties
through dot paths (`light_component.intensity`), search assets with class filtering, save the
level on demand, and move the editor viewport to a specific actor — always with an explicit
`restore_viewport` to put the camera back. Destructive operations default to a dry run.

It can also read what you have selected in the viewport and act on that directly — `get_selection`,
`select_actors`, `align_actors`, `transform_actors`. That is the shortest path between a human
pointing at something and an agent changing it: no label needs to be typed out.

It also works on assets, not just level actors: rename, duplicate and delete packages, inspect
what an asset actually contains, and — critically — ask who references it before you touch it
(`find_asset_referencers`). Asset paths are plain `/Game/...` package paths, no `.AssetName`
suffix. Deletes are Force Deletes and do not go through the editor undo stack, so they default
to a dry run too.

Material instances are covered the same way: `get_material_params` enumerates every scalar,
vector, texture and static-switch parameter, `set_material_params` writes one instance and
reads every value back, and `set_material_params_batch` applies a shared set of values across
many instances — plan first, then execute. Both setters verify by reading back, because the
engine's setters can return `False` after a write that actually succeeded.

| | |
|---|---|
| ![viewport screenshot taken by the agent](docs/screenshot.png) | **The agent can see.**<br>`screenshot` spawns a temporary `SceneCapture2D` at your current viewport camera, renders to a transient `TextureRenderTarget2D` (never saved into the level), exports a PNG, then deletes the actor. No Slate UI, no leftover actors, no dirty packages. |

---

## 中文说明

用自然语言操作 Unreal Engine 5 编辑器的 AI agent。输入「在场景里加一盏灯，放到 (500,0,300)」
这类指令，agent 会在编辑器里真实执行，而不是给出操作说明；需要确认结果时它会自己截一张图来看。

已在真实 UE 5.8.2 + Windows 上验证，走 Epic 官方内置的 Python Remote Execution 通道 ——
不需要写 C++ 插件，不需要往 UE 项目里放任何文件。

---

## 一、已验证环境

| 项 | 值 |
|---|---|
| 引擎 | UE 5.8.2（正式发布版） |
| 操作系统 | Windows 10 / 11 |
| 通信通道 | Python Remote Execution（组播 `239.0.0.1:6766`） |
| 验证状态 | 31 个工具全部对真实编辑器实测通过 |

---

## 二、快速验证

```powershell
# 在项目根目录下执行

pip install -e .                        # 可选：装成 ue5-agent 命令
python -m ue5_agent.cli check          # 连真实编辑器，打印引擎/项目/关卡信息
python run_demo_live.py                # 无 API Key 也能跑：agent 会真实修改当前关卡
python run_demo_live.py --dry-run      # 只看剧本，不动编辑器
python run_demo.py                     # 纯离线：假引擎 + 假模型，完全不碰 UE
python tests\run_all.py                # 145 个测试用例，零依赖
python eval\run_eval.py --self-test    # 跑分器自检，不需要 UE / API Key
python eval\run_eval.py                # 对真引擎+真模型跑评测（需要 API Key）
python -m ue5_agent.mcp_server         # 以 MCP server 方式启动（stdio）
```

### MCP 服务器

工具层可以按 **Model Context Protocol** 暴露出去，挂到任意 MCP 客户端：

```json
{
  "mcpServers": {
    "ue5-agent": {
      "command": "python",
      "args": ["-m", "ue5_agent.mcp_server"],
      "cwd": "<项目根目录的绝对路径>"
    }
  }
}
```

挂上之后 Claude Code / Cursor / Trae 就能直接操作 UE5 编辑器。

**MCP 这层只做协议胶水**：工具定义、参数校验、错误回灌、结果裁剪全部复用 `tools.py`，
没有第二份工具列表要维护——加工具只改一处。

两个实现要点：

- **stdout 是协议通道，只能输出 JSON-RPC。** 任何杂输出都会让客户端解析失败。
  所以 `ue5_remote.py` 的进度日志走 stderr —— 库代码不该往 stdout 写东西
  （这个问题骗过了内存流测试，只有真子进程测试才暴露出来）。
- **工具执行失败用 `isError` 标记，不报成 JSON-RPC 错误。** 前者让模型看到错误文本
  自行纠正；后者会让客户端以为连接坏了、直接中断。

### 评测跑分（`eval/`）

`eval/cases.json` 放用例，`eval/run_eval.py` 跑分。**判定靠读引擎状态，不请 LLM 当裁判**——
客观、免费、可复现：

```json
{"id": "spawn_named", "task": "在 (0,0,300) 生成一盏点光源，命名为 EvalLamp",
 "checks": [{"op": "list_actors", "args": {"name_contains": "EvalLamp"},
             "expect_count": 1, "expect_location": [0, 0, 300]}],
 "expect_actor_delta": 1}
```

检查项直接复用工具层的 `backend.call` + 子集比对，没有另写断言引擎。
每条用例前自动清场（删 `Eval*`、复位 `DirectionalLight`），可重复跑。

输出：每条用例的成功/失败 + 失败原因 + 工具调用次数 + 耗时，最后汇总
成功率 / 平均工具调用 / 平均耗时。

`--self-test` 含**反向对照**：一个该通过的用例 + 一个该失败的用例。
没有这条，跑分器自己坏了会把全 FAIL 报成"模型不行"。

### `run_demo_live.py` —— 没有 API Key 时的实战演示

用 `ScriptedLLM`（预设剧本的假模型）顶替大模型，**其余全是真的**：真工具、真传输通道、
真编辑器。所以它会真的在当前关卡里建东西，只是"下一步做什么"由剧本给出。

剧本刻意安排了一次"把类名写错 → 读到报错 → 自己改对"，这是 agent 最核心的能力。
演示会打印完整执行轨迹，并在最后**重新查一遍场景**做独立核实（不信任工具返回值）。

配上 API Key 后，把 `ScriptedLLM` 换成 `LLMClient` 就是完全体，工具和循环一行都不用改。

---

## 三、UE 侧配置（只有两步）

### 1. 启用插件

`编辑 → 插件`：

| 搜什么 | 勾什么 | 作用 |
|---|---|---|
| `Python` | **Python Editor Script Plugin** | 提供 `unreal` 模块，必需 |
| `Editor Scripting` | **Editor Scripting Utilities** | 提供 `EditorActorSubsystem` 等简化 API |
| `Toolset` | **Toolset Registry** | Epic 官方能力注册表（可选，见第六节） |
| `MCP` | **Unreal MCP** | 官方 MCP server（可选，走另一条路时才需要） |

> UE 5.8 的 Python 插件实际是用 CVar `Engine.Python.IsEnabledByDefault` 强制开启的，
> 所以它**不一定出现在 `.uproject` 的 Plugins 列表里**——这是正常现象。

### 2. 打开远程执行开关

`编辑 → 项目设置`（**注意是项目设置，不是编辑器偏好设置**），搜索 `Python`，
在 **Plugins → Python** 页勾上：

- ☑ **Enable Remote Execution?**
- ☑ **Develop Mode**

**然后重启编辑器。** 不重启不生效。

完成。**不需要往项目里放任何脚本文件。**

### 3. 验证

```powershell
python -m ue5_agent.cli check
```

期望输出（项目名、关卡名、Actor 数会因项目而异）：

```
连接成功 [ok]
  engine_version: 5.8.2-56702186+++UE5+Release-5.8
  project_name: <当前项目名>
  current_level: <当前关卡路径>
  actor_count: <关卡内 Actor 总数>
  is_mock: False
```

---

## 四、架构

```
┌──────────────────────────────┐
│  Python agent 进程（客户端）   │
│  ├── agent.py    核心循环     │  ← 发消息 → 收工具调用 → 执行 → 回灌 → 再发
│  ├── tools.py   31 个工具     │  ← schema + 参数校验 + 结果裁剪
│  ├── llm.py      LLM 调用     │  ← OpenAI 兼容（DeepSeek/通义/GLM/Kimi/OpenAI）
│  └── backends/   后端         │  ← remote_exec(真引擎) / mock(假引擎)
└───────────────┬──────────────┘
                │
                │ ① UDP 组播 239.0.0.1:6766 发 ping 找编辑器
                │ ② 收到 pong，拿到编辑器 node_id
                │ ③ 本机开一个 TCP 服务端
                │ ④ UDP 发 open_connection：「来连我，地址是 x:y」
                │ ⑤ 编辑器作为 TCP 客户端连过来   ← 方向是反的
                │ ⑥ 发 command（Python 源码），收 command_result
┌───────────────▼──────────────┐
│  UE5 编辑器内置的 Python       │
│  PythonScriptPlugin           │
│  ── unreal.* API             │
└──────────────────────────────┘
```

### 为什么 TCP 方向是反的

UE 源码里就是这么写的：

```cpp
// PythonScriptRemoteExecution.cpp
CommandChannelSocket = FTcpSocketBuilder(...);
CommandChannelSocket->Connect(*CommandEndpoint.ToInternetAddr());
```

编辑器主动 `Connect` 出去，所以**客户端必须是 TCP 服务端**。这是最容易搞反的一点。

### 结果是怎么回传的

每个操作拼一段自包含 Python 源码发过去，源码里用哨兵前缀把结果打成 JSON：

```python
print("@@UE5AGENT@@" + json.dumps({"ok": True, "result": {...}}))
```

客户端的 `_extract_payload()` 从日志里捞这行（按花括号配平截取，防止和后续日志粘连）。
"自包含"是刻意的：UE 的远程命令每次执行的作用域不一定共享，不依赖任何上次遗留的变量。

---

## 五、两个必须解释的坑（都从 UE 源码里挖出来的）

### 坑 1：`Multicast Bind Address` 默认值把外部工具挡在外面

源码里建组播 socket 是这样：

```cpp
.BoundToAddress(MulticastBindAddress)
.BoundToPort(MulticastGroupEndpoint.Port)
.JoinedToGroup(MulticastGroupEndpoint.Address, MulticastBindAddress)
.WithMulticastInterface(MulticastBindAddress);
```

**同一个 `BindAddress` 被当成绑定地址、入组网卡、出口网卡三用。** 5.8 的默认值是 `127.0.0.1`，
于是编辑器只在**回环网卡**上加入组播组。

本项目默认不修改编辑器配置，而是把出站组播网卡也设成回环来对上（见 `ue5_remote.py`
的 `build_strategies()`，会依次尝试「回环入组」「默认入组」「各块真实网卡」）。

如果哪天连不上，最可靠的修法是：
`项目设置 → 插件 → Python → Python Remote Execution → Advanced → Multicast Bind Address = 0.0.0.0`，然后重启编辑器。

### 坑 2：pong 是发回组播组的，不是单播回请求方

```cpp
void BroadcastPongMessage(const FString& InDestinationNodeId) {
    BroadcastMessage(...);   // 内部 SendTo(BroadcastGroupAddr)
}
```

所以客户端**必须自己调用 `IP_ADD_MEMBERSHIP` 加入组播组**，而且**必须绑定到 6766 端口**
（组播投递按「组地址 + 端口」匹配）。绑到随机端口永远收不到。
排查时需要把所有网卡策略都试一遍才能定位到是未入组。

---

## 六、三十一个工具

| 工具 | 作用 | 备注 |
|---|---|---|
| `get_editor_state` | 引擎版本、项目名、当前关卡、Actor 总数 | 只读 |
| `list_actors` | 列出关卡 Actor（名称/类名/位置），支持筛选 | 只读。改任何东西前必须先用它拿准确名称 |
| `spawn_actor` | 生成 Actor（类名 + 位置 + 旋转 + 命名） | 写操作，可 Ctrl+Z |
| `set_actor_transform` | 改位置/旋转/缩放 | 写操作 |
| `delete_actors` | 删 Actor | **默认 dry_run**，只报告会删什么。见下节 |
| `duplicate_actor` | 复制 Actor，可给新名字和相对位移 | 写操作 |
| `rename_actor` | 改 Actor 的 label，写完回读校验 | 写操作 |
| `get_actor_props` | 读属性，支持 `light_component.intensity` 这种点路径 | 只读。逐条报错，一条坏路径不影响其余 |
| `set_actor_props` | 写属性（点路径），写完回读 | 写操作。`applied` 是回读值，不是它以为写了什么 |
| `find_assets` | 在 `/Game` 下搜资产，可按类过滤 | 只读。返回 path + class，另有类型统计 |
| `get_asset_props` | 读资产属性，按资产类分派取字段 | 只读。贴图尺寸走 `blueprint_get_size_*`，见下节 |
| `get_material_params` | 读材质/材质实例的全部参数（标量/向量/贴图/开关） | 只读。**改参数前必须先调**，参数名只能这样枚举 |
| `set_material_params` | 改一个材质实例的参数，写完回读 | 写操作。参数名先校验，写错整批拒绝 |
| `set_material_params_batch` | 批量给多个材质实例改同一组参数 | **默认 dry_run**。一个不对整批不动 |
| `rename_asset` | 资产改名/移动包路径，写完回读磁盘 | 写操作。目标已存在直接拒绝 |
| `rename_assets` | 批量改名：一批路径 + 一条正则 + 替换串 | **默认 dry_run**。批次内撞名整批拒绝 |
| `duplicate_asset` | 复制资产到新路径 | 写操作。原资产不动 |
| `delete_asset` | 删资产或目录 | **默认 dry_run**。Force Delete，不查引用、不进撤销栈 |
| `find_asset_referencers` | 查谁引用了这个资产 | 只读。**改名或删除之前必须先调** |
| `screenshot` | 从视口相机拍一张图，返回 PNG 路径 | 只读。见下节 |
| `focus_viewport` | 把视口相机挪到某个 Actor 上 | **有副作用**，改的是用户正看的画面 |
| `restore_viewport` | 把相机精确设回给定坐标 | 用来撤销 `focus_viewport` |
| `get_selection` | 读编辑器里当前选中的 Actor | 人和 agent 之间最省事的接口 |
| `select_actors` | 在编辑器里选中/追加选中一批 Actor | 只动选区，不动场景，不进 undo 栈 |
| `align_actors` | 把一批 Actor 对齐到某个轴上的同一个值 | 留空 labels 就用选区；至少 2 个；只改指定轴 |
| `transform_actors` | 批量移动/旋转/缩放 | **默认 dry_run**。只改一个请用 `set_actor_transform` |
| `save_level` | 显式落盘 | **不自动保存**。见下节 |
| `run_python` | 编辑器内执行任意 Python | **兜底** |
| `list_toolsets` | 列出 ToolsetRegistry 里注册了哪些能力集合 | 只读 |
| `get_toolset_schema` | 取某个 toolset 的完整参数 schema | 只读 |
| `call_toolset_tool` | 调用 ToolsetRegistry 里的工具 | 写操作视具体工具而定 |

### 三个刻意做成「不顺手」的工具

多数工具是越顺手越好，这三个反过来——因为它们能造成的破坏不可撤销。

**`delete_actors` 默认 `dry_run=True`。** 远程执行里删掉的 Actor 不进编辑器的撤销栈
（`ScopedEditorTransaction` 只在同一段脚本内有效，调用一返回就没法 Ctrl+Z 了）。
所以默认行为只返回 `would_delete` 清单，要真删必须显式传 `dry_run: false`。
另外：一批里只要有一个名字找不到，整批拒绝，不删一半——删一半留一半会让调用方
无法判断当前处于什么状态。

**`set_actor_props` 的返回值是回读值。** UE 有一堆 setter 会静默忽略非法值、
或者做了 clamp/取整之后照旧返回成功。所以写完必须再 `get_editor_property` 一遍，
`applied` 里放的是读回来的实际值。如果所有路径都失败，它会报错而不是返回一个
`applied: {}` 的「成功」。

**`save_level` 不自动调用。** agent 每改一步就落盘，一旦某步改错就再没有回退余地；
而编辑器内的撤销栈在远程执行里并不可靠。什么时候保存由调用方判断。
用户手动跑 `focus_viewport` 挪完相机、再 `restore_viewport` 放回去，
中间任何一步都不会碰文件。

### `focus_viewport` 与 `restore_viewport`：为什么要两个工具

挪视口是**有副作用**的操作——它改的是用户此刻正在看的画面。所以没有把它塞进
`screenshot` 里偷偷执行，而是拆成独立工具，让调用方明确知道自己在改变什么。

配套的坑：`focus_viewport` 不带 `actor_label` 时会对准整个场景的包围盒中心。
但如果关卡里有 Landscape，它的坐标常是 `-100800 ~ 75600` 这个量级，
算出来的中心点会落到十几万单位外的荒野上，视口一挪过去画面全是地形。
所以包围盒计算会先剔掉 `Landscape` / `SkyAtmosphere` / `ExponentialHeightFog` /
`WorldPartitionMiniMap` / `SkyLight` 这些「跨世界」的背景类（实机踩过才加的）。

还原也必须用 `restore_viewport` 精确设坐标，不能拿「不带 label 的 `focus_viewport`」
当还原用——那会重新框一遍包围盒，落在哪算哪（实测把相机从 `[-200,0,92]` 甩到了
`[-12600.91, -12600.0, -3264.58]`）。

### 五个资产工具：为什么它们长成这样

Actor 和资产是两套完全不同的东西。Actor 在关卡里、有 label、能 Ctrl+Z；
资产是磁盘上的包，操作它不经过编辑器撤销栈，也**不会**自动修正引用。

**`get_asset_props` 按资产类分派，不套全局字段表。** 第一版写的是「对任何资产
挨个取 asset_import_data / dimensions / lod_group / base_material …」，
真机跑下来贴图一片 MISSING、材质几乎全 MISSING——因为不同资产类根本没有共同字段。
现在按类分派：贴图取 `size`（走 `blueprint_get_size_*`，`dimensions` 属性在 5.8
不存在）、`srgb`、`compression_settings`、`lod_group` 等；材质取 `blend_mode`、
`shading_model`、`opacity_mask_clip_value` 与四组参数值；网格取 LOD 与三角形数；
蓝图取父类。未知类走兜底分支列出它自己声明的方法名。
取不到的字段进 `errors`，不影响其余字段——这是有意的，资产类之间的字段差异本来就大。

**`rename_asset` / `duplicate_asset` 写完回读磁盘。** 实测出现过
`delete_asset()` 返回 `False` 但资产其实已经删掉的情况。所以这两个工具不拿返回值
当结论，而是写完再 `does_asset_exist()` 双向校验（新路径存在 + 旧路径消失），
不一致就报错。目标路径已存在时**直接拒绝**，不覆盖——覆盖会静默丢数据。

**`delete_asset` 默认 `dry_run=True`，且整批要么全删要么全不删。** 它背后是
Force Delete：不检查引用、会关掉资产编辑器、不进撤销栈。所以默认只返回
`would_delete` 清单（资产给路径，目录给里头有几个资产 + 前 5 条样本）。
一批里只要有一个路径找不到，整批拒绝——删一半留一半会让调用方无法判断当前状态。

**`find_asset_referencers` 是前两个工具的前置。** 改名会让引用指向新路径，
但只对**已被加载**的资产自动生效；没加载的蓝图/关卡里存的是旧路径。
所以改名前先查一遍引用，note 会明确分两支：「没有其它资产引用它，改名或删除是安全的」
或者「这些资产引用了它……删除会让它们变成空引用」。

**路径一律不带 `.AssetName` 后缀。** `list_assets()` 返回带后缀的
（`/Game/X/Copied.Copied`），`AssetData.package_name` 不带（`/Game/X/Copied`），
工具对外统一用后者。内部比对前先 `split(".")[0]` 归一化，否则传进来的路径匹配不上。
另外 Asset label 与资产路径是两回事，把 `DirectionalLight` 当路径传会被参数校验挡住。

### 选区：为什么不让你报 label

`get_selection` 是这个仓库里最不起眼、但用得最多的一个工具。它做的事只有一件：
把编辑器里当前选中的 Actor 读出来。

为什么值得单独做：任何「批量」操作都需要先指认一批对象，而指认方式有两种 ——
报名字，或者点选。报名字要求调用方先把 label 全部查对，点选则是人已经在做的事。
后者几乎总是更快，也更不容易错：`DirectionalLight` 和 `DirectionalLight2` 差一个字符，
报错起来是两个完全不同的对象。

所以 `align_actors` / `transform_actors` / `delete_actors` 这些批量工具的 `labels`
参数**留空时自动用选区**。流程就是：人在视口里点几下 → agent 问「你选了啥」→ 直接动手。

`select_actors` 则是反方向：让 agent 在编辑器里选中东西，用户能直接看到高亮，
不用去大纲里找。它只动选区，不动场景，也不进 undo 栈 —— 所以不需要 dry_run。

**一个真机踩出来的坑**：`set_selected_level_actors` 的 docstring 是
"Clear the current world editor selection and select the provided actors" ——
它是**替换**不是追加。想往现有选区上加东西，只能逐个 `set_actor_selection_state(actor, True)`。
我们第一版把 `clear=False` 实现成再调一次 `set_selected_level_actors`，结果点第二个就把第一个丢了。
（测试桩也照抄了这个语义，否则离线全过、线上丢对象。）

### `align_actors` 与 `transform_actors`：两种批量改，两种默认

| | `align_actors` | `transform_actors` |
|---|---|---|
| 改几个轴 | 只改你指定的那一个，另两轴原样 | 你给哪组就改哪组 |
| 默认干不干 | 直接干（对齐是个「收敛到同一个值」的幂等操作） | **默认 `dry_run=True`** |
| 为什么 | 对齐错了 Ctrl+Z 一下就回去，且结果肉眼可见 | 一次改一批，轴看错一位就是全场飞散 |

`transform_actors` 的 `relative` 有个不对称的地方，值得单独记住：
`location` / `rotation` 是**相加**，`scale` 是**相乘**。因为在相对模式下，「往右挪 100」
和「放大两倍」本来就是两种运算 —— 缩放如果也相加，`[1,1,1] + [2,2,2] = [3,3,3]` 显然不是任何人的本意。

`align_actors` 的四种 mode 里，`average` 和 `center` 经常被当成一回事，但它们不同：
三个点 `0 / 90 / 100`，`average` 给 63.333，`center` 给 50（最大最小中点）。
代码里这两个分支是分开写的，测试也分别断言。

### 材质实例批量改参：三个把「静默成功」堵死的设计

调研里排行第二的痛点是「同一个材质的一百个实例要统一调某个参数」。
这组工具做起来不难，难的是**它失败的方式全部是静默的**——实测踩到三条：

**1. `set_material_instance_*_parameter_value` 写成功了也可能返回 `False`。**
真机上 `set_material_instance_scalar_parameter_value(mi, "Roughness", 0.8)` 返回
`False`，紧接着 `get_material_instance_scalar_parameter_value(mi, "Roughness")`
读回 `0.800000011920929`。所以返回值只记录进 `returned` 字段、**不据此判定成败**，
成败一律以回读为准，`readback` 里给的是改完之后重新读回来的值。

**2. 写一个不存在的参数名不会报错，而且读回来是默认值。**
`set_...(mi, "NoSuchParam", 1.0)` 返回 `False` 不抛异常；
`get_...(mi, "NoSuchParam")` 返回 `1.0`。也就是说「写错名字」和「写成功」
在返回值上完全一样。所以 `set_material_params` 在动手之前先用
`get_scalar_parameter_names` / `get_vector_parameter_names` /
`get_texture_parameter_names` / `get_static_switch_parameter_names`
把现有参数名枚举出来比对，对不上就**整批拒绝**并列出这个实例上真正有哪些参数名。
这也是 `get_material_params` 存在的理由：参数名没有别的办法查。

**3. 父材质和材质实例都能读，但只有实例能写。**
`get_*_parameter_names` / `get_material_instance_*_value` 对 `Material` 也能用
（返回的是父材质里的默认值），但写参数只对材质实例有意义。
`set_material_params` 会检查类名，碰上 `Material` 直接报错并指向 `run_python`。

另外两个已知边界：
- **`MaterialEditingLibrary` 是 BlueprintFunctionLibrary，不是 EditorSubsystem。**
  `unreal.get_editor_subsystem(unreal.MaterialEditingLibrary)` 会直接
  `TypeError: Parameter must be a 'Class'`。正确用法是 `unreal.MaterialEditingLibrary`
  直接静态调用。
- **`MaterialInstanceConstantFactoryNew` 没有 `initial_parent`。** 传它会
  `Failed to find property 'initial_parent'`。要设父材质得先 `create_asset` 建出实例，
  再 `mi.set_editor_property("parent", mat)`。

`set_material_params` 默认 `dry_run=False`（单目标 + 强制回读，风险可控）；
`set_material_params_batch` 默认 `dry_run=True`，因为一次动几十个资产，
先看一眼计划比事后恢复便宜得多。批量版同样是「一个不对，整批不动」：
路径不存在、不是材质实例、参数名对不上——任一条触发就整批拒绝，
不会出现改了一半的情况。改完都不自动存盘。

### `rename_assets`：批量改名，以及它为什么先算一遍再动手

「贴图/大纲批量重命名」是从 2015 年就在论坛上反复出现、到现在还得靠手点的活。
这个工具就是冲它来的：给一批路径 + 一条正则 + 替换串，一次改完。

**正则只作用于资产名，不含目录。** 这样 `pattern: "^T_"` 只改文件名，不会因为目录里
恰好也有 `T_` 就把整条路径搅乱。改完目录不变，只换最后一段。

**默认 `dry_run=True`。** 批量操作的破坏面比单个操作大一个量级，所以默认只返回
`plan` 清单：每一条给出 `source` / `destination` / `old_name` / `new_name`。
调用方看过再决定要不要真跑。

**批次内部查重——这是真机跑出来的 bug。** 第一版只检查「目标在磁盘上是否已存在」，
于是下面这条命令在真机上跑出了半个成功：

```
assets = ["/Game/X/SM_Item_01", "/Game/X/SM_Item_02", "/Game/X/SM_Item_03"]
pattern = "_\\d+$", replacement = ""
```

三个资产都被算成要改成 `SM_Item`——第一个成功、另外两个因为目标已存在而失败，
`renamed_count: 1, failed_count: 2`。这种「成功一半」最难收拾：调用方无法判断
当前到底处于什么状态。更糟的是 `dry_run` 阶段完全看不出来，因为那时磁盘上
`SM_Item` 还不存在，三条计划看上去都合法。

现在改为在**计划阶段**就做批次内查重（`_seen_targets`），撞了就整批拒绝并说明
「与本批次 xxx 撞同一个目标名」，而不是等到执行时才一条条失败。

**没匹配上的资产不算失败。** 它们只是不进 `plan`，计数上单列 `skipped`。
一批里混着符合与不符合命名规则的资产是常态。

**写后回读。** 每一条改完都验 `does_asset_exist(新路径)` 与 `does_asset_exist(旧路径)`，
只有「新路径存在且旧路径消失」才算成功——理由同 `rename_asset`：返回值不可信。

### `screenshot`：让 agent 自己看结果

这是本项目最实用的一件事。没有它，agent 只能靠 `list_actors` 返回值来判断「我改对了」——
但返回值是它自己刚写进去的，等于自问自答。有了截图，它能把「我说改好了」换成「我看了，改好了」。

![the agent took this itself](docs/screenshot.png)

实现上有几个坑值得记：

**为什么不走 `unreal.AutomationLibrary`。** 直觉上 `take_high_res_screenshot()` 是正解，
但它是**自动化测试框架**的一部分：返回一个 `AutomationEditorTask`，必须由测试框架去 tick 才完成。
在 Remote Execution 里调用它，函数立刻返回 `True`、堆里躺着一个永远不完成的 task，
**控制台不报错、磁盘上不出文件**。`HighResShot` 控制台命令同理（非 PIE 的编辑器视口没有
PlayerController 可路由）。这条路我实测证伪过，不要在它上面浪费时间。

**实际用的流程**（纯 Python，不依赖 automation 框架、不依赖 PIE）：

```python
rt = unreal.new_object(unreal.TextureRenderTarget2D)   # transient，不进关卡包
rt.set_editor_property("size_x", 960)
rt.set_editor_property("size_y", 540)
rt.set_editor_property("render_target_format", unreal.TextureRenderTargetFormat.RTF_RGBA8)

loc, rot = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_level_viewport_camera_info()
cap = actors.spawn_actor_from_class(unreal.SceneCapture2D, loc, rot)
try:
    comp = cap.get_editor_property("capture_component2d")
    comp.set_editor_property("texture_target", rt)
    comp.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR)
    comp.capture_scene()
    unreal.RenderingLibrary.export_render_target(world, rt, out_dir, "shot.png")
finally:
    actors.destroy_actor(cap)      # 必须删，否则每截一张图关卡里就多一个垃圾
```

三个关键细节：

1. **`new_object` 造出来的 RenderTarget 是 1×1**，而且没有 `resize_target` / `init_auto_format`。
   只能用 `set_editor_property("size_x"/"size_y")` 设尺寸。
2. **必须 `spawn_actor_from_class` 一个真的 `SceneCapture2D`**。直接 `new_object(SceneCaptureComponent2D)`
   也能建出来，但它没有 `register_component`，`capture_scene()` 不报错、导出的是**纯白图**。
3. **`capture_source` 要选 `SCS_FINAL_COLOR_LDR`**。选 `SCS_SCENE_COLOR_HDR` 拿到的是线性空间原图，
   导出的 PNG 会整体发暗，和人眼在视口里看到的对不上。

`get_level_viewport_camera_info()` 是唯一能拿到「用户正在看的那一屏」的入口；拿不到时
（编辑器窗口没聚焦等）会退回场景包围盒自动取景，不会整个失败。返回值里带 `camera_source`
字段，一眼能看出这次用的是哪种。

**能力的边界**：截的是场景渲染，**不含 Slate UI**（看不到面板、菜单、Content Browser）。
想要带界面的话得走操作系统的窗口截图，那是另一条路。

看画面请自己打开返回的路径——工具**不会**把图像读进上下文。这既是省 token，也是刻意的：
「看图」应该由使用者（人或一个多模态模型）决定，而不是工具偷偷替你做。

### 关于 ToolsetRegistry 的真实情况

网上说的「830 个官方工具」**在默认配置下不成立**。实测（UE 5.8.2 默认配置）：

```
toolset 数 2，工具总数 11
    7  aimodule_toolset.toolsets.behavior_tree.BehaviorTreeTools
    4  ToolsetRegistry.AgentSkillToolset
```

更多 toolset 需要额外启用对应的 **Editor Toolset** 插件才会注册上台。
所以这三个工具的定位是「专用工具做不到时先来这里找找」，不是主力。

它的异步返回形态（已实测）：

```
ToolCallAsyncResultString
  ├── is_complete : bool      # 立即为 True，同步完成，不用轮询
  ├── value       : str
  ├── error       : str
  ├── get_value_as_json_string()
  └── on_completed / broadcast_on_completed_if_complete
```

### 工具层设计

参数校验、结果裁剪（超 6000 字符自动截断并告知模型）、错误回灌都在 `tools.py` 统一处理。
工具报错**不会**中断 agent，而是作为 `role=tool` 消息回灌，让模型自己改参数重试。
`test_tool_error_is_fed_back_and_model_can_recover` 专门覆盖了这条。

---

## 七、验证状态

| 部分 | 状态 |
|---|---|
| 服务发现、连接真实 UE 5.8.2 | 已实测 |
| `get_editor_state` / `list_actors` / `find_assets` / `run_python` / `list_toolsets` | 已对真实编辑器实测 |
| `spawn_actor` — 真实生成 PointLight，关卡 Actor 数 +1 | 已对真实编辑器实测 |
| `set_actor_transform` — 真实把 Actor 移到新坐标 | 已对真实编辑器实测 |
| `screenshot` — 从视口相机拍出 960×540 PNG，临时 Actor 清理干净 | 已对真实编辑器实测 |
| `delete_actors` — 默认 dry_run 只报告、`dry_run:false` 才真删，Actor 数 148→147 | 已对真实编辑器实测 |
| `duplicate_actor` — 复制 DirectionalLight 并按相对位移偏移 300，Actor 数 +1 | 已对真实编辑器实测 |
| `rename_actor` — 改名并回读校验 | 已对真实编辑器实测 |
| `get_actor_props` — 点路径读到 `light_component.intensity = 6.0`，坏路径只进 errors | 已对真实编辑器实测 |
| `set_actor_props` — 写入 3.5 回读 3.5，还原 6.0 回读 6.0 | 已对真实编辑器实测 |
| `save_level` — `save_current_level()` 返回 True | 已对真实编辑器实测 |
| `focus_viewport` / `restore_viewport` — 挪走后精确还原回 `[-200,0,92]` yaw=180 | 已对真实编辑器实测 |
| `find_assets` — 310 条真实资产，带 class 与类型统计 | 已对真实编辑器实测 |
| `get_asset_props` — 按类分派：贴图拿到 128×128 与枚举名，材质拿到 blend/shading model，World 走兜底 | 已对真实编辑器实测 |
| `rename_asset` — 复制→改名→回读磁盘，返回 True 且旧路径已消失 | 已对真实编辑器实测 |
| `rename_assets` — 3 个 `SM_Item_NN` 批量改成 `SM_Item_vNN`，`renamed_count: 3`，回读确认 | 已对真实编辑器实测 |
| `rename_assets` 批次内撞名 — 3 个资产收敛到同一目标名时整批拒绝，一个都没改 | 已对真实编辑器实测 |
| `duplicate_asset` — 把 `/Game/NewMap` 复制到临时目录，原资产不动 | 已对真实编辑器实测 |
| `delete_asset` — dry_run 只报告、`dry_run:false` 真删，目录按目录处理 | 已对真实编辑器实测 |
| `find_asset_referencers` — 有引用时报警、无引用时明确说安全 | 已对真实编辑器实测 |
| `get_toolset_schema` — 拿到工具完整参数定义 | 已对真实编辑器实测 |
| `call_toolset_tool` — 成功调用 ListSkills 并拿到返回值 | 已对真实编辑器实测 |
| 同名 Actor 歧义检测 — 按预期报错且不改动场景 | 已对真实编辑器实测 |
| agent 循环、防死循环、重复调用守卫 | 已实测（9 用例） |
| 工具层 schema / 校验 / 裁剪 / 错误回灌 | 已实测（22 用例） |
| 生成代码的语法 | 已实测（54 个样本全覆盖） |
| 生成代码的**实际执行**（注入假 unreal 真跑一遍） | 已实测（能抓运行时错误，不只是语法错误） |
| 哨兵结果解析（嵌套字典、字符串内花括号、转义引号、粘日志） | 已实测 |
| MCP 服务器（握手 / tools/list / tools/call / isError / 通知不回包 / stdout 纯净） | 已实测（14 用例 + 真子进程验证） |

合计 **145 个测试用例，零第三方依赖**。

### 还剩什么没验

- **多编辑器场景**：同时开两个编辑器时目前取第一个发现的节点，尚未做按项目名筛选。
- **长耗时操作**：大资产导入这类跑几十秒的操作没测过超时边界。
- **截图只截过一个关卡**：不同项目的地形尺度、视口相机可用性没遍历过；
  自动取景的兜底路径在超大场景里可能取到很远的机位。

---

## 八、开发过程中踩过的坑（给后续维护者）

1. **花括号转义灾难**。模板一开始混用 `str.format`，生成的 Python 代码里全是字典字面量
   `{...}`，与 format 占位符语法冲突：一处转义生效、一处没生效，生成的代码变成
   `_result = {{"ok": False}}`（含字典的集合）→ 运行时 `TypeError: unhashable type: 'dict'`，
   而且异常发生在 `try` 之前，**连错误输出都没有**，极难排查。
   现在全部改用 `string.Template` 的 `$占位符`，并且有测试用 `compile()` 钉死。

2. **只测语法不够**。`compile()` 通过的代码可能运行时炸。所以加了
   `tests/fake_unreal.py`（假 unreal 模块）真的 exec 一遍，才拦得住上面那类问题。

3. **Windows 的 UDP ICMP 反射**。给没人监听的端口发 UDP 会收到 ICMP 端口不可达，
   系统把它转成 `WSAECONNRESET(10054)` 报在下一次 `recvfrom` 上，会**直接打断接收循环**
   ——明明编辑器回了包也收不到。必须 `ioctl(SIO_UDP_CONNRESET, 0)` 关掉。

4. **组播探测和单播探测要用不同的 socket**，否则单播产生的 ICMP 会污染组播那条链路。

5. **`json.dumps` 默认 `ensure_ascii=True`**，中文会变成 `\uXXXX`，生成的代码没法读、
   出问题没法看。字符串一律 `ensure_ascii=False`。

6. **别把 `127.0.0.1:6766` 当成 TCP 端口**。它是 UDP 组播接收端口。TCP 命令通道是反过来的，
   端口由客户端自己指定。

7. **`execute_tool` 的 `tool_name` 要传短名，不能带 toolset 前缀**。实测：
   - `("ToolsetRegistry.AgentSkillToolset", "ToolsetRegistry.AgentSkillToolset.ListSkills")` → `error: Unknown tool ...`
   - `("ToolsetRegistry.AgentSkillToolset", "ListSkills")` → 成功

   但 `get_all_toolset_json_schemas()` / `get_toolset_schema()` 里给的是**完整名**，
   所以后端会自动把前缀剥掉，让两种写法都能用。

   附带教训：这个错误**不会抛异常**，而是藏在返回对象的 `error` 属性里
   （`is_complete` 照样是 `True`）。初次探测若只看 `is_complete` 和 `value`，
   会误判为成功，实际调用一直失败。**调异步结果一定要读 `error`。**

8. **同名 Actor 会静默改错对象**。UE 的 `set_actor_label` 不自动去重，
   `spawn_actor` 用同一个 label 生成两次就会有两个同名 Actor（实测真出现了）。
   而按 label 查找取第一个匹配 —— 这会静默改到错的 Actor 上，属于最难排查的错误类型。
   现在 `set_actor_transform` 检测到多个匹配会**直接报错并列出各自位置**，不做猜测。

9. **Windows 中文控制台会让带 ✓ / ✗ 的 `print` 直接崩**。默认代码页 GBK 编不出
   `U+2713` / `U+2717`，`print("连接成功 ✓")` 抛 `UnicodeEncodeError`，
   而且崩的位置往往在「连接已经成功、正要报喜」那一行，看起来像连不上。
   现在所有控制台输出只用 ASCII 标记（`[ok]` / `[x]`），源码里也不再出现这两个字符。

10. **`unreal.AutomationLibrary` 的截图 API 在远程执行里是空头承诺**。
    `take_high_res_screenshot()` 返回真值、返回一个 `AutomationEditorTask`，
    但它要自动化测试框架去 tick 才完成；`HighResShot` 控制台命令也是静默无效。
    两条路都是「不报错、不出文件」，很容易误以为是自己路径写错了。
    截图最终走的是 `SceneCapture2D` + transient RenderTarget（见第六节）。

11. **世界分区关卡的包围盒会把相机甩到荒野上**。`AiNpcGame` 关卡里 Landscape 在
    `-100800 ~ 75600` 这个量级，把它算进场景包围盒后中心点落在 12 万单位外，
    「对准整个场景」的 `focus_viewport` 直接把视口开到一片荒地，
    `screenshot` 的 `scene_bounds` 兜底路径同理。现在两个模板都会先剔掉
    `Landscape` / `SkyAtmosphere` / `ExponentialHeightFog` / `WorldPartitionMiniMap` /
    `SkyLight` 这些跨度等于整个世界的背景类，剔完没有可用对象才退回全集。

12. **「还原视口」不能用「对准整个场景」这个动作**。`focus_viewport` 不带 label 时
    每次都重新算一遍包围盒，把它当还原用会越还原越偏（实测把相机从 `[-200,0,92]`
    甩到了 `[-12600.91, -12600.0, -3264.58]`）。所以单独做了 `restore_viewport`，
    直接设坐标，不做任何推断。

13. **统计要在截断之前做**。`find_assets` 原来在 append 之后立刻 break，
    于是 `total_matched` 变成「给了你几条」，`class_summary` 也退化成「前 N 条的类型分布」。
    模型看到这个数字会以为整个目录就这么多资产。现在先跑完整个循环做统计，
    再按 limit 切返回数组，另给 `returned` 和 `truncated` 两个字段。

14. **`save_current_level()` 有前置条件**。它的 docstring 写着
    "Must already be saved at lease once to have a valid path"——关卡从没手动存过盘时
    它会返回 False。所以 `save_level` 工具在两处都失败时会明确提示「先手动另存为一次」，
    而不是干巴巴报一句失败。

15. **PIE 不适合做成工具**。`editor_request_begin_play()` 是异步的（调用后立刻查
    `is_in_play_in_editor()` 仍是 False），而 PIE 期间资产子系统的 `make_directory` /
    `list_assets` / `load_asset` 全部失效、`get_all_level_actors()` 也拿不到正常结果。
    开着 PIE 的编辑器等于其他工具全废，所以这条线彻底放弃了。

16. **`_ActorSubsystem` 的假实现必须深拷贝**。测试桩原来是 `list(类属性)`，
    只复制了列表、里面还是同一批对象实例；而改名/改属性是就地修改对象，
    于是一个测试把 `Floor` 改名成「地板」之后，后面所有测试都找不到 `Floor` 了。
    必须 `copy.deepcopy`。

17. **`get_editor_property("dimensions")` 在 Texture2D 上不存在**。5.8 实测会抛
    `Failed to find property 'dimensions'`，唯一能拿到尺寸的是
    `blueprint_get_size_x()` / `blueprint_get_size_y()`。同理 `get_size_x` /
    `get_size_y` / `blueprint_get_texture_source` 全都没有。
    所以 `get_asset_props` 现在是**按资产类分派**的：贴图、材质、网格、蓝图各取
    自己那批字段，而不是对任何资产都硬套一张全局字段表——后者在真机上会得到一片
    MISSING，看不出任何有用信息。

18. **`rename_asset` 只接受两个参数**。传第三个会直接
    `TypeError: rename_asset() takes at most 2 arguments (3 given)`。
    另外 `find_asset_data()` 返回的 `asset_class` 对 World 资产是 `None`，
    要判类得读 `asset_class_path.asset_name`。

19. **`delete_asset()` 的返回值不能盲信**。实测出现过返回 `False` 但资产其实
    已经删掉的情况，也出现过同一批里前一个返回 `False`、后一个返回 `True` 但两个都
    真删了。所以 `rename_asset` / `duplicate_asset` 都在写完之后**回读磁盘**
    （`does_asset_exist` 双向校验），而不是拿返回值当结果。

20. **资产路径有两种形态**。`list_assets()` 返回的是带 `.AssetName` 后缀的
    （`/Game/X/Copied.Copied`），而 `AssetData.package_name` 不带后缀
    （`/Game/X/Copied`）。工具对外一律用**不带后缀**的形态，内部比对前先
    `split(".")[0]` 归一化——否则传进去的路径永远匹配不上。

21. **假引擎要照抄真引擎的怪形状，不能照抄「合理形状」**。`tests/fake_unreal.py` 的
    假 Texture2D 原来给了个 `dimensions` 属性（因为听起来合理），于是离线上全过、
    上真机立刻 `Failed to find property 'dimensions'`。桩里现在只有
    `blueprint_get_size_x/y`，并且非 Texture 类调用会 `AttributeError`——
    让模板在离线阶段就暴露对错误 API 的依赖。

22. **批量操作要在「算计划」阶段查重，不能在「执行」阶段查**。`rename_assets` 第一版
    只检查目标是否已在磁盘上存在，于是三条资产收敛到同一个新名字时，
    `dry_run` 显示三条计划都合法、真跑却第一个成功、后两个失败。
    现在批次内的目标名在生成 `plan` 时就互相查重，撞了整批拒绝。

23. **替换串里的 `\1` 在两种语言里含义不同**。调用方从 Python 传
    `replacement="\\1"`（想表达正则反引用）时，如果用普通字符串字面量写
    `"_v\1"`，Python 会先把它当八进制转义变成 `\x01`，UE 侧收到的就不是反引用了。
    要写 `r"_v\1"`。这个坑在真机验证时直接表现为「三个资产撞到同一个目标名」——
    好在查重拦住了，否则会留下一批名字里带控制字符的资产。

24. **材质参数 setter 的返回值不可信**。`set_material_instance_scalar_parameter_value`
    写成功了照样返回 `False`。这不是偶发——实测稳定复现。所以这组工具把返回值
    单独记进 `returned` 字段，成败一律以紧跟其后的回读为准。

25. **写不存在的材质参数名会静默通过**。`set_...(mi, "NoSuchParam", 1.0)` 不报错，
    `get_...(mi, "NoSuchParam")` 返回默认值 `1.0`。「写错名字」和「写成功」
    在返回值上没有区别，只有先枚举参数名才拦得住。这也解释了 `MaterialLibrary` 与
    `MaterialEditingLibrary` 上那些 `get_*_parameter_names` 为什么是必需品——
    5.8 里**只有**它们能枚举参数名（`get_material_instance_scalar_parameter_names`
    不存在）。

26. **`MaterialEditingLibrary` 不是 EditorSubsystem**。它是 BlueprintFunctionLibrary，
    `unreal.get_editor_subsystem(...)` 传它直接
    `TypeError: NativizeClass: Cannot nativize 'MaterialEditingLibrary' as 'Class'
    (allowed Class type: 'EditorSubsystem')`。要直接 `unreal.MaterialEditingLibrary`
    静态调用。

27. **`MaterialInstanceConstantFactoryNew` 没有 `initial_parent` 属性**。传它会
    `Failed to find property 'initial_parent'`。设父材质的正确姿势是
    `create_asset(...)` 建出实例后再 `mi.set_editor_property("parent", mat)`。
    类似的还有 `MaterialInstanceConstant` 没有 `physical_material`（正确名是
    `phys_material`）。

28. **`delete_directory` 只在目录空了才生效**。删探针残留时
    `/Game/__ProbeMI__` 一直报 `delete_directory: False`，因为里头还躺着资产。
    正确顺序是：`list_assets` 逐个 `load_asset` + `delete_loaded_asset`，
    然后才 `EditorAssetLibrary.delete_directory(root)`。
29. **`set_selected_level_actors` 是替换，不是追加**。它的 docstring 写得很清楚：
    *"Clear the current world editor selection and select the provided actors"* —— 先清空、再选中。
    所以「往现有选区上再加一个」不能用它，得逐个 `set_actor_selection_state(actor, True)`。
    我们第一版就是这么错的：`clear=False` 时又调了一次 `set_selected_level_actors`，
    真机上点第二个 Actor 就把第一个丢了。测试桩必须复现「先清空」这个语义，
    否则离线测试和线上行为一致地错。

30. **参数校验要放在「取目标」之前**。`align_actors` 最初先解析 labels / 选区，再校验 `axis`。
    于是传 `axis="w"` 时，报出来的是「对齐至少要 2 个 Actor，当前只有 0 个」—— 一句完全指向
    场景状态的话。调用方（尤其是不看源码的模型）会去查场景里到底有几个 Actor，
    而不是回头改自己的参数。顺序应当是：**先校验参数，再碰世界状态**。

31. **`average` 和 `center` 不是一回事**。三个点 `0 / 90 / 100`：`average` = 63.333…，
    `center` = 50。听上去都是「居中」，但一个是均值、一个是极值中点。两种都要，
    就别用一个名字糊过去；两种都写，测试就得分别断言，否则改坏一个也发现不了。

32. **三位小数不够用**。`align_actors` 的 `target` 一开始 `round(..., 3)`。平均数 63.3333
    被截成 63.333，调用方拿这个值回写时落点和「真正对齐到的位置」差 0.0003。
    在编辑器里看不出来，但如果拿它去算相对位移，误差会累积。改成 `round(..., 6)`。


---

## 九、文件清单

```
ue5-agent/
├── README.md                     本文件
├── LICENSE                       Apache-2.0
├── pyproject.toml                打包 / 入口点（ue5-agent 命令）
├── .env.example                  配置模板
├── .github/workflows/ci.yml      CI：win+linux × py3.9/3.11/3.13
├── docs/screenshot.png           README 配图（agent 自己拍的）
├── run_demo.py                   离线演示入口
├── run_demo_live.py              无 API Key 也能对真引擎演示完整闭环
├── ue5_remote.py                 UE 官方 Remote Execution 客户端（发现 + TCP 命令通道）
├── eval/
│   ├── cases.json                评测用例
│   └── run_eval.py               跑分器 + 自检
├── ue5_agent/
│   ├── config.py                 配置
│   ├── llm.py                    LLM 客户端（零依赖）+ ScriptedLLM（测试用假模型）
│   ├── agent.py                  核心循环 + 守卫 + 轨迹记录
│   ├── tools.py                  31 个工具 + 校验 + 裁剪
│   ├── mcp_server.py             MCP 服务器（stdio），复用同一套工具
│   ├── cli.py                    demo / check / once / chat
│   └── backends/
│       ├── base.py               后端抽象
│       ├── remote_exec.py        真引擎（官方通道）
│       └── mock.py               假引擎（离线测试/演示）
└── tests/
    ├── run_all.py                零依赖测试运行器
    ├── fake_unreal.py            假 unreal 模块，用于离线真跑生成的代码
    ├── test_agent_loop.py        9 用例
    ├── test_tools.py             41 用例
    ├── test_remote_exec_backend.py  81 用例
    └── test_mcp_server.py        14 用例
```

零第三方依赖（连 `requests` 都没用，全程标准库）。装了 pytest 也能直接 `pytest tests/`。

---

## 十、后续可做的事

按性价比排序：

1. **扩充评测集**（30~50 条真实任务 + 期望结果 + 跑分脚本）。
   指标：任务成功率 / token 数 / 端到端耗时。有了它，改 prompt 或加工具后能立刻知道好坏。
2. **多开几个 Editor Toolset 插件**，把 ToolsetRegistry 的工具数拉起来。
3. **接官方 Unreal MCP 做对比**。它和本项目共用同一个 ToolsetRegistry，
   天然适合 A/B 对比：同一批任务两边各跑一遍，比成功率/延迟，能得出「自建路径省掉了
   MCP 协议序列化那一层，延迟低 X%」这类硬结论。
4. **会话复用**。现在每次 `once` 都重新发现+连接。加个常驻服务可以省掉这部分开销。
5. **多编辑器选择**。目前取第一个发现的节点；同时开多个编辑器时需要按项目名筛选
   （pong 的 `data.project_name` 已经有了）。
6. **截图接多模态模型**。现在 `screenshot` 只返回路径，把图喂给 VLM 这一步交给调用方。
   内置一个「截图 → 发给视觉模型 → 回答画面里有什么」的回路，能覆盖更多验证场景。

---

## 十一、与已有方案的位置

UE5 的 AI 工具链这两年冒出来不少，这里说清楚本项目和它们的关系，省得你重复调研：

| 方案 | 通道 | 要装插件吗 | 备注 |
|---|---|---|---|
| Epic 官方 Unreal MCP（UE 5.8 内置） | HTTP + SSE `127.0.0.1:8000/mcp` | 要（勾 `ModelContextProtocol` 插件） | 官方维护，但成熟度还在早期，5.8.x 有已知的崩编辑器 / 静默丢数据问题 |
| 多数社区 MCP（如 `chongdashu/unreal-mcp`、`ChiR24/Unreal_mcp`） | C++ 插件 + Python 桥 | 要编译 | 功能最全，star 最多；代价是每个项目都要装编译好的插件 |
| **本项目** | **Python Remote Execution（UE 内置）** | **不用** | 零侵入：不改 `.uproject`、不放文件、不编译 |

「不用装插件」不等于「更强」——它换来的是**上手成本几乎为零**和**不污染项目**，
代价是没有插件能提供的深度接口（比如直接改蓝图图表的节点连线）。
需要那些能力时 `run_python` 兜底，或者去用插件类方案。

同一通道上曾经有个 `runreal/unreal-mcp`（MIT），2025 年 6 月之后就没再更新，
issue 也没人接。本项目的定位是把这条通道维护下去，并且补上它没有的截图闭环。

