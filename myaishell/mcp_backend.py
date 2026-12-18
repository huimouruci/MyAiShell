"""MCP 后端：把 MyAIShell 的会话 / 连接能力接到 MCP 工具上。

不直接依赖 PySide6 / 主窗口，只通过构造时注入的 ``store`` 与 ``pages_getter``
拿数据，从而保持与界面解耦、易于测试。命令执行用一把全局锁串行化，避免同一
会话被并发驱动时输出错乱。
"""
from __future__ import annotations

import threading
import time

from . import oplog, syslog
from .redact import mask as _mask


def _safe_error(where: str, exc: BaseException) -> str:
    """对外只给编号，详情脱敏后写 syslog。"""
    err_id = __import__("uuid").uuid4().hex[:8]
    try:
        syslog.error("mcp", f"{where} {err_id}", _mask(f"{type(exc).__name__}: {exc}"))
    except Exception:
        pass
    return f"{where}失败（详情见 syslog，编号 {err_id}）"


def _safe_server(s: dict) -> dict:
    """对外暴露的服务器信息：剔除密码等敏感字段。"""
    out = dict(s)
    out.pop("password", None)
    return out


class McpBackend:
    def __init__(self, store, pages_getter):
        self.store = store
        self.pages_getter = pages_getter
        self._sessions: dict[str, object] = {}      # sid -> 由 MCP 建立的 session
        self._lock = threading.Lock()

    # -------------------------------------------------------------- 解析
    def _resolve(self, ref: str) -> dict | None:
        ref = (ref or "").strip()
        if not ref:
            return None
        servers = self.store.servers()
        for s in servers:
            if s.get("id") == ref:
                return s
        low = ref.lower()
        for s in servers:
            if (s.get("name") or "").lower() == low:
                return s
        return None

    # -------------------------------------------------------------- 工具分发
    def dispatch(self, name: str, args: dict):
        if name == "list_servers":
            return self.list_servers()
        if name == "get_server":
            return self.get_server(args.get("ref", ""))
        if name == "list_sessions":
            return self.list_sessions()
        if name == "connect_server":
            return self.connect(args.get("ref", ""))
        if name == "disconnect_server":
            return self.disconnect(args.get("ref", ""))
        if name == "send_command":
            return self.send_command(args.get("ref", ""), args.get("command", ""), args.get("timeout"))
        return f"未知工具：{name}", True

    # -------------------------------------------------------------- 查询类
    def list_servers(self):
        servers = self.store.servers()
        pages = self.pages_getter() or {}
        rows = []
        for s in servers:
            sid = s.get("id")
            page = pages.get(sid)
            connected = bool(page and getattr(page, "connected", False))
            rows.append({
                "id": sid,
                "name": s.get("name", ""),
                "host": s.get("host", ""),
                "system": s.get("system", "") or "linux",
                "port": int(s.get("port") or 0) or (3389 if str(s.get("system", "")).lower() == "windows" else 22),
                "username": s.get("username", ""),
                "connected": connected,
            })
        text = f"共 {len(rows)} 台服务器：\n"
        for r in rows:
            text += (f"- {r['name']}  (id={r['id']}, host={r['host']}, "
                     f"system={r['system']}, user={r['username']}, "
                     f"状态={'在线' if r['connected'] else '离线'})\n")
        return text, False

    def get_server(self, ref: str):
        s = self._resolve(ref)
        if not s:
            return f"未找到服务器：{ref}", True
        info = _safe_server(s)
        lines = [f"名称：{info.get('name')}", f"id：{info.get('id')}",
                 f"主机：{info.get('host')}", f"系统：{info.get('system')}",
                 f"端口：{info.get('port')}", f"用户：{info.get('username')}",
                 f"分组：{info.get('group', '')}", f"备注：{info.get('note', '')}"]
        return "\n".join(lines), False

    def list_sessions(self):
        pages = self.pages_getter() or {}
        rows = []
        for sid, page in pages.items():
            if getattr(page, "connected", False) and getattr(page, "session", None):
                rows.append({
                    "id": sid,
                    "name": page.server.get("name", ""),
                    "host": page.server.get("host", ""),
                    "system": getattr(page.session, "system", "linux"),
                    "cwd": getattr(page.session, "cwd", ""),
                })
        text = f"当前 {len(rows)} 个在线会话：\n"
        for r in rows:
            text += f"- {r['name']}  (host={r['host']}, system={r['system']}, cwd={r['cwd']})\n"
        return text, False

    # -------------------------------------------------------------- 连接类
    def connect(self, ref: str):
        s = self._resolve(ref)
        if not s:
            return f"未找到服务器：{ref}", True
        sid = s.get("id")
        pages = self.pages_getter() or {}
        page = pages.get(sid)
        with self._lock:
            if page and getattr(page, "connected", False) and getattr(page, "session", None):
                return f"已连接（由 MyAIShell 界面建立）：{s.get('name')}", False
            sess = self._sessions.get(sid)
            if sess is not None and sess.alive:
                return f"已连接（由 MCP 建立）：{s.get('name')}", False
            try:
                host = s.get("host", "")
                kind = str(s.get("system") or "").lower()
                port = int(s.get("port") or 0)
                user = s.get("username", "")
                pwd = s.get("password", "") or ""
                # 直接复用 store 里保存的最新密码（含未记住的情况为空）
                fresh = self.store.get(sid) or s
                pwd = fresh.get("password", "") or pwd
                from .config_store import _as_int
                from .ui_session import open_connection
                port = _as_int(port, 22, 1, 65535)
                sess, info, _hostinfo = open_connection(host, port, user, pwd, self.store, kind,
                                                        bool(s.get("legacy_sha1")),
                                                        str(s.get("key_path") or ""),
                                                        str(s.get("key_passphrase") or ""))
            except Exception as exc:  # noqa: BLE001
                return _safe_error(f"连接 {s.get('name')}", exc), True
            self._sessions[sid] = sess
            if page is not None:
                try:
                    page.session = sess
                    page.connected = True
                    page.connecting = False
                except Exception:
                    pass
            oplog.write(str(host), "MCP", "连接服务器", s.get("name", ""))
            return f"已连接：{s.get('name')}（{info or ''}）", False

    def disconnect(self, ref: str):
        s = self._resolve(ref)
        if not s:
            return f"未找到服务器：{ref}", True
        sid = s.get("id")
        with self._lock:
            sess = self._sessions.pop(sid, None)
            if sess is None:
                pages = self.pages_getter() or {}
                page = pages.get(sid)
                if page and getattr(page, "connected", False):
                    return (f"{s.get('name')} 当前由 MyAIShell 界面连接，"
                            "MCP 不会强制断开（请在界面操作）。"), False
                return f"{s.get('name')} 当前未由 MCP 建立连接。", False
            try:
                sess.close()
            except Exception:
                pass
            pages = self.pages_getter() or {}
            page = pages.get(sid)
            if page is not None and getattr(page, "session", None) is sess:
                try:
                    page.session = None
                    page.connected = False
                except Exception:
                    pass
            oplog.write(str(s.get("host", "")), "MCP", "断开服务器", s.get("name", ""))
            return f"已断开：{s.get('name')}", False

    # -------------------------------------------------------------- 命令执行
    def send_command(self, ref: str, command: str, timeout=None):
        if not command or not command.strip():
            return "command 不能为空", True
        # MCP 不经过桌面确认框，因此默认只允许只读命令。单靠 is_dangerous 黑名单
        # 会被 `curl … | bash` / `base64 -d | bash` / `/etc/cron.d` 等组合绕过。
        try:
            from .ai_engine import classify, hard_denied, is_dangerous
        except Exception:
            return "已拒绝：命令分级模块不可用，MCP 已停止执行命令", True
        reason = hard_denied(command)
        if reason:
            return f"已拒绝：命中强制拦截规则（{reason}）", True
        if is_dangerous(command) or classify(command)[0]:
            return ("已拒绝：MCP 仅允许只读命令；写操作请在桌面端确认后执行", True)
        s = self._resolve(ref)
        if not s:
            return f"未找到服务器：{ref}", True
        sid = s.get("id")
        pages = self.pages_getter() or {}
        page = pages.get(sid)
        with self._lock:
            # 优先复用界面已有的连接，否则按需自建
            if page and getattr(page, "connected", False) and getattr(page, "session", None):
                sess = page.session
            else:
                sess = self._sessions.get(sid)
                if sess is None or not sess.alive:
                    try:
                        host = s.get("host", "")
                        kind = str(s.get("system") or "").lower()
                        port = int(s.get("port") or 0)
                        user = s.get("username", "")
                        fresh = self.store.get(sid) or s
                        pwd = fresh.get("password", "") or ""
                        from .ui_session import open_connection
                        sess, _info, _h = open_connection(host, port, user, pwd, self.store, kind,
                                                          bool(s.get("legacy_sha1")),
                                                          str(s.get("key_path") or ""),
                                                          str(s.get("key_passphrase") or ""))
                        self._sessions[sid] = sess
                        if page is not None:
                            try:
                                page.session = sess
                                page.connected = True
                                page.connecting = False
                            except Exception:
                                pass
                    except Exception as exc:  # noqa: BLE001
                        return _safe_error(f"连接 {s.get('name')} 以执行命令", exc), True
            try:
                from .config_store import _as_int
                timeout = _as_int(timeout, 60, 1, 600)
                code, out, cwd = sess.run(command, timeout)
            except Exception as exc:  # noqa: BLE001
                return _safe_error(f"在 {s.get('name')} 执行命令", exc), True
        oplog.write(str(s.get("host", "")), "MCP", "发送命令", f"{command[:120]} (exit={code})")
        text = f"服务器：{s.get('name')} ({s.get('host')})\n退出码：{code}\n工作目录：{cwd}\n\n--- 输出 ---\n{out}"
        return text, False
