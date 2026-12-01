"""MCP 服务器测试：内存流驱动，不需要 UE、不需要网络。

重点验证两件事：
1. 协议握手和 tools/list、tools/call 的形状符合 MCP 约定
2. stdout 只有 JSON-RPC —— 多一行杂输出就会污染协议流
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ue5_agent.backends.mock import MockBackend  # noqa: E402
from ue5_agent.mcp_server import McpServer, serve  # noqa: E402


def drive(requests: list, backend=None) -> tuple[list[dict], str]:
    """把请求喂给 serve()，返回 (解析后的响应列表, 原始 stdout)。

    关键：把 sys.stdout 也重定向到同一个缓冲区。
    否则被调用代码里的 print() 会跑到控制台，而 serve() 写的是我们传进去的流，
    两者不在一处 —— 那样的"stdout 纯净度"测试是假的，永远会通过。
    """
    backend = backend or MockBackend()
    lines = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in requests)
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        serve(backend=backend, stdin=io.StringIO(lines), stdout=out)
    raw = out.getvalue()
    responses = [json.loads(ln) for ln in raw.splitlines() if ln.strip()]
    return responses, raw


def test_initialize_handshake():
    responses, _ = drive([{
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05",
                   "clientInfo": {"name": "test-client", "version": "1.0"}},
    }])
    assert len(responses) == 1
    result = responses[0]["result"]
    assert result["protocolVersion"] == "2024-11-05"
    assert "tools" in result["capabilities"]
    assert result["serverInfo"]["name"] == "ue5-agent"


def test_server_info_version_matches_the_package_version():
    """serverInfo.version 必须等于 ue5_agent.__version__。

    原来这里是手写的 "0.1.0"，包发到 0.2.0 后客户端在 initialize 里仍看到
    0.1.0。排查线上问题时按版本号找代码会直接找错 —— 版本号只该有一个来源。
    """
    from ue5_agent import __version__

    responses, _ = drive([{
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05"},
    }])
    reported = responses[0]["result"]["serverInfo"]["version"]
    assert reported == __version__, (
        f"serverInfo.version={reported} 与包版本 {__version__} 不一致"
    )


def test_initialize_falls_back_for_unknown_protocol():
    """客户端要一个我们不认识的版本时，回默认版本而不是报错。"""
    responses, _ = drive([{
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2099-01-01"},
    }])
    assert responses[0]["result"]["protocolVersion"] == "2024-11-05"


def test_tools_list_uses_mcp_field_names():
    """MCP 要的是 name / description / inputSchema，
    而我们的工具定义是 OpenAI 格式（name 嵌在 function 里、参数叫 parameters）。
    这个转换必须对，否则客户端列不出工具。"""
    responses, _ = drive([{"jsonrpc": "2.0", "id": 2, "method": "tools/list"}])
    tools = responses[0]["result"]["tools"]
    assert len(tools) == 31, f"应有 31 个工具，实际 {len(tools)}"
    for tool in tools:
        assert set(tool) == {"name", "description", "inputSchema"}, f"字段不对: {set(tool)}"
        assert isinstance(tool["name"], str) and tool["name"]
        assert tool["inputSchema"]["type"] == "object"
        assert "function" not in tool, "不该残留 OpenAI 格式的 function 包裹"


def test_tools_call_success():
    backend = MockBackend()
    responses, _ = drive([{
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "spawn_actor",
                   "arguments": {"class_name": "PointLight",
                                 "location": [1, 2, 3], "label": "McpLamp"}},
    }], backend=backend)

    result = responses[0]["result"]
    assert result.get("isError") is not True
    assert result["content"][0]["type"] == "text"
    assert "McpLamp" in result["content"][0]["text"]
    # 关键：工具真的作用到了后端
    assert "McpLamp" in backend.actor_labels()


def test_tools_call_failure_uses_iserror_not_protocol_error():
    """工具自身失败要走 isError，不能报成 JSON-RPC 错误。

    区别很重要：isError 让模型看到错误文本并自行纠正；
    JSON-RPC 错误会让客户端以为连接坏了，直接中断。
    """
    responses, _ = drive([{
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": "spawn_actor", "arguments": {}},
    }])
    assert "error" not in responses[0], "不该是协议层错误"
    result = responses[0]["result"]
    assert result["isError"] is True
    assert "错误" in result["content"][0]["text"]
    assert "class_name" in result["content"][0]["text"], "错误文本要能让模型自我修正"


def test_unknown_tool_reports_available_ones():
    responses, _ = drive([{
        "jsonrpc": "2.0", "id": 5, "method": "tools/call",
        "params": {"name": "no_such_tool", "arguments": {}},
    }])
    result = responses[0]["result"]
    assert result["isError"] is True
    assert "list_actors" in result["content"][0]["text"]


def test_unknown_method_returns_jsonrpc_error():
    responses, _ = drive([{"jsonrpc": "2.0", "id": 6, "method": "resources/list"}])
    assert responses[0]["error"]["code"] == -32601


def test_notification_gets_no_response():
    """没有 id 的是通知，绝不能回包 —— 回了会打乱客户端的请求配对。"""
    responses, raw = drive([
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 7, "method": "ping"},
    ])
    assert len(responses) == 1
    assert responses[0]["id"] == 7


def test_bad_arguments_type_is_rejected():
    responses, _ = drive([{
        "jsonrpc": "2.0", "id": 8, "method": "tools/call",
        "params": {"name": "list_actors", "arguments": "not-a-dict"},
    }])
    assert responses[0]["result"]["isError"] is True


def test_malformed_line_is_skipped_without_crash():
    backend = MockBackend()
    lines = ('{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n'
             '这不是 JSON\n'
             '{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
    out = io.StringIO()
    with contextlib.redirect_stderr(io.StringIO()):
        serve(backend=backend, stdin=io.StringIO(lines), stdout=out)
    responses = [json.loads(ln) for ln in out.getvalue().splitlines() if ln.strip()]
    assert [r["id"] for r in responses] == [1, 2], "坏行应被跳过，后续请求照常处理"


def test_stdout_contains_only_json():
    """stdout 是协议通道。任何杂输出都会让客户端解析失败。"""
    responses, raw = drive([
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "get_editor_state", "arguments": {}}},
    ])
    assert len(responses) == 3
    for line in raw.splitlines():
        if line.strip():
            json.loads(line)   # 这行只要不是合法 JSON 就会抛


def test_editor_session_logs_to_stderr_not_stdout():
    """EditorSession 的进度日志必须写 stderr。

    这是第一版 MCP server 的真实故障：连接编辑器时会往 stdout 打
    「使用策略…」「已发出 open_connection…」「✓ 编辑器已连入…」等行，
    客户端拿到非 JSON 行就解析失败，直接判定服务器坏掉。

    根因不在 MCP 层 —— 在 ue5_remote.py 这个被 CLI 和 MCP 共用的库里。
    库代码不该往 stdout 写东西：结果走 stdout，诊断走 stderr。
    """
    from ue5_remote import EditorSession

    session = EditorSession(verbose=True)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        session._log("进度信息")

    assert out.getvalue() == "", f"日志不该写 stdout，却写了：{out.getvalue()!r}"
    assert "进度信息" in err.getvalue(), "日志应该出现在 stderr"


def test_editor_session_log_respects_verbose_off():
    from ue5_remote import EditorSession

    session = EditorSession(verbose=False)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        session._log("不该出现")
    assert out.getvalue() == "" and err.getvalue() == ""


def test_server_handle_returns_none_for_notification():
    """直接测 handle()，确认通知分支不产生响应。"""
    server = McpServer(MockBackend())
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert server.handle({"jsonrpc": "2.0", "method": "unknown/notification"}) is None