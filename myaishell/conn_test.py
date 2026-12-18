"""「测试连接」按钮背后的判定逻辑。

原先这个按钮固定走 SSH，于是 Windows 主机（端口 3389、没有 sshd）一定报
「SSH 握手失败：No existing session」，可它明明能远程桌面连上——判定方式
和真正的连接流程不一致，属于误报。

这里和 ``ui_session.open_connection`` 用同一套顺序：先看这台机器的历史记录，
再看端口；判成 Windows 就测远程桌面与共享端口是否可达，只有 Linux 才真去连
SSH 验证账号密码。

为什么不验证 Windows 的密码：RDP 的凭据校验发生在 mstsc 建立会话之后，
用 SMB 去试密码又会被「账号不在管理员组」之类的策略干扰，测出来的"失败"
不等于远程桌面登不上。所以这里只保证端口通、把话说清楚，密码交给远程桌面
窗口自己弹提示。
"""
from __future__ import annotations

from .probe import NON_SSH_PORTS, RDP_PORT, SMB_PORT, probe, tcp_open
from .ssh_session import SSHSession


def _auth_failed(exc: Exception) -> bool:
    """密码错就别再探测了 —— 探测也解决不了，还会拖慢报错。"""
    return "认证失败" in str(exc) or "Authentication" in type(exc).__name__


def _norm(host, port) -> tuple[str, int]:
    host = str(host or "").strip()
    if not host:
        raise ConnectionError("连接地址为空：请先填写主机 IP 或域名。")
    try:
        port_in = int(port or 22)
    except (TypeError, ValueError):
        port_in = 22
    if not 1 <= port_in <= 65535:
        port_in = 22
    return host, port_in


def _test_windows(host: str, port: int, record: dict) -> tuple[str, str]:
    """Windows 没有 SSH 可验，测远程桌面端口与共享端口是否可达。"""
    rdp_port = int(record.get("rdp_port") or 0) or RDP_PORT
    if port in NON_SSH_PORTS and port != SMB_PORT:
        rdp_port = port
    rdp_ok = tcp_open(host, rdp_port, timeout=2.0)
    smb_ok = tcp_open(host, SMB_PORT, timeout=1.2)

    if rdp_ok and smb_ok:
        return (f"Windows 主机，远程桌面端口 {rdp_port} 与文件通道端口 445 都可访问。"
                "账号密码由远程桌面窗口验证，点「打开远程桌面」即可", "windows")
    if rdp_ok:
        return (f"Windows 主机，远程桌面端口 {rdp_port} 可访问"
                f"（445 未开放，「文件」页可能用不了）。"
                "账号密码由远程桌面窗口验证，点「打开远程桌面」即可", "windows")
    if smb_ok:
        raise ConnectionError(
            f"远程桌面端口 {rdp_port} 连不上，但 445 是通的：多半是目标机没开远程桌面"
            f"（系统属性 → 远程 → 允许远程连接）或被防火墙只放了 445。"
            f"文件通道仍可用"
        )
    raise ConnectionError(
        f"{host} 的 {rdp_port} 和 445 都连不上：确认目标机已开机、"
        f"「允许远程连接」已勾选、防火墙放行了 3389"
    )


def test_target(host, port, user: str = "", pwd: str = "",
                store=None, timeout: float = 8.0,
                key_path: str = "", key_passphrase: str = "") -> tuple[str, str]:
    """测一台机器能否连上，返回 ``(给用户看的结论, "windows"|"linux")``。

    失败抛 ``ConnectionError``（消息直接可展示）。
    """
    host, port_in = _norm(host, port)
    record: dict = {}
    if store is not None:
        try:
            record = store.host_record(host) or {}
        except Exception:
            record = {}
    cached = str(record.get("system") or "")
    # 缓存和端口打架时以端口为准（用户可能刚把端口改成 3389）
    if cached == "linux" and port_in in NON_SSH_PORTS:
        cached = ""

    if cached == "windows" or port_in in NON_SSH_PORTS:
        return _test_windows(host, port_in, record)

    # 剩下的按 Linux 试：能连上就顺手验证了账号密码
    sess = SSHSession(host, port_in, user, pwd, timeout=timeout,
                      key_path=key_path, key_passphrase=key_passphrase)
    first_exc: Exception | None = None
    try:
        info = sess.connect()
        first = (info or "").strip().splitlines()
        return (f"{host}:{port_in} SSH 已登录 · {first[0] if first else '连接正常'}", "linux")
    except Exception as exc:  # noqa: BLE001
        if _auth_failed(exc):
            raise
        first_exc = exc
    finally:
        try:
            sess.close()
        except Exception:
            pass

    # SSH 没连上：可能这台是 Windows，端口填的却是 22 —— 探测一次再决定
    info = probe(host, port_in)
    if info.system == "windows":
        return _test_windows(host, port_in, record)
    raise ConnectionError(
        f"连不上 {host}（{info.describe()}）。{first_exc}"
        + (f"\n{info.port_advice()}" if info.port_advice() else "")
    ) from first_exc