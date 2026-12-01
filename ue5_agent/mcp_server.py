"""
MCP 服务器：把这套 UE5 工具用 Model Context Protocol 暴露出去。

    python -m ue5_agent.mcp_server

挂到任何 MCP 客户端（Claude Code / Cursor / Trae）后，它们就能直接操作 UE5 编辑器。

【设计原则：MCP 这层只做协议胶水】
工具定义、参数校验、错误回灌、结果裁剪全部复用 tools.py，一行都不重写。
所以这里没有第二个工具列表需要维护——加工具只改 tools.py 一处。

【stdio 传输的两个硬性要求】
1. stdout 只能输出 JSON-RPC 消息。任何多余的 print 都会污染协议流，
   客户端会直接报解析错误。所以日志一律走 stderr。
2. 消息按行分隔（newline-delimited JSON），一行一条完整消息。

【协议版本】
客户端在 initialize 里带自己支持的版本。我们回它所请求的版本（如果认识），
否则回默认值。这样不同版本的客户端都能连上。
"""

from __future__ import annotations

import json
import sys
from typing import Any

from .agent import Agent
from .backends import make_backend
from .config import Config
from .tools import build_tools, execute_tool, tool_schemas

SERVER_NAME = "ue5-agent"
# 从包的 __version__ 取，不再手写。原来这里硬编码 "0.1.0"，0.2.0 发布后
# 客户端在 initialize 里看到的仍是 0.1.0 —— 排查线上问题时按版本号找对应
# 代码会直接找错。版本号只该有一个来源。
try:
    from . import __version__ as SERVER_VERSION
except ImportError:  # pragma: no cover
    SERVER_VERSION = "0.0.0"
DEFAULT_PROTOCOL = "2024-11-05"
SUPPORTED_PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18"}


def _log(message: str) -> None:
    """日志只能走 stderr —— stdout 是协议通道。"""
    print(f"[ue5-agent-mcp] {message}", file=sys.stderr, flush=True)


class McpServer:
    """极简 MCP server：只实现 tools 能力，够挂 UE5 工具用。"""

    def __init__(self, backend):
        self.backend = backend
        self.tools = build_tools(backend)

    # -- 协议方法 --------------------------------------------------------
    def handle(self, request: dict) -> dict | None:
        """处理一条 JSON-RPC 请求。返回 None 表示这是通知，不需要回复。"""
        method = request.get("method")
        request_id = request.get("id")
        params = request.get("params") or {}

        # 通知（没有 id）不需要回复
        is_notification = "id" not in request

        if method == "initialize":
            result = self._initialize(params)
        elif method == "notifications/initialized":
            return None
        elif method == "tools/list":
            result = self._tools_list()
        elif method == "tools/call":
            result = self._tools_call(params)
        elif method == "ping":
            result = {}
        elif is_notification:
            return None
        else:
            _log(f"收到未实现的方法：{method}（客户端可能在做能力探测，这是正常的）")
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32601, "message": f"未实现的方法：{method}"},
            }

        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _initialize(self, params: dict) -> dict:
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
        client = (params.get("clientInfo") or {}).get("name", "?")
        _log(f"客户端 {client} 请求协议 {requested} → 使用 {version}")
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        }

    def _tools_list(self) -> dict:
        """直接复用 OpenAI 格式的 schema，转成 MCP 的字段名即可。

        OpenAI: {type:"function", function:{name, description, parameters}}
        MCP:    {name, description, inputSchema}
        """
        tools = []
        for schema in tool_schemas(self.tools):
            fn = schema["function"]
            tools.append({
                "name": fn["name"],
                "description": fn["description"],
                "inputSchema": fn["parameters"],
            })
        return {"tools": tools}

    def _tools_call(self, params: dict) -> dict:
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return self._text_result("错误：arguments 必须是对象", is_error=True)

        ok, text = execute_tool(self.tools, name, arguments)
        _log(f"tools/call {name} -> {'ok' if ok else 'error'}")
        return self._text_result(text, is_error=not ok)

    @staticmethod
    def _text_result(text: str, is_error: bool = False) -> dict:
        result = {"content": [{"type": "text", "text": text}]}
        if is_error:
            # MCP 约定：工具自身执行失败不算协议层错误，用 isError 标记，
            # 让模型看到错误文本并自行纠正，而不是让客户端以为是连接故障。
            result["isError"] = True
        return result


def serve(backend=None, stdin=None, stdout=None, config: Config | None = None) -> int:
    """跑 stdio 主循环。传 stdin/stdout 便于测试时替换成内存流。"""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    if backend is None:
        backend = make_backend(config or Config.from_env())

    server = McpServer(backend)
    _log(f"启动，后端 {backend.name}，工具 {len(server.tools)} 个")

    for raw in stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            _log(f"收到非法 JSON，已跳过：{exc}")
            continue

        try:
            response = server.handle(request)
        except Exception as exc:  # noqa: BLE001 - 任何异常都要回成 JSON-RPC 错误，不能崩
            _log(f"处理 {request.get('method')} 时异常：{type(exc).__name__}: {exc}")
            response = {
                "jsonrpc": "2.0",
                "id": request.get("id"),
                "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"},
            }

        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()

    _log("stdin 关闭，退出")
    if hasattr(backend, "close"):
        backend.close()
    return 0


def main() -> int:
    return serve()


if __name__ == "__main__":
    sys.exit(main())