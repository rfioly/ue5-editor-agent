"""传输层回归测试 —— 抓那类「代码看着对、其实从来没生效过」的问题。

这一组针对的是 `ue5_remote.py` 里那行 `sock.ioctl(0x9800000C, 0)`：

    try:
        sock.ioctl(SIO_UDP_CONNRESET, 0)
    except (OSError, AttributeError, ValueError):
        pass

CPython 的 `socket.ioctl()` 只接受三个控制码（SIO_RCVALL /
SIO_KEEPALIVE_VALS / SIO_LOOPBACK_FAST_PATH），`SIO_UDP_CONNRESET` 会在
里面抛 `ValueError: invalid ioctl command`，被那个 `except ValueError`
吞掉。所以这行从写下那天起就是死代码，而它的注释写着「必须关掉」。

真正让接收循环活下来的是 `collect()` 里的 `except ConnectionResetError:
continue`。这两件事都要测：不能再用错误写法，也不能把兜底删掉。
"""

from __future__ import annotations

import inspect
import json
import socket

import ue5_remote


def _source() -> str:
    return inspect.getsource(ue5_remote)


def test_socket_ioctl_is_no_longer_used_for_this():
    """Regression: socket.ioctl() cannot accept SIO_UDP_CONNRESET."""
    offenders = [
        line.strip()
        for line in _source().splitlines()
        if "ioctl(" in line
        and "SIO_UDP_CONNRESET" in line
        and not line.strip().startswith("#")
    ]
    assert not offenders, (
        "socket.ioctl() 会抛 ValueError: invalid ioctl command，"
        f"这行是死代码，改走 WSAIoctl：{offenders}"
    )


def test_disable_udp_conn_reset_never_raises():
    """它在 Windows 上会真调 WSAIoctl，失败也只吞掉，不影响后续 bind。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        ue5_remote._disable_udp_conn_reset(sock)
    finally:
        sock.close()


def test_collect_still_swallows_connection_reset():
    """真正保住 discovery 的就是这一行，删了它在 Windows 上会一碰就死。"""
    source = _source()
    collect = source[source.index("def collect("):source.index("def local_ipv4_addresses(")]
    assert "ConnectionResetError" in collect, "collect() 丢了 ConnectionResetError 兜底"
    assert "except OSError" in collect or "except OSError," in collect


def test_extract_json_objects_is_immune_to_the_8192_boundary():
    """Epic 自带客户端用 `len(part) < 8192` 判断读完，恰好 8192 会卡死。

    我们按结构解析，所以任何分块方式都必须得到同一条消息。
    """
    frame = json.dumps(
        {"type": "command_result", "result": "None", "output": [{"type": "Info", "output": "x" * 8192}]}
    ).encode("utf-8")
    assert len(frame) > 8192

    for chunk in (1, 7, 4095, 8192, 8193, 200000):
        pending = b""
        found = []
        for i in range(0, len(frame), chunk):
            objects, pending = ue5_remote.extract_json_objects(pending + frame[i:i + chunk])
            found.extend(objects)
        assert len(found) == 1, f"chunk={chunk} 解出 {len(found)} 条"
        assert pending == b"", f"chunk={chunk} 残留 {len(pending)} 字节"
        assert found[0]["output"][0]["output"] == "x" * 8192
