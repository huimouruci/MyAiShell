"""集成测试：真实 HTTP MCP 服务 + 真实 McpBackend + mock 连接。"""
import json
import urllib.error
import urllib.request

import myaishell.ui_session as ui_session
from myaishell.mcp_backend import McpBackend
from myaishell.mcp_server import McpServer


class FakeSession:
    """与真实 SSHSession 一致：alive 是布尔属性。"""

    def __init__(self):
        self._alive = True

    @property
    def alive(self):
        return self._alive

    def run(self, cmd, timeout=60.0, on_chunk=None, recover=True):
        return 0, f"ran:{cmd}", "/root"

    def close(self):
        self._alive = False


class FakeStore:
    def __init__(self):
        self._data = {"mcp": {}, "servers": [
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
    fake = FakeSession()
    orig = ui_session.open_connection
    ui_session.open_connection = lambda *a, **k: (fake, "connected", None)

    store = FakeStore()
    backend = McpBackend(store, lambda: {})
    srv = McpServer(backend, "127.0.0.1", 19001, token="t")
    srv.start()
    base = srv.url

    def post(payload, headers=None, want_err=False):
        data = json.dumps(payload).encode()
        req = urllib.request.Request(base, data, headers or {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, dict(r.headers), r.read().decode()
        except urllib.error.HTTPError as e:
            if want_err:
                return e.code, dict(e.headers), e.read().decode()
            raise

    # 无 token -> 401
    st, _, _ = post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}, want_err=True)
    assert st == 401, st

    H = {"Content-Type": "application/json", "Authorization": "Bearer t"}
    _, hdrs, body = post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                                     "clientInfo": {"name": "x", "version": "1"}}}, H)
    assert json.loads(body)["result"]["serverInfo"]["name"] == "MyAIShell MCP"
    sid = hdrs.get("Mcp-Session-Id")
    assert sid
    H["Mcp-Session-Id"] = sid   # 会话校验：后续请求须携带会话 ID

    post({"jsonrpc": "2.0", "method": "notifications/initialized"}, H)

    _, _, body = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                       "params": {"name": "send_command",
                                  "arguments": {"ref": "web1", "command": "uptime"}}}, H)
    out = json.loads(body)["result"]
    assert out["isError"] is False, out
    assert "ran:uptime" in out["content"][0]["text"], out
    print("send_command via HTTP ->", out["content"][0]["text"].replace(chr(10), " | "))

    # 回归：同一服务器第二次 send_command 必须成功。
    # 修复前缓存会话命中时会调用 sess.alive() 抛 'bool' object is not callable。
    _, _, body = post({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                       "params": {"name": "send_command",
                                  "arguments": {"ref": "web1", "command": "df -h"}}}, H)
    out = json.loads(body)["result"]
    assert out["isError"] is False, out
    assert "ran:df -h" in out["content"][0]["text"], out
    print("second send_command via HTTP -> OK")

    _, _, body = post({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                       "params": {"name": "list_servers"}}, H)
    out = json.loads(body)["result"]
    assert "web1" in out["content"][0]["text"], out
    print("list_servers via HTTP OK")

    srv.stop()
    ui_session.open_connection = orig
    print("INTEGRATION ALL OK")


if __name__ == "__main__":
    main()
