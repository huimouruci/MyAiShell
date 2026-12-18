"""MyAIShell 的 MCP（Model Context Protocol）服务。

让外部大模型 / Agent 通过标准 MCP 客户端连接本机 MyAIShell，实现：

  * 查询已配置的服务器（list_servers / get_server / list_sessions）
  * 连接 / 断开服务器（connect_server / disconnect_server）
  * 向服务器发送命令并取回输出（send_command）

实现选择
--------
官方 ``mcp`` SDK 依赖 anyio / starlette / uvicorn，打包进 PyInstaller 单文件
桌面程序既重又易碎。MCP 协议本质就是「JSON-RPC 2.0 + 一种传输」，这里用
标准库 ``http.server`` 手写了一个最小但协议兼容的 HTTP 传输：

  * 单端点 ``POST /mcp``，请求 / 响应均为 JSON（非流式，普通客户端均支持）；
  * 支持 ``initialize``（签发 ``Mcp-Session-Id``）、``notifications/initialized``、
    ``ping``、``tools/list``、``tools/call``，未知 list 方法返回空列表；
  * 默认只监听 ``127.0.0.1``（loopback），并支持 Bearer Token 鉴权，避免被
    同机其它进程随意调用执行命令。

线程模型：``ThreadingHTTPServer`` 每请求一线程，服务本身跑在守护线程里，
不阻塞 Qt 主线程；命令执行在后端用一把全局锁串行化，避免同一会话并发跑命令。
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
SERVER_NAME = "MyAIShell MCP"
SERVER_VERSION = "1.0.0"

# 安全约束
MAX_BODY_BYTES = 1024 * 1024        # 请求体上限 1 MB
MAX_CONCURRENT = 16                 # 并发请求上限
SESSION_TTL = 30 * 60               # 会话空闲上限 30 分钟
SESSION_ABS_TTL = 8 * 60 * 60       # 绝对有效期 8 小时，ping 不能无限续期
MAX_AUTH_FAILS = 5                  # 同一来源失败 5 次后冷却 60 秒
AUTH_FAIL_WINDOW = 60
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}

# 工具级权限位：令牌可绑定权限集，只能调用被授权的工具。
TOOL_PERMISSIONS = {
    "list_servers": "read",
    "get_server": "read",
    "list_sessions": "read",
    "connect_server": "connect",
    "disconnect_server": "connect",
    "send_command": "execute",
}
ALL_PERMISSIONS = {"read", "connect", "execute"}


def _is_loopback(host: str) -> bool:
    host = (host or "").strip().lower()
    if host in _LOOPBACK:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _error(code: int, message: str, req_id=None) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _result(result, req_id=None) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


class McpServer:
    """零依赖 MCP 服务：把一个 :class:`McpBackend` 暴露成 HTTP MCP 端点。"""

    def __init__(self, backend, host: str = "127.0.0.1", port: int = 18765, token: str = "",
                 permissions: set[str] | None = None, allow_lan_http: bool = False):
        from .config_store import _as_int
        self.backend = backend
        self.host = str(host or "127.0.0.1")
        # port=0 交给系统挑空闲端口（测试 / 临时实例）；配置里的端口仍限定 1~65535
        try:
            self.port = 0 if int(port or 0) == 0 else _as_int(port, 18765, 1, 65535)
        except (TypeError, ValueError):
            self.port = 18765
        self.token = token or ""
        self.permissions = set(permissions) if permissions else set(ALL_PERMISSIONS)
        self.allow_lan_http = bool(allow_lan_http)
        self._httpd = None
        self._thread = None
        self._sessions: dict[str, dict] = {}
        self._sessions_lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(MAX_CONCURRENT)
        self._auth_fails: dict[str, tuple[int, float]] = {}
        self._auth_lock = threading.Lock()
        self.on_security_alert = None       # main_window 注入：弹一次 UI 告警

    # -------------------------------------------------------------- 生命周期
    def start(self) -> str:
        if self._httpd is not None:
            return f"已在运行：{self.url}"
        # 非回环地址监听：强制令牌 + 明确确认只在可信网络/VPN 使用明文 HTTP。
        if not _is_loopback(self.host):
            if not self.token:
                raise OSError(
                    f"拒绝启动：监听 {self.host}（非本机）时必须设置访问令牌，"
                    "请先在 MCP 设置里生成随机令牌。"
                )
            if not self.allow_lan_http:
                raise OSError(
                    f"拒绝启动：监听 {self.host}:{self.port} 会通过明文 HTTP 传输令牌与运维数据。"
                    "请部署在可信 VPN 内，并在 MCP 设置里勾选「我确认仅在可信网络使用明文 HTTP」。"
                )
        try:
            self._httpd = ThreadingHTTPServer((self.host, self.port), self._make_handler())
            self._httpd.daemon_threads = True
            self._httpd.timeout = 30
            self._httpd.mcp = self
            # 端口 0 由系统分配，回填真实端口，url / 状态栏才显示得对
            self.port = int(self._httpd.server_address[1])
        except OSError as exc:
            self._httpd = None
            raise OSError(f"无法在 {self.host}:{self.port} 启动 MCP 服务：{exc}") from exc
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="mcp-server", daemon=True
        )
        self._thread.start()
        return f"已启动：{self.url}"

    def stop(self) -> None:
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        with self._sessions_lock:
            self._sessions.clear()

    @property
    def running(self) -> bool:
        return self._httpd is not None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/mcp"

    # -------------------------------------------------------------- 鉴权
    def _supplied_token(self, headers) -> str:
        for key in ("Authorization", "Mcp-Authorization"):
            val = headers.get(key, "")
            if val.startswith("Bearer "):
                return val[len("Bearer "):].strip()
        return ""

    def token_fingerprint(self, headers) -> str:
        """会话绑定令牌指纹（只取 SHA256 前 8 位，不落明文）。"""
        token = self._supplied_token(headers)
        return hashlib.sha256(token.encode("utf-8")).hexdigest()[:8] if token else ""

    def _alert_once(self, text: str) -> None:
        try:
            from . import syslog
            syslog.warning("mcp", "安全告警", text)
        except Exception:
            pass
        try:
            if self.on_security_alert:
                self.on_security_alert(text)
        except Exception:
            pass

    def _too_many_fails(self, peer: str) -> bool:
        now = time.time()
        with self._auth_lock:
            count, last = self._auth_fails.get(peer, (0, 0.0))
            if now - last > 300:
                count = 0
            if count >= MAX_AUTH_FAILS and now - last < AUTH_FAIL_WINDOW:
                return True
            return False

    def check_auth(self, headers, peer: str = "") -> bool:
        if not self.token:
            return False          # 未设置令牌时一律拒绝，杜绝无鉴权执行
        if self._too_many_fails(peer):
            self._alert_once(f"MCP 鉴权失败次数过多，已临时封禁来源 {peer or 'unknown'}")
            return False
        supplied = self._supplied_token(headers)
        ok = bool(supplied) and hmac.compare_digest(supplied, self.token)
        with self._auth_lock:
            if ok:
                self._auth_fails.pop(peer, None)
            else:
                count, _ = self._auth_fails.get(peer, (0, 0.0))
                self._auth_fails[peer] = (count + 1, time.time())
                if count + 1 == MAX_AUTH_FAILS:
                    self._alert_once(f"MCP 连续 {MAX_AUTH_FAILS} 次鉴权失败，来源 {peer or 'unknown'}")
        return ok

    def set_token(self, token: str) -> None:
        """令牌轮换时清空全部会话，旧令牌签发的 sid 立即失效。"""
        self.token = token or ""
        with self._sessions_lock:
            self._sessions.clear()

    def check_origin(self, headers) -> bool:
        """拒绝跨站 / DNS rebinding 请求：Host 必须存在且等于本机或监听地址。"""
        host_header = (headers.get("Host") or "").strip().lower().split(":", 1)[0]
        allowed = set(_LOOPBACK) | {self.host.lower(), "127.0.0.1", "localhost"}
        if not host_header or host_header not in allowed:
            return False
        origin = (headers.get("Origin") or "").strip()
        if origin:
            # 有 Origin 时必须是同源；浏览器简单请求不带 Origin，靠 Content-Type 拦截
            from urllib.parse import urlparse
            oh = (urlparse(origin).hostname or "").lower()
            if oh not in allowed:
                return False
        return True

    # -------------------------------------------------------------- 请求分发
    def _make_handler(self):
        mcp_self = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a):  # 静音：MCP 流量没必要刷 stderr
                return

            def _send_json(self, obj, status=200, extra=None):
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                if extra:
                    for k, v in extra.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _send_202(self):
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()

            def do_POST(self):  # noqa: N802
                # 来源校验：挡住 DNS rebinding / 跨站简单请求
                if not mcp_self.check_origin(self.headers):
                    self._send_json(_error(-32003, "forbidden origin"), 403)
                    return
                peer = self.client_address[0] if self.client_address else ""
                if not mcp_self.check_auth(self.headers, peer):
                    self._send_json(_error(-32001, "unauthorized"), 401)
                    return
                if self.path.rstrip("/") not in ("/mcp",):
                    self._send_json(_error(-32000, "not found"), 404)
                    return
                # 强制 JSON 内容类型，阻止 HTML 表单发出的简单请求
                ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype != "application/json":
                    self._send_json(_error(-32002, "content-type must be application/json"), 415)
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0") or "0")
                except ValueError:
                    length = 0
                if length > MAX_BODY_BYTES:
                    self._send_json(_error(-32004, "payload too large"), 413)
                    return
                if not mcp_self._slots.acquire(blocking=False):
                    self._send_json(_error(-32005, "server busy"), 429)
                    return
                try:
                    self.connection.settimeout(15)
                    raw = self.rfile.read(length) if length > 0 else b""
                    try:
                        payload = json.loads(raw.decode("utf-8")) if raw else None
                    except Exception:
                        self._send_json(_error(-32700, "parse error"), 400)
                        return
                    if payload is None:
                        self._send_json(_error(-32600, "invalid request"), 400)
                        return
                    mcp_self.handle(payload, self)
                finally:
                    mcp_self._slots.release()

        return _Handler

    def _valid_session(self, sid: str, token_fp: str = "") -> bool:
        if not sid:
            return False
        now = time.time()
        with self._sessions_lock:
            sess = self._sessions.get(sid)
            if not sess:
                return False
            if (sess.get("token") != token_fp
                    or now - sess.get("at", 0) > SESSION_TTL
                    or now - sess.get("iat", 0) > SESSION_ABS_TTL):
                self._sessions.pop(sid, None)
                return False
            sess["at"] = now
            return True

    def handle(self, payload, handler) -> None:
        sid = handler.headers.get("Mcp-Session-Id", "")
        token_fp = self.token_fingerprint(handler.headers)
        if isinstance(payload, list):  # JSON-RPC 批处理
            responses = []
            for item in payload:
                r = self._handle_single(item, sid, token_fp)
                if r is not None:
                    responses.append(r[0])
            if responses:
                handler._send_json(responses)
            else:
                handler._send_202()
            return
        r = self._handle_single(payload, sid, token_fp)
        if r is None:
            handler._send_202()
        else:
            resp, extra = r
            handler._send_json(resp, extra=extra)

    def _handle_single(self, req, session_id: str = "", token_fp: str = ""):
        if not isinstance(req, dict):
            return _error(-32600, "invalid request"), {}
        method = req.get("method")
        req_id = req.get("id")
        is_notification = "id" not in req

        if method == "initialize":
            sid = uuid.uuid4().hex
            params = req.get("params") or {}
            requested = params.get("protocolVersion", PROTOCOL_VERSIONS[-1])
            proto = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[-1]
            with self._sessions_lock:
                self._sessions[sid] = {
                    "client": params.get("clientInfo", {}),
                    "caps": params.get("capabilities", {}),
                    "protocol": proto,
                    "at": time.time(),
                    "iat": time.time(),
                    "token": token_fp,
                }
            return _result(
                {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
                req_id,
            ), {"Mcp-Session-Id": sid}
        if method == "notifications/initialized":
            return None
        if method == "notifications/logout" or method == "logout":
            # 显式登出：销毁该令牌签发的会话，后续请求必须重新 initialize
            with self._sessions_lock:
                for key in [k for k, v in self._sessions.items()
                            if k == session_id or (token_fp and v.get("token") == token_fp)]:
                    self._sessions.pop(key, None)
            return None
        if method == "ping":
            return _result({}, req_id), {}

        # 其余方法需要有效会话（initialize 之后客户端会带上 Mcp-Session-Id）
        if method in ("tools/list", "tools/call", "resources/list", "prompts/list"):
            if is_notification:
                return None
            if not self._valid_session(session_id, token_fp):
                return _error(-32009, "invalid or expired session", req_id), {}
            return self._dispatch_toolish(method, req.get("params") or {}, req_id), {}

        # 未知方法
        if is_notification:
            return None
        return _error(-32601, f"method not found: {method}", req_id), {}

    def _dispatch_toolish(self, method, params, req_id) -> dict:
        if method == "tools/list":
            return _result({"tools": TOOLS_SCHEMA}, req_id)
        if method == "tools/call":
            name = str(params.get("name") or "")
            need = TOOL_PERMISSIONS.get(name)
            if need and need not in self.permissions:
                return _result({"content": [{"type": "text",
                               "text": f"已拒绝：当前令牌未被授予 {need} 权限"}],
                               "isError": True}, req_id)
            return self._call_tool(params, req_id)
        # resources/list / prompts/list 等：当前未实现，返回空列表
        return _result({"resources": [], "prompts": []} if method == "resources/list"
                       else {"prompts": []}, req_id)

    # -------------------------------------------------------------- 工具执行
    def _call_tool(self, params, req_id) -> dict:
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            text, is_error = self.backend.dispatch(name, args)
        except Exception as exc:  # noqa: BLE001
            # 对外只给错误编号，详细堆栈经脱敏后写 syslog，避免泄露本地路径 / 参数
            err_id = uuid.uuid4().hex[:8]
            try:
                from . import syslog
                from .redact import mask
                syslog.error("mcp", f"工具执行异常 {err_id}", mask(f"{type(exc).__name__}: {exc}"))
            except Exception:
                pass
            text, is_error = f"工具执行异常（详情见 syslog，编号 {err_id}）", True
        return _result({"content": [{"type": "text", "text": str(text)}], "isError": bool(is_error)}, req_id)


# ------------------------------------------------------------------ 工具清单
TOOLS_SCHEMA = [
    {
        "name": "list_servers",
        "description": (
            "列出 MyAIShell 中已配置的全部服务器（含是否已连接）。"
            "返回每台机器的 id、名称、主机、系统类型、端口、登录用户和连接状态。"
            "通过 id 或 name 可在其它工具中引用某台服务器。"
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_server",
        "description": "查询单台服务器的详细配置信息（按 id 或 name 引用）。",
        "inputSchema": {
            "type": "object",
            "properties": {"ref": {"type": "string", "description": "服务器 id 或名称"}},
            "required": ["ref"],
        },
    },
    {
        "name": "list_sessions",
        "description": "列出当前已建立连接的会话（在线服务器）。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "connect_server",
        "description": (
            "连接一台服务器（若尚未连接）。按 id 或 name 引用；"
            "若该服务器已在 MyAIShell 界面中连着，会直接复用，不会重复建连。"
            "需要服务器配置里已保存用户名与密码。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"ref": {"type": "string", "description": "服务器 id 或名称"}},
            "required": ["ref"],
        },
    },
    {
        "name": "disconnect_server",
        "description": (
            "断开一台由 MCP 建立的连接（按 id 或 name 引用）。"
            "若连接是由 MyAIShell 界面建立的，则不会强制断开，避免影响界面操作。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"ref": {"type": "string", "description": "服务器 id 或名称"}},
            "required": ["ref"],
        },
    },
    {
        "name": "send_command",
        "description": (
            "向指定服务器发送一条命令并返回输出（含退出码与当前工作目录）。"
            "若服务器尚未连接，会自动先连接。Linux/SSH 主机返回命令执行结果；"
            "Windows 主机没有命令行通道，会返回提示信息。"
            "注意：该操作会在目标服务器上执行任意命令，请谨慎使用。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "服务器 id 或名称"},
                "command": {"type": "string", "description": "要执行的 shell 命令"},
                "timeout": {"type": "number", "description": "超时秒数，默认 60，最大 600"},
            },
            "required": ["ref", "command"],
        },
    },
]
