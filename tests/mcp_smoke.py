"""冒烟测试：用 mock backend 跑一遍 MCP 协议（initialize/list/call）。"""
import json
import threading
import urllib.request

from myaishell.mcp_server import McpServer


class FakeBackend:
    def dispatch(self, name, args):
        if name == "list_servers":
            return "共 1 台服务器：\n- web1  (id=s1, host=1.2.3.4, system=linux, 状态=在线)\n", False
        if name == "send_command":
            return f"服务器：web1\n退出码：0\n工作目录：/root\n\n--- 输出 ---\nhello {args.get('command')}\n", False
        return f"ok:{name}", False


def main():
    srv = McpServer(FakeBackend(), "127.0.0.1", 18999, token="secret")
    srv.start()
    base = srv.url
    print("URL:", base)

    def post(payload, headers=None):
        data = json.dumps(payload).encode()
        req = urllib.request.Request(base, data, headers or {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, dict(r.headers), r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode()

    # 无 token 应 401
    st, _, _ = post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}})
    assert st == 401, st
    print("no-token -> 401 OK")

    H = {"Content-Type": "application/json", "Authorization": "Bearer secret"}

    st, hdrs, body = post({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                   "clientInfo": {"name": "test", "version": "1"}},
    }, H)
    assert st == 200, (st, body)
    resp = json.loads(body)
    assert resp["result"]["serverInfo"]["name"] == "MyAIShell MCP", resp
    sid = hdrs.get("Mcp-Session-Id") or hdrs.get("Mcp-Session-Id".lower())
    print("initialize ->", resp["result"]["protocolVersion"], "session=", sid)
    assert sid
    H["Mcp-Session-Id"] = sid   # 会话校验：后续请求须携带会话 ID

    # notifications/initialized -> 202
    st, _, _ = post({"jsonrpc": "2.0", "method": "notifications/initialized"}, H)
    assert st == 202, st
    print("notifications/initialized -> 202 OK")

    st, _, body = post({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, H)
    resp = json.loads(body)
    names = [t["name"] for t in resp["result"]["tools"]]
    assert "send_command" in names and "list_servers" in names, names
    print("tools/list ->", names)

    st, _, body = post({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "send_command",
                                   "arguments": {"ref": "s1", "command": "echo hi"}}}, H)
    resp = json.loads(body)
    assert resp["result"]["isError"] is False, resp
    assert "echo hi" in resp["result"]["content"][0]["text"], resp
    print("tools/call send_command ->", resp["result"]["content"][0]["text"].replace(chr(10), " | "))

    st, _, body = post({"jsonrpc": "2.0", "id": 4, "method": "ping"}, H)
    assert json.loads(body)["result"] == {}, body
    print("ping -> OK")

    srv.stop()
    print("ALL OK")


if __name__ == "__main__":
    main()
