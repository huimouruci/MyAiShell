"""连接前的探测：判断目标是 Linux 还是 Windows，顺带看哪些端口开着。

新建服务器时可以先选类型，但探测仍是兜底 —— 老配置没存类型、或者用户懒得选，
就不该为了连一台机器先去翻资料。连上之前做一次 1~2 秒的探测就够判断：

  * 读 SSH banner：``SSH-2.0-OpenSSH_for_Windows_9.5`` 一眼就是 Windows；
  * 22 端口不通，但 3389（远程桌面）或 445（共享）通 —— 基本可以断定是
    没装 sshd 的 Windows；
  * 有 SSH banner 又不是 Windows 版 —— Linux。

判断依据会一起返回，界面上可以原样展示，避免"凭什么叫它 Windows"的疑问。
"""
from __future__ import annotations

import socket
from dataclasses import dataclass, field

RDP_PORT = 3389
SMB_PORT = 445
# 这些端口不可能是 SSH：用户把远程桌面端口填进「端口」时，不该再去跟它握手
NON_SSH_PORTS = {RDP_PORT, SMB_PORT, 139}


def _host(host) -> str:
    return str(host or "").strip()


def _port(value, default: int) -> int:
    """端口转数字并夹到 1~65535；转不动就用默认值（配置可能被手工改坏）。"""
    try:
        num = int(str(value).strip()) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        return default
    return num if 1 <= num <= 65535 else default


def tcp_open(host: str, port: int, timeout: float = 1.2) -> bool:
    host = _host(host)
    port = _port(port, 0)
    if not host or not port:
        return False
    try:
        with socket.create_connection((host, port), timeout):
            return True
    except (OSError, ValueError):
        # ValueError 覆盖超长主机名（idna 编码失败）等非网络异常
        return False


def read_ssh_banner(host: str, port: int, timeout: float = 1.5) -> str:
    """连上 SSH 端口读第一行 banner（不含认证，也不发任何东西）。

    只认以 ``SSH-`` 开头的协议头。3389 这类端口在 TCP 建连后会立刻回一段
    二进制（RDP 的 TPKT 确认包），以前把它当 banner 就会误判成「Linux 且
    SSH 可登录」，接着 paramiko 在 3389 上握手，报一句没头没脑的
    「SSH 握手失败：No existing session」。
    """
    host = _host(host)
    port = _port(port, 0)
    if not host or not port:
        return ""
    sock = None
    try:
        sock = socket.create_connection((host, port), timeout)
        sock.settimeout(timeout)
        data = sock.recv(256)
        text = data.decode("ascii", "replace").strip()
        return text if text.startswith("SSH-") else ""
    except (OSError, ValueError):
        return ""
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def banner_is_windows(banner: str) -> bool:
    low = (banner or "").lower()
    return "windows" in low or "for_windows" in low


@dataclass
class HostInfo:
    host: str
    ssh_port: int = 22
    ssh_open: bool = False
    ssh_banner: str = ""
    rdp_open: bool = False
    rdp_port: int = RDP_PORT
    smb_open: bool = False
    system: str = "unknown"          # linux / windows / unknown
    port_is_rdp: bool = False        # 「端口」里填的是 3389/445 这类非 SSH 端口
    reasons: list[str] = field(default_factory=list)

    @property
    def is_windows(self) -> bool:
        return self.system == "windows"

    def summary(self) -> str:
        return "；".join(self.reasons) if self.reasons else "未能判断系统类型"

    def describe(self) -> str:
        ssh = "远程桌面端口" if self.port_is_rdp else ("开放" if self.ssh_open else "不通")
        parts = [f"{self.host}:{self.ssh_port} {ssh}"]
        parts.append(f"3389 {'开放' if self.rdp_open else '不通'}")
        parts.append(f"445 {'开放' if self.smb_open else '不通'}")
        return "，".join(parts)

    def port_advice(self) -> str:
        """「端口」填错时的补救提示；没填错返回空串。"""
        if not self.port_is_rdp:
            return ""
        return (f"「端口」填的是 {self.ssh_port}（"
                + ("远程桌面" if self.ssh_port == RDP_PORT else "共享")
                + "端口），SSH 端口一般是 22。程序已按 Windows 处理；"
                "如果你还想用命令行，把「端口」改回 SSH 端口（通常是 22）再连。")


def probe(host: str, ssh_port: int = 22, timeout: float = 1.2, rdp_port: int = RDP_PORT) -> HostInfo:
    host = _host(host)
    info = HostInfo(host=host, ssh_port=_port(ssh_port, 22), rdp_port=_port(rdp_port, RDP_PORT))
    if not host:
        # 空地址会连到本机（0.0.0.0），探测结果毫无意义，直接说清楚
        info.system = "unknown"
        info.reasons.append("主机地址为空，请先在服务器设置里填写 IP 或域名")
        return info
    if info.ssh_port in NON_SSH_PORTS:
        # 用户把远程桌面/共享端口填进了「端口」：这不是 SSH，别去握手
        info.port_is_rdp = True
        info.ssh_banner = ""
        info.ssh_open = False
        info.reasons.append(
            f"「端口」填的是 {info.ssh_port}（远程桌面/共享端口），不是 SSH 端口"
        )
    else:
        banner = read_ssh_banner(host, info.ssh_port, timeout + 0.3)
        info.ssh_banner = banner
        info.ssh_open = bool(banner)
        if not info.ssh_open:
            info.ssh_open = tcp_open(host, info.ssh_port, timeout)

    info.rdp_open = tcp_open(host, info.rdp_port, timeout)
    info.smb_open = tcp_open(host, SMB_PORT, timeout)

    if banner_is_windows(info.ssh_banner):
        info.system = "windows"
        info.reasons.append(f"SSH 是 Windows 版 OpenSSH（{info.ssh_banner[:48]}）")
    elif info.ssh_open:
        info.system = "linux"
        info.reasons.append(f"SSH 可登录（{info.ssh_banner[:48] or '未返回 banner'}）")
    elif info.rdp_open or info.smb_open:
        info.system = "windows"
        ports = []
        if info.rdp_open:
            ports.append(str(info.rdp_port))
        if info.smb_open:
            ports.append(str(SMB_PORT))
        if info.port_is_rdp:
            info.reasons.append("已按 Windows 主机处理（远程桌面 + 共享文件）")
        else:
            info.reasons.append("SSH 端口不通，但 " + "/".join(ports) + " 开放（Windows 远程桌面 / 共享）")
    else:
        info.system = "unknown"
        info.reasons.append("SSH、远程桌面、共享端口都不通")
    return info
