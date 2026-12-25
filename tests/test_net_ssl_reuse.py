"""网络层 SSLContext / opener 复用回归测试（防止 AI 后台线程重复加载系统证书闪退）。

崩溃现场（dist/log/crash.log 2026-12-25 10:03）：
    Fatal Python error: Aborted
    ssl.py load_default_certs -> create_default_context -> _create_https_context
    -> urllib.request.build_opener -> net._open -> ai_engine.chat

Python 3.13 的 build_opener() 每次都构造默认 HTTPSHandler(context=None)，
立即重新枚举 Windows 系统根证书库。AI 多轮对话在 worker 线程反复建 opener，
冻结包最终在 OpenSSL C 层直接 Aborted（无法被 Python 捕获）。

修复：net.warmup() 在主线程加载唯一一次 SSLContext，_opener() 缓存 opener 并
显式传入 HTTPSHandler(context=共享上下文)，使 build_opener 跳过默认 HTTPSHandler。

运行：.venv/Scripts/python.exe tests/test_net_ssl_reuse.py
"""
from __future__ import annotations

import concurrent.futures
import http.server
import os
import ssl
import sys
import threading
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from myaishell import net  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


# ---------------------------------------------------------------- 1) 计数验证
orig_create = ssl.create_default_context
calls: list[str] = []


def counted_create(*args, **kwargs):
    calls.append(threading.current_thread().name)
    return orig_create(*args, **kwargs)


net.ssl.create_default_context = counted_create
net._SSL_CONTEXT = None
net._OPENER_CACHE.clear()

print("[1] 主线程预热 + 多线程反复获取 opener，只加载一次系统证书")
net.warmup()
check("warmup 在主线程完成唯一一次加载", len(calls) == 1 and calls[0] == "MainThread", repr(calls))

ctx = net._shared_ssl_context()
op_direct = net._opener(None)
op_proxy = net._opener("http://127.0.0.1:7890")


def worker(_):
    return net._opener(None)


with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    got = list(pool.map(worker, range(200)))

check("200 次并发获取仍不重复加载证书", len(calls) == 1, repr(calls))
check("直连 opener 全局复用", all(o is op_direct for o in got))
check("不同代理各自缓存", net._opener("http://127.0.0.1:7890") is op_proxy
      and net._opener(None) is not op_proxy)


def https_context_of(opener):
    for h in opener.handlers:
        if isinstance(h, urllib.request.HTTPSHandler):
            return h._context
    return None


check("所有 opener 共用同一个 SSLContext",
      https_context_of(op_direct) is ctx and https_context_of(op_proxy) is ctx)
check("build_opener 确实跳过了默认 HTTPSHandler", len(calls) == 1, repr(calls))

# ---------------------------------------------------------------- 2) 真实 HTTP 请求不退化
print("\n[2] 本地 HTTP 服务：直连 / 代理降级 / 流式读取仍正常")


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"hello " + self.path.encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

url = f"http://127.0.0.1:{port}/ping"
req = urllib.request.Request(url)
data = net.request(req, timeout=5, proxy_mode=net.PROXY_DIRECT)
check("直连请求正常", data == b"hello /ping", repr(data))

# 失效代理 -> 自动降级直连（临时让内网地址也走代理分支，以覆盖降级路径）
orig_local = net.is_local_host
orig_no_proxy = (os.environ.get("NO_PROXY"), os.environ.get("no_proxy"))
os.environ.pop("NO_PROXY", None)
os.environ.pop("no_proxy", None)
net.is_local_host = lambda host: False
try:
    data = net.request(req, timeout=5, proxy_mode="http://127.0.0.1:1")
finally:
    net.is_local_host = orig_local
    for key, val in zip(("NO_PROXY", "no_proxy"), orig_no_proxy):
        if val is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = val
check("失效代理自动降级直连", data == b"hello /ping", repr(data))
check("降级提示写入 last_note", "已自动改用直连" in net.last_note(), repr(net.last_note()))
check("整轮请求仍未重复加载证书", len(calls) == 1, repr(calls))

# 代理模式缓存上限不无限增长
for i in range(20):
    net._opener(f"http://127.0.0.1:{8000 + i}")
check("opener 缓存有上限", len(net._OPENER_CACHE) <= net._OPENER_MAX,
      str(len(net._OPENER_CACHE)))

srv.shutdown()
srv.server_close()
net.ssl.create_default_context = orig_create

if FAILS:
    print(f"\n有 {len(FAILS)} 项失败：{FAILS}")
    sys.exit(1)
print("\n全部通过")
