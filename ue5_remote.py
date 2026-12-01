"""
UE5 Python Remote Execution 客户端（跑在 UE 之外）
====================================================================
前提：UE 编辑器里 项目设置 → 插件 → Python 已勾
      Enable Remote Execution? + Develop Mode，并重启过。

------------------------------------------------------------------
协议（直接摘自 UE 5.8 源码 PythonScriptRemoteExecution.cpp 的注释，
      不再靠猜。源码路径：
      Engine/Plugins/Experimental/PythonScriptPlugin/Source/
      PythonScriptPlugin/Private/PythonScriptRemoteExecution.cpp）

消息是 UTF-8 编码的 JSON 对象：
    {
        "version": 1,        // 必需，必须等于 1
        "magic":   "ue_py",  // 必需
        "type":    "...",    // 必需
        "source":  "...",    // 必需，发送方节点唯一标识（通常是 GUID）
        "dest":    "...",    // 可选，指定接收方节点；留空则所有节点都会处理
        "data":    ...       // 可选，各消息类型自己的负载
    }

消息类型：
    "ping"             (UDP) 服务发现请求
    "pong"             (UDP) 服务发现应答
        data: { user, machine, engine_version, engine_root,
                project_root, project_name }
    "open_connection"  (UDP) 要求某节点去连接 TCP 命令服务器
        dest: 要发起连接的节点
        data: { command_ip, command_port }
    "close_connection" (UDP) 要求关闭已有 TCP 命令连接
    "command"          (TCP) 执行远程 Python
        dest: 要执行命令的节点
        data: { command, unattended(bool), exec_mode(str) }
              exec_mode 取值见 EPythonCommandExecutionMode：
              "ExecuteFile" / "ExecuteStatement" / "EvaluateStatement"
    "command_result"   (TCP) 执行结果
        data: { success(bool), command, result,
                output: [ { type: "Info"|"Warning"|"Error", output } ] }

【最容易搞反的一点】
TCP 方向是"反向"的：不是我去连编辑器，而是
    ① 我先在本机监听一个 TCP 端口（我是服务端）
    ② 通过 UDP 发 open_connection 告诉编辑器"来连我，地址是 x:y"
    ③ 编辑器作为 TCP 客户端 Connect 过来（源码里就是
       CommandChannelSocket->Connect(*CommandEndpoint.ToInternetAddr())）
    ④ 连上后我发 "command"，它回 "command_result"

【为什么 ping 会收不到 pong】
编辑器建组播 socket 时，
    .BoundToAddress(MulticastBindAddress)
    .JoinedToGroup(MulticastGroupEndpoint.Address, MulticastBindAddress)
    .WithMulticastInterface(MulticastBindAddress)
同一个 BindAddress 被当成绑定地址、入组网卡、出口网卡三用。
5.8 的默认值是 127.0.0.1，于是它只在【回环网卡】上加入了组播组，
我如果从真实网卡发组播，它永远收不到。
解决办法有两个：
  A. 把出站组播网卡也设成回环（本脚本的默认策略，无需改配置）
  B. 让用户把 Multicast Bind Address 改成 0.0.0.0（需重启编辑器）
------------------------------------------------------------------

用法：
    python ue5_remote.py                   发现编辑器
    python ue5_remote.py --raw             打印完整应答 JSON
    python ue5_remote.py --port 6776       指定本机 TCP 命令端口
"""

from __future__ import annotations

import argparse
import json
import socket
import struct
import sys
import time
import uuid

MAGIC = "ue_py"
VERSION = 1
MULTICAST_GROUP = "239.0.0.1"
MULTICAST_PORT = 6766

# 0x9800000C = SIO_UDP_CONNRESET。这里只作为"意图"留存，真正的关闭逻辑见
# _disable_udp_conn_reset()——socket.ioctl() 根本用不了这个常量。
SIO_UDP_CONNRESET = 0x9800000C


def _disable_udp_conn_reset(sock):
    """让 Windows 不要在这个 UDP socket 上报 ICMP 端口不可达。

    最直觉的写法是错的：CPython 的 socket.ioctl() 只接受三个控制码
    （SIO_RCVALL / SIO_KEEPALIVE_VALS / SIO_LOOPBACK_FAST_PATH），
    SIO_UDP_CONNRESET 不在其中，会抛 ValueError: invalid ioctl command——
    而外面顺手写的 except OSError 连这个都接不住。

    所以直接调 WSAIoctl。失败了也无所谓：接收循环本来就把
    ConnectionResetError 当作"这一轮还没有数据"，这也正是它唯一的作用。
    """
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return
    try:
        ws2 = ctypes.WinDLL("ws2_32", use_last_error=True)
        ws2.WSAIoctl.argtypes = [
            ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p, ctypes.c_void_p,
        ]
        ws2.WSAIoctl.restype = ctypes.c_int
        disabled = wintypes.BOOL(False)
        returned = wintypes.DWORD(0)
        ws2.WSAIoctl(
            ctypes.c_void_p(int(sock.fileno())), SIO_UDP_CONNRESET,
            ctypes.byref(disabled), ctypes.sizeof(disabled),
            None, 0, ctypes.byref(returned), None, None,
        )
    except Exception:
        pass


def make_source_id() -> str:
    """本节点的唯一标识。协议说"通常是 GUID"，所以用 GUID 最保险。"""
    return str(uuid.uuid4()).upper()


def ping_payload(source: str) -> bytes:
    return json.dumps(
        {"version": VERSION, "magic": MAGIC, "type": "ping", "source": source},
        separators=(",", ":"),
    ).encode("utf-8")


def open_connection_payload(source: str, dest: str, command_ip: str, command_port: int) -> bytes:
    return json.dumps(
        {
            "version": VERSION,
            "magic": MAGIC,
            "type": "open_connection",
            "source": source,
            "dest": dest,
            "data": {"command_ip": command_ip, "command_port": command_port},
        },
        separators=(",", ":"),
    ).encode("utf-8")


def command_payload(source: str, dest: str, command: str,
                    exec_mode: str = "ExecuteFile", unattended: bool = True) -> bytes:
    return json.dumps(
        {
            "version": VERSION,
            "magic": MAGIC,
            "type": "command",
            "source": source,
            "dest": dest,
            "data": {"command": command, "unattended": unattended, "exec_mode": exec_mode},
        },
        separators=(",", ":"),
    ).encode("utf-8")


# ---------------------------------------------------------------------------
# UDP：发现
# ---------------------------------------------------------------------------
def make_multicast_socket(bind_addr: str, iface: str | None, group: str, port: int) -> socket.socket:
    """建一个能收发组播的 UDP socket。

    三个必须做对的地方：
    1. 必须【绑定到组播端口】(6766)。组播投递是按「组地址 + 端口」匹配的，
       绑到随机端口就永远收不到 pong。多个进程绑同一个组播端口是正常的，
       设了 SO_REUSEADDR 后组播包会同时投递给所有成员。
    2. 必须【调用 IP_ADD_MEMBERSHIP 加入组】。因为 UE 的 pong 是发回组播组的
       （源码：BroadcastPongMessage -> BroadcastMessage -> SendTo(BroadcastGroupAddr)），
       不是单播回请求方。不入组就收不到任何东西。
    3. 入组网卡要和编辑器发 pong 的出口网卡一致。编辑器用 MulticastBindAddress
       同时当绑定地址/入组网卡/出口网卡三用，默认 127.0.0.1 时它只走回环。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    _disable_udp_conn_reset(sock)

    sock.bind((bind_addr, port))

    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
    except OSError:
        pass

    # 入组：imr_multiaddr + imr_interface
    mreq_iface = iface or "0.0.0.0"
    try:
        mreq = struct.pack("4s4s", socket.inet_aton(group), socket.inet_aton(mreq_iface))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
    except OSError as exc:
        print(f"    加入组播组失败（网卡 {mreq_iface}）: {exc}")

    if iface:
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(iface))
        except OSError as exc:
            print(f"    设置组播出口网卡 {iface} 失败: {exc}")

    return sock


def collect(sock: socket.socket, targets: list[tuple[str, int]], duration: float,
            label: str = "") -> list[dict]:
    source = make_source_id()
    payload = ping_payload(source)
    for host, port in targets:
        try:
            sock.sendto(payload, (host, port))
        except OSError as exc:
            print(f"    发送到 {host}:{port} 失败: {exc}")

    replies: list[dict] = []
    seen = set()
    deadline = time.time() + duration
    while time.time() < deadline:
        sock.settimeout(max(0.05, deadline - time.time()))
        try:
            data, addr = sock.recvfrom(65535)
        except socket.timeout:
            break
        except ConnectionResetError:
            continue          # 无关端口回过来的 ICMP，继续等
        except OSError:
            continue
        key = (addr, data)
        if key in seen:
            continue
        seen.add(key)
        entry = {"from": f"{addr[0]}:{addr[1]}", "raw": data.decode("utf-8", "replace")}
        try:
            entry["parsed"] = json.loads(entry["raw"])
        except json.JSONDecodeError:
            entry["parsed"] = None
        # 过滤掉自己被组播回环弹回来的 ping
        parsed = entry["parsed"]
        if isinstance(parsed, dict) and parsed.get("type") == "ping":
            continue
        replies.append(entry)
    return replies


def local_ipv4_addresses() -> list[str]:
    """列出本机所有 IPv4 地址，用来逐个尝试入组网卡（虚拟网卡多的时候很有用）。"""
    addresses = []
    try:
        _host, _aliases, ips = socket.gethostbyname_ex(socket.gethostname())
        addresses.extend(ips)
    except OSError:
        pass
    return [ip for ip in dict.fromkeys(addresses) if ip and not ip.startswith("169.254.")]


def build_strategies() -> list[tuple[str, str | None, str]]:
    """(绑定地址, 入组网卡, 说明)。回环优先——因为 5.8 默认把编辑器绑在回环上。"""
    strategies: list[tuple[str, str | None, str]] = [
        ("0.0.0.0", "127.0.0.1", "全绑定 + 回环入组（对应 5.8 默认 BindAddress=127.0.0.1）"),
        ("127.0.0.1", "127.0.0.1", "回环绑定 + 回环入组"),
        ("0.0.0.0", None, "全绑定 + 系统默认入组（BindAddress=0.0.0.0 时的正常情况）"),
    ]
    for ip in local_ipv4_addresses():
        strategies.append(("0.0.0.0", ip, f"全绑定 + 网卡 {ip} 入组"))
    return strategies


def discover(group: str = MULTICAST_GROUP, port: int = MULTICAST_PORT,
             timeout: float = 3.0, verbose: bool = False) -> list[dict]:
    print("=" * 70)
    print("UE5 Python Remote Execution 发现")
    print(f"组播组: {group}:{port}")
    print("=" * 70)

    replies: list[dict] = []
    for bind_addr, iface, desc in build_strategies():
        print(f"\n[策略] {desc}")
        print(f"   绑定 {bind_addr}:{port}，入组网卡 {iface or '默认'}")
        try:
            sock = make_multicast_socket(bind_addr, iface, group, port)
        except OSError as exc:
            print(f"   建 socket 失败: {exc}")
            continue
        try:
            round_replies = collect(sock, [(group, port)], timeout)
        finally:
            sock.close()
        if round_replies:
            print(f"   [ok] 收到 {len(round_replies)} 个应答")
            replies = round_replies
            break
        print("   无应答")

    print()
    if not replies:
        print("没有收到任何应答 [x]")
        print()
        print("按顺序排查：")
        print("  1. 编辑器在跑吗？")
        print("  2. 项目设置 → 插件 → Python → Enable Remote Execution? 勾了吗，勾完重启了吗")
        print("  3. 【最有效】把 Multicast Bind Address 改成 0.0.0.0，重启编辑器。")
        print("     原因：UE 源码里同一个 BindAddress 被当成绑定地址、入组网卡、")
        print("     出口网卡三用。默认 127.0.0.1 时它只在回环上入组、只从回环发包，")
        print("     外部工具在多数情况下对不上。")
        print("  4. 确认 Multicast Group Endpoint 是 239.0.0.1:6766")
        print("  5. 关掉 VPN / 虚拟机虚拟网卡，它们会抢走组播")
        return []

    print(f"发现 {len(replies)} 个应答 [ok]")
    for index, reply in enumerate(replies, 1):
        print()
        print(f"--- 应答 {index}  来自 {reply['from']} ---")
        parsed = reply["parsed"]
        if parsed is None:
            print(f"  (不是合法 JSON) {reply['raw'][:500]}")
            continue
        print(f"  type   : {parsed.get('type')}")
        print(f"  source : {parsed.get('source')}   <- 这个值后续当 dest 用")
        data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
        for key in ("project_name", "engine_version", "engine_root", "project_root",
                    "machine", "user"):
            if key in data:
                print(f"  {key:<15} = {data[key]}")
        if verbose:
            print("  完整 JSON:")
            print(json.dumps(parsed, ensure_ascii=False, indent=4))

    print()
    print("=" * 70)
    print("下一步：拿上面的 source 当 dest，走 open_connection 让编辑器连回本机 TCP 端口。")
    print("=" * 70)
    return replies


# ---------------------------------------------------------------------------
# TCP：命令通道
#
# 方向是"反向"的：编辑器是 TCP 客户端，我们才是服务端。
#   ① 本机监听一个 TCP 端口
#   ② UDP 发 open_connection 告诉编辑器"来连我，地址是 x:y"
#   ③ 编辑器 Connect 过来（源码：CommandChannelSocket->Connect(...)）
#   ④ 连上后我们发 "command"，它回 "command_result"
#
# 封包没有长度前缀也没有终止符，就是裸 JSON 一次一个（源码里 Send 的就是
# FCStringAnsi::Strlen 长度的 JSON 字节）。所以收消息时靠花括号配平来切分，
# 因为 TCP 会粘包/拆包。
# ---------------------------------------------------------------------------

class EditorNode:
    """一个已发现的编辑器节点。"""

    def __init__(self, node_id: str, data: dict):
        self.node_id = node_id
        self.data = data or {}

    @property
    def project_name(self) -> str:
        return self.data.get("project_name", "?")

    def __str__(self) -> str:
        return f"{self.project_name} ({self.node_id})"


def find_editor(group: str = MULTICAST_GROUP, port: int = MULTICAST_PORT,
                timeout: float = 3.0) -> EditorNode | None:
    """发现第一个可用的编辑器节点。"""
    for bind_addr, iface, _desc in build_strategies():
        try:
            sock = make_multicast_socket(bind_addr, iface, group, port)
        except OSError:
            continue
        try:
            replies = collect(sock, [(group, port)], timeout)
        finally:
            sock.close()
        for reply in replies:
            parsed = reply.get("parsed") or {}
            if parsed.get("type") == "pong" and parsed.get("source"):
                return EditorNode(parsed["source"], parsed.get("data") or {})
    return None


def extract_json_objects(buffer: bytes) -> tuple[list[dict], bytes]:
    """从字节流里切出完整的 JSON 对象，返回 (对象列表, 剩余未完整的字节)。

    不用分隔符，直接数花括号。要跳过字符串内部的括号和转义字符，
    否则 JSON 里出现 '{' 的字符串值就会算错。
    """
    objects: list[dict] = []
    text = buffer.decode("utf-8", "replace")
    depth = 0
    in_string = False
    escaped = False
    start = -1

    consumed = 0
    for index, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            if depth == 0:
                start = index
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    chunk = text[start:index + 1]
                    try:
                        objects.append(json.loads(chunk))
                    except json.JSONDecodeError:
                        pass
                    consumed = index + 1
                    start = -1

    remainder = text[consumed:].encode("utf-8") if consumed else buffer
    return objects, remainder


class EditorSession:
    """一次完整的远程执行会话：发现 → 让编辑器连回来 → 发命令 → 收结果。"""

    def __init__(self, group: str = MULTICAST_GROUP, port: int = MULTICAST_PORT,
                 command_ip: str = "127.0.0.1", timeout: float = 3.0,
                 verbose: bool = True):
        self.group = group
        self.multicast_port = port
        self.command_ip = command_ip
        self.timeout = timeout
        self.verbose = verbose

        self.source = make_source_id()
        self.node: EditorNode | None = None
        self.udp: socket.socket | None = None
        self.server: socket.socket | None = None
        self.conn: socket.socket | None = None
        self.command_port: int | None = None
        self._rx_buffer = b""

    # -- 生命周期 --------------------------------------------------------
    def __enter__(self) -> "EditorSession":
        self.connect()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _log(self, text: str) -> None:
        """进度日志一律走 stderr。

        这个模块同时被 CLI 和 MCP server 使用。MCP 的 stdout 是协议通道，
        混进一行日志客户端就会解析失败、判定服务器坏掉。库代码不该往 stdout 写东西
        —— 结果走 stdout，诊断走 stderr。
        """
        if self.verbose:
            print(text, file=sys.stderr, flush=True)

    def connect(self) -> EditorNode:
        """发现编辑器、起 TCP 服务端、发出 open_connection、等它连进来。"""
        # 1) UDP：既要能发 open_connection，也要能继续收组播
        last_error = None
        for bind_addr, iface, desc in build_strategies():
            try:
                sock = make_multicast_socket(bind_addr, iface, self.group, self.multicast_port)
            except OSError as exc:
                last_error = exc
                continue
            try:
                replies = collect(sock, [(self.group, self.multicast_port)], self.timeout)
            except OSError as exc:
                last_error = exc
                sock.close()
                continue
            node = None
            for reply in replies:
                parsed = reply.get("parsed") or {}
                if parsed.get("type") == "pong" and parsed.get("source"):
                    node = EditorNode(parsed["source"], parsed.get("data") or {})
                    break
            if node:
                self.udp = sock
                self.node = node
                self._log(f"  使用策略：{desc}")
                break
            sock.close()
        if self.node is None or self.udp is None:
            raise RuntimeError(f"没发现正在运行的 UE 编辑器（{last_error or '无应答'}）")

        self._log(f"  发现编辑器：{self.node}")

        # 2) TCP 服务端：端口交给系统分配，避免和其他工具撞车
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind((self.command_ip, 0))
        self.server.listen(1)
        self.command_port = self.server.getsockname()[1]
        self.server.settimeout(15.0)
        self._log(f"  本机 TCP 服务端：{self.command_ip}:{self.command_port}")

        # 3) 通过 UDP 请编辑器连回来
        payload = open_connection_payload(self.source, self.node.node_id,
                                          self.command_ip, self.command_port)
        self.udp.sendto(payload, (self.group, self.multicast_port))
        self._log("  已发出 open_connection，等待编辑器连入 ...")

        try:
            self.conn, addr = self.server.accept()
        except socket.timeout as exc:
            raise RuntimeError(
                "等待编辑器连入超时。可能原因：编辑器正在弹模态对话框、"
                "或 open_connection 没送到（检查组播配置）。"
            ) from exc
        self.conn.settimeout(120.0)
        self._log(f"  [ok] 编辑器已连入，来自 {addr[0]}:{addr[1]}")
        return self.node

    def close(self) -> None:
        for sock in (self.conn, self.server, self.udp):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        self.conn = self.server = self.udp = None

    # -- 执行 -----------------------------------------------------------
    def run(self, code: str, exec_mode: str = "ExecuteFile",
            timeout: float = 120.0) -> dict:
        """发一条 command，返回 command_result 的 data。"""
        if self.conn is None:
            raise RuntimeError("尚未连接，请先 connect()")

        payload = command_payload(self.source, self.node.node_id, code, exec_mode)
        self.conn.sendall(payload)

        deadline = time.time() + timeout
        while time.time() < deadline:
            self.conn.settimeout(max(0.1, deadline - time.time()))
            try:
                chunk = self.conn.recv(65536)
            except socket.timeout:
                break
            except OSError as exc:
                raise RuntimeError(f"读取命令结果失败: {exc}") from exc
            if not chunk:
                raise RuntimeError("编辑器关闭了连接")
            self._rx_buffer += chunk
            messages, self._rx_buffer = extract_json_objects(self._rx_buffer)
            for message in messages:
                if message.get("type") == "command_result":
                    return message.get("data") or {}
        raise RuntimeError(f"等待 command_result 超时（{timeout}s）")


def format_result(data: dict) -> str:
    """把 command_result 的 data 整理成人看的文本。"""
    lines = []
    lines.append(f"success : {data.get('success')}")
    result = data.get("result")
    if result:
        lines.append(f"result  : {result}")
    output = data.get("output") or []
    if output:
        lines.append("output  :")
        for entry in output:
            lines.append(f"  [{entry.get('type')}] {entry.get('output')}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ue5_remote",
        description="与正在运行的 UE5 编辑器通信（Python Remote Execution）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_find = sub.add_parser("discover", help="只做服务发现，打印编辑器信息")
    p_find.add_argument("--raw", action="store_true")

    p_exec = sub.add_parser("exec", help="在编辑器里执行 Python 代码")
    p_exec.add_argument("code", nargs="?", help="要执行的 Python 代码")
    p_exec.add_argument("--file", help="从文件读取代码")
    p_exec.add_argument("--mode", default="ExecuteFile",
                        choices=["ExecuteFile", "ExecuteStatement", "EvaluateStatement"])
    p_exec.add_argument("--timeout", type=float, default=120.0)

    for sub_parser in (p_find, p_exec):
        sub_parser.add_argument("--group", default=MULTICAST_GROUP)
        sub_parser.add_argument("--port", type=int, default=MULTICAST_PORT)

    args = parser.parse_args(argv)
    # 无子命令时默认走 discover，方便直接跑
    if not args.command:
        args.command = "discover"
        args.raw = False
        args.group = MULTICAST_GROUP
        args.port = MULTICAST_PORT

    if args.command == "discover":
        replies = discover(args.group, args.port, 3.0, getattr(args, "raw", False))
        return 0 if replies else 1

    # exec
    code = args.code
    if args.file:
        with open(args.file, "r", encoding="utf-8") as handle:
            code = handle.read()
    if not code:
        print("要执行的代码为空。用法：python ue5_remote.py exec \"print('hi')\"")
        return 2

    with EditorSession(args.group, args.port, verbose=True) as session:
        data = session.run(code, args.mode, args.timeout)
        print()
        print("=" * 70)
        print(format_result(data))
        print("=" * 70)
        return 0 if data.get("success") else 1


if __name__ == "__main__":
    sys.exit(main())