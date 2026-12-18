"""McpBackend 单元测试：用 mock store / session 验证工具分发与连接复用。"""
import sys
from types import SimpleNamespace

import myaishell.ui_session as ui_session
from myaishell.mcp_backend import McpBackend


class FakeSession:
    """与真实 SSHSession / WindowsSession 一致：alive 是布尔属性，不是方法。"""

    def __init__(self):
        self._alive = True

    @property
    def alive(self):
        return self._alive

    def run(self, cmd, timeout=60.0, on_chunk=None, recover=True):
        return 0, f"out:{cmd}", "/root"

    def close(self):
        self._alive = False


class FakeStore:
    def __init__(self):
        self._data = {"servers": [
            {"id": "s1", "name": "web1", "host": "1.2.3.4", "system": "linux",
             "port": 22, "username": "root", "password": "pw", "group": "默认", "note": ""},
        ]}

    def servers(self):
        return list(self._data["servers"])

    def get(self, sid):
        for s in self._data["servers"]:
            if s["id"] == sid:
                return dict(s)
        return None

    @property
    def data(self):
        return self._data


def main():
    fake_sess = FakeSession()
    orig = ui_session.open_connection
    connect_calls = [0]

    def fake_open(*a, **k):
        connect_calls[0] += 1
        return fake_sess, "connected", None

    ui_session.open_connection = fake_open

    store = FakeStore()
    backend = McpBackend(store, lambda: {})

    text, err = backend.dispatch("list_servers", {})
    assert not err and "web1" in text, text
    print("list_servers OK")

    text, err = backend.dispatch("get_server", {"ref": "s1"})
    assert not err and "web1" in text and "pw" not in text, text
    print("get_server OK (no password leaked)")

    text, err = backend.dispatch("connect_server", {"ref": "web1"})
    assert not err and "已连接" in text, text
    assert backend._sessions.get("s1") is fake_sess
    print("connect_server OK")

    text, err = backend.dispatch("send_command", {"ref": "web1", "command": "ls -la"})
    assert not err and "out:ls -la" in text and "退出码：0" in text, text
    print("send_command OK ->", text.replace(chr(10), " | "))

    text, err = backend.dispatch("send_command", {"ref": "s1", "command": "uptime"})
    assert not err and "out:uptime" in text
    print("send_command reuse session OK")

    # 回归：同一服务器连续两次 send_command 必须复用缓存会话。
    # 修复前第二次会调用 sess.alive()，而真实 SSHSession.alive 是 @property，
    # 导致 'bool' object is not callable。
    assert connect_calls[0] == 1, connect_calls
    assert fake_sess.alive is True
    print("no reconnect on repeated send_command OK")

    text, err = backend.dispatch("disconnect_server", {"ref": "s1"})
    assert not err and "已断开" in text, text
    assert fake_sess.alive is False
    print("disconnect_server OK")

    # 断开后再次发命令应能自动重连（缓存为空，走首次连接路径）
    text, err = backend.dispatch("send_command", {"ref": "s1", "command": "df -h"})
    assert not err and "out:df -h" in text, text
    assert connect_calls[0] == 2, connect_calls
    print("reconnect after disconnect OK")

    # 缓存会话已失效（alive 为 False）时应自动重建，验证 alive 属性语义
    fake_sess._alive = False
    text, err = backend.dispatch("send_command", {"ref": "s1", "command": "whoami"})
    assert not err and "out:whoami" in text, text
    assert connect_calls[0] == 3, connect_calls
    print("dead session rebuilt OK")

    # 未知工具
    text, err = backend.dispatch("nope", {})
    assert err
    print("unknown tool error OK")

    ui_session.open_connection = orig
    print("ALL OK")


if __name__ == "__main__":
    main()
