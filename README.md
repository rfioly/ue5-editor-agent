# UE5 编辑器 Agent

用自然语言操作 Unreal Engine 5 编辑器的 AI agent。输入「在场景里加一盏灯，放到 (500,0,300)」
这类指令，agent 会在编辑器里真实执行，而不是给出操作说明。

已在真实 UE 5.8.2 + Windows 上验证，走 Epic 官方内置的 Python Remote Execution 通道 ——
不需要写 C++ 插件，不需要往 UE 项目里放任何文件。

---

## 一、已验证环境

| 项 | 值 |
|---|---|
| 引擎 | UE 5.8.2（正式发布版） |
| 操作系统 | Windows 11 |
| 通信通道 | Python Remote Execution（组播 `239.0.0.1:6766`） |
| 验证状态 | 9 个操作全部对真实编辑器实测通过 |

---

## 二、快速验证

```powershell
# 在项目根目录下执行

python -m ue5_agent.cli check          # 连真实编辑器，打印引擎/项目/关卡信息
python run_demo_live.py                # 无 API Key 也能跑：agent 会真实修改当前关卡
python run_demo_live.py --dry-run      # 只看剧本，不动编辑器
python run_demo.py                     # 纯离线：假引擎 + 假模型，完全不碰 UE
python tests\run_all.py                # 57 个测试用例，零依赖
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
连接成功 ✓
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
│  ├── tools.py    9 个工具     │  ← schema + 参数校验 + 结果裁剪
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

## 六、九个工具

| 工具 | 作用 | 备注 |
|---|---|---|
| `get_editor_state` | 引擎版本、项目名、当前关卡、Actor 总数 | 只读 |
| `list_actors` | 列出关卡 Actor（名称/类名/位置），支持筛选 | 只读。改任何东西前必须先用它拿准确名称 |
| `spawn_actor` | 生成 Actor（类名 + 位置 + 旋转 + 命名） | 写操作，可 Ctrl+Z |
| `set_actor_transform` | 改位置/旋转/缩放 | 写操作 |
| `find_assets` | 在 `/Game` 下搜资产 | 只读。找的是资产不是关卡对象 |
| `run_python` | 编辑器内执行任意 Python | **兜底** |
| `list_toolsets` | 列出 ToolsetRegistry 里注册了哪些能力集合 | 只读 |
| `get_toolset_schema` | 取某个 toolset 的完整参数 schema | 只读 |
| `call_toolset_tool` | 调用 ToolsetRegistry 里的工具 | 写操作视具体工具而定 |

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
| `get_toolset_schema` — 拿到工具完整参数定义 | 已对真实编辑器实测 |
| `call_toolset_tool` — 成功调用 ListSkills 并拿到返回值 | 已对真实编辑器实测 |
| 同名 Actor 歧义检测 — 按预期报错且不改动场景 | 已对真实编辑器实测 |
| agent 循环、防死循环、重复调用守卫 | 已实测（9 用例） |
| 工具层 schema / 校验 / 裁剪 / 错误回灌 | 已实测（13 用例） |
| 生成代码的语法 | 已实测（14 个样本全覆盖） |
| 生成代码的**实际执行**（注入假 unreal 真跑一遍） | 已实测（能抓运行时错误，不只是语法错误） |
| 哨兵结果解析（嵌套字典、字符串内花括号、转义引号、粘日志） | 已实测 |
| MCP 服务器（握手 / tools/list / tools/call / isError / 通知不回包 / stdout 纯净） | 已实测（15 用例 + 真子进程验证） |

合计 **57 个测试用例，零第三方依赖**。

### 还剩什么没验

- **截图能力**：没有做视口截图，所以「改得对不对」目前只能靠数值核对，没法用眼睛确认。
  加一个 `screenshot` 工具会很有用（`unreal.AutomationLibrary.take_high_res_screenshot` 之类）。
- **多编辑器场景**：同时开两个编辑器时目前取第一个发现的节点，尚未做按项目名筛选。
- **长耗时操作**：大资产导入这类跑几十秒的操作没测过超时边界。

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

---

## 九、文件清单

```
ue5-agent/
├── README.md                     本文件
├── .env.example                  配置模板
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
│   ├── tools.py                  9 个工具 + 校验 + 裁剪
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
    ├── test_tools.py             13 用例
    ├── test_remote_exec_backend.py  20 用例
    └── test_mcp_server.py        15 用例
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
