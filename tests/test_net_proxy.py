"""网络层锁定性测试：内网直连、代理失效自动降级、错误消息可执行。

运行：.venv\\Scripts\\python.exe -u tests\\test_net_proxy.py
"""
from __future__ import annotations

import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from myaishell import net
from myaishell.ai_engine import QwenClient

FAILS: list[str] = []
COUNT = {"n": 0}


def check(name: str, ok: bool, detail: str = "") -> None:
    COUNT["n"] += 1
    if ok:
        print(f"PASS {name}")
    else:
        print(f"FAIL {name}  {detail}")
        FAILS.append(name)


def _refused() -> urllib.error.URLError:
    return urllib.error.URLError(ConnectionRefusedError(10061, "由于目标计算机积极拒绝，无法连接。"))


def main() -> int:
    # ---------------- 地址判定
    for host in ("10.0.50.130", "127.0.0.1", "localhost", "192.168.1.9", "172.16.3.4"):
        check(f"内网/本机 {host} 判定为直连", net.is_local_host(host))
    for host in ("api.deepseek.com", "8.8.8.8", "example.com"):
        check(f"公网 {host} 不强制直连", not net.is_local_host(host))

    # ---------------- 请求对象不被代理污染
    req = urllib.request.Request("https://api.deepseek.com/models", headers={"Authorization": "Bearer x"})
    clone = net._clone(req)
    check("克隆请求保留 URL", clone.full_url == req.full_url, clone.full_url)
    check("克隆请求保留头", any(k.lower() == "authorization" for k, _ in clone.header_items()))

    # ---------------- 代理失效 -> 自动直连
    calls: list[str | None] = []

    def fake_open(req_, timeout, proxy):
        calls.append(proxy)
        if len(calls) == 1:
            raise _refused()
        return b'{"ok":1}'

    orig_open = net._open
    net._open = fake_open
    old_env = {k: __import__("os").environ.get(k) for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")}
    try:
        __import__("os").environ["HTTPS_PROXY"] = "http://127.0.0.1:7890"
        __import__("os").environ["https_proxy"] = "http://127.0.0.1:7890"
        body = net.request(urllib.request.Request("https://api.deepseek.com/models"), 5)
        check("代理被拒后回落到直连并成功", body == b'{"ok":1}', str(body))
        check("共尝试两次（代理 + 直连）", len(calls) == 2, str(calls))
        check("第二次是直连(None)", calls[1] is None, str(calls))
        check("给出「已自动改用直连」提示", "直连" in net.last_note(), net.last_note())

        # 直连模式：只尝试一次，不碰代理
        calls.clear()
        net._open = lambda r, t, p: b"direct"
        body = net.request(urllib.request.Request("https://api.deepseek.com/models"), 5, proxy_mode="direct")
        check("直连模式不发代理请求", body == b"direct", str(body))

        # 代理 + 直连都失败：错误消息里必须能照着修
        calls.clear()

        def always_refused(req_, timeout, proxy):
            calls.append(proxy)
            raise _refused()

        net._open = always_refused
        try:
            net.request(urllib.request.Request("https://api.deepseek.com/models"), 5)
            check("全失败应抛 NetError", False, "没有抛异常")
        except net.NetError as exc:
            msg = str(exc)
            check("失败消息提示代理软件未启动", "代理软件" in msg, msg)
            check("失败消息给出「网络代理 → 直连」指引", "直连" in msg, msg)
            check("失败消息列出尝试过的路径", "已尝试" in msg, msg)
    finally:
        net._open = orig_open
        for k, v in old_env.items():
            if v is None:
                __import__("os").environ.pop(k, None)
            else:
                __import__("os").environ[k] = v

    # ---------------- 内网地址永远直连（即便配了代理）
    lan_calls: list = []

    def lan_open(req_, timeout, proxy):
        lan_calls.append(proxy)
        return b"lan"

    net._open = lan_open
    try:
        body = net.request(urllib.request.Request("http://10.0.50.130:8130/v1/models"), 5,
                           proxy_mode="http://127.0.0.1:7890")
        check("内网地址忽略自定义代理", lan_calls == [None], str(lan_calls))
        check("内网请求成功", body == b"lan", str(body))
    finally:
        net._open = orig_open

    # ---------------- QwenClient 透传 proxy
    c = QwenClient("https://api.deepseek.com", "k", "deepseek-chat", proxy="direct")
    check("client 记录 direct 模式", c.proxy == "direct", c.proxy)
    check("base_url 自动补 /chat/completions",
          c.url == "https://api.deepseek.com/chat/completions", c.url)
    check("不重复拼 /chat/completions",
          QwenClient("https://api.deepseek.com/chat/completions", "k", "m").url
          == "https://api.deepseek.com/chat/completions")

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项 / 共 {COUNT['n']} 项")
        return 1
    print(f"全部通过（{COUNT['n']} 项）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
