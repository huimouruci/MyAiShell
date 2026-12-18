"""Windows 远程桌面（RDP）：预置凭据 + 拉起系统自带的 mstsc。

几个绕不开的现实决定了这里的写法：

* **不自己实现 RDP 客户端**。Windows 自带的 mstsc 支持 NLA/CredSSP、剪贴板、
  多屏和硬件加速，画质与稳定性都是官方实现；FreeRDP 要额外打包几十 MB，
  中文输入法下还容易崩。
* **没法把画面嵌进 MyAIShell 的窗口**。Qt6 删掉了 ActiveX 容器（QAxWidget），
  所以只能拉起独立的 mstsc 窗口，「远程桌面」页充当控制台（参数、状态、文件入口）。
* **密码不能弹框、不能落盘、不能进命令行**。直接调 ``advapi32.CredWriteW`` 把
  凭据临时写进 Windows 凭据管理器（用户级、DPAPI 加密），mstsc 连上后立刻
  ``CredDeleteW`` 删除。全程没有子进程，密码既不在命令行参数里，也不写文件。
* **不用 .rdp 文件**。Win10/11 双击 .rdp 会先弹「你正在打开一个 RDP 文件，
  该文件将建立与另一台计算机的连接」的安全提示，脚本点掉这条提示后
  mstsc 并不会继续自动连接（实测），所以 .rdp 方案反而更脆。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import socket
import struct
import subprocess
import threading
import time

WM_CLOSE = 0x0010
BM_CLICK = 0x00F5
BM_SETCHECK = 0x00F1

AF_INET = 2
TCP_TABLE_OWNER_PID_CONNECTIONS = 4
MIB_TCP_STATE_ESTAB = 5

_user32 = None
_EnumProc = None


# ---------------------------------------------------------------- 窗口基础
def _u32():
    global _user32, _EnumProc
    if _user32 is None:
        u = ctypes.WinDLL("user32.dll")
        u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u.IsWindowVisible.argtypes = [wt.HWND]
        u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u.EnumWindows.argtypes = [ctypes.c_void_p, wt.LPARAM]
        u.EnumChildWindows.argtypes = [wt.HWND, ctypes.c_void_p, wt.LPARAM]
        _user32 = u
        _EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    return _user32, _EnumProc


def window_text(hwnd) -> str:
    u, _ = _u32()
    buf = ctypes.create_unicode_buffer(512)
    u.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def window_class(hwnd) -> str:
    u, _ = _u32()
    buf = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(hwnd, buf, 256)
    return buf.value


def is_visible(hwnd) -> bool:
    u, _ = _u32()
    return bool(u.IsWindowVisible(hwnd))


def _enum_top() -> list:
    u, EnumProc = _u32()
    out: list = []

    def cb(h, _l):
        out.append(h)
        return True

    u.EnumWindows(EnumProc(cb), 0)
    return out


def _children(hwnd) -> list:
    u, EnumProc = _u32()
    out: list = []

    def cb(h, _l):
        out.append(h)
        return True

    u.EnumChildWindows(hwnd, EnumProc(cb), 0)
    return out


def _pid_of(hwnd) -> int:
    u, _ = _u32()
    pid = wt.DWORD(0)
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _image_name(pid: int) -> str:
    k32 = ctypes.WinDLL("kernel32.dll")
    handle = k32.OpenProcess(0x1000, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wt.DWORD(512)
        if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
    finally:
        k32.CloseHandle(handle)
    return ""


def mstsc_pids() -> set[int]:
    """当前所有 mstsc.exe 进程的 pid（按窗口反查进程映像名）。"""
    pids = set()
    for hwnd in _enum_top():
        pid = _pid_of(hwnd)
        if pid <= 0 or pid in pids:
            continue
        if _image_name(pid).lower().endswith("mstsc.exe"):
            pids.add(pid)
    return pids


def rdp_sessions(host: str = "", pids: set[int] | None = None) -> list[tuple[int, str]]:
    """正在显示的远程桌面会话窗口：[(hwnd, 标题)]。"""
    out = []
    for hwnd in _enum_top():
        if window_class(hwnd) != "TscShellContainerClass" or not is_visible(hwnd):
            continue
        if pids is not None and _pid_of(hwnd) not in pids:
            continue
        title = window_text(hwnd)
        if host and host not in title:
            continue
        out.append((hwnd, title))
    return out


# ------------------------------------------------------------ TCP 连接表
class _MIB_TCPROW_OWNER_PID(ctypes.Structure):
    _fields_ = [
        ("dwState", wt.DWORD), ("dwLocalAddr", wt.DWORD), ("dwLocalPort", wt.DWORD),
        ("dwRemoteAddr", wt.DWORD), ("dwRemotePort", wt.DWORD), ("dwOwningPid", wt.DWORD),
    ]


def tcp_rows() -> list[tuple[str, int, int]]:
    """本机当前 TCP 连接：[(远端 IP, 远端端口, pid)]。"""
    iphlp = ctypes.WinDLL("iphlpapi.dll")
    size = wt.DWORD(0)
    iphlp.GetExtendedTcpTable(None, ctypes.byref(size), False, AF_INET,
                              TCP_TABLE_OWNER_PID_CONNECTIONS, 0)
    if not size.value:
        return []
    buf = ctypes.create_string_buffer(size.value)
    rc = iphlp.GetExtendedTcpTable(buf, ctypes.byref(size), False, AF_INET,
                                   TCP_TABLE_OWNER_PID_CONNECTIONS, 0)
    if rc != 0:
        return []
    count = ctypes.cast(buf, ctypes.POINTER(wt.DWORD)).contents.value
    rows = ctypes.cast(ctypes.byref(buf, 4), ctypes.POINTER(_MIB_TCPROW_OWNER_PID))
    out = []
    for i in range(count):
        row = rows[i]
        if row.dwState != MIB_TCP_STATE_ESTAB:
            continue
        ip = socket.inet_ntoa(struct.pack("<L", row.dwRemoteAddr))
        port = socket.ntohs(row.dwRemotePort & 0xFFFF)
        out.append((ip, int(port), int(row.dwOwningPid)))
    return out


def resolve(host: str) -> set[str]:
    ips = {host}
    try:
        for info in socket.getaddrinfo(host, None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return ips


def is_connected(host: str, port: int = 3389, pids: set[int] | None = None) -> bool:
    """是否已经和这台主机建立了 RDP 连接（看 TCP 状态，比看窗口标题可靠）。"""
    ips = resolve(host)
    for ip, rport, pid in tcp_rows():
        if rport != int(port) or ip not in ips:
            continue
        if pids is not None and pid not in pids:
            continue
        return True
    return False


# ---------------------------------------------------------------- 凭据
# mstsc 只认「目标名为 TERMSRV/<host> 的普通凭据」。这里直接调 CredWriteW
# 写入，因为 cmdkey /pass:<明文> 会把密码摆在子进程命令行上（任务管理器、
# WMI 里都能看到），与「密码不进命令行」的承诺相悖。
CRED_TYPE_GENERIC = 1
CRED_PERSIST_SESSION = 1
CRED_PERSIST_LOCAL_MACHINE = 2

_CRED_ERR_TEXT = {
    5: "拒绝访问：当前账号无权写入凭据管理器",
    87: "参数无效：主机名或端口格式不对",
    1312: "当前登录会话不可用（远程会话 / 服务账号下常见），请手动在 mstsc 里输入密码",
}


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wt.DWORD),
        ("Type", wt.DWORD),
        ("TargetName", wt.LPWSTR),
        ("Comment", wt.LPWSTR),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", wt.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
        ("Persist", wt.DWORD),
        ("AttributeCount", wt.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wt.LPWSTR),
        ("UserName", wt.LPWSTR),
    ]


_advapi = None


def _adv():
    global _advapi
    if _advapi is None:
        a = ctypes.WinDLL("advapi32.dll", use_last_error=True)
        a.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), wt.DWORD]
        a.CredWriteW.restype = wt.BOOL
        a.CredDeleteW.argtypes = [wt.LPWSTR, wt.DWORD, wt.DWORD]
        a.CredDeleteW.restype = wt.BOOL
        _advapi = a
    return _advapi


def cred_target(host: str) -> str:
    return f"TERMSRV/{host}"


def store_credential(host: str, user: str, password: str) -> tuple[int, str]:
    """把凭据临时存进凭据管理器（mstsc 会读 TERMSRV/<host> 这一项）。

    密码以 UTF-16LE 直接交给 ``CredWriteW``，不经过任何命令行；返回
    ``(0, "")`` 表示成功，其余为 ``(错误码, 中文说明)``。
    """
    if not password:
        # 空密码：不写凭据，让 mstsc 自己弹登录框（写空 blob 反而会连不上）
        return 0, ""
    blob = password.encode("utf-16-le")
    buf = (ctypes.c_byte * len(blob)).from_buffer_copy(blob)
    cred = _CREDENTIALW()
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = cred_target(host)
    cred.UserName = user or ""
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte))
    # 只在当前登录会话保留：进程崩溃/强杀时不会留下长期凭据（原 LOCAL_MACHINE 会跨重启残留）
    cred.Persist = CRED_PERSIST_SESSION
    try:
        ok = _adv().CredWriteW(ctypes.byref(cred), 0)
        code = 0 if ok else ctypes.get_last_error()
    except Exception as exc:  # noqa: BLE001
        return -1, f"写入凭据失败：{exc}"
    if code:
        return code, _CRED_ERR_TEXT.get(code) or f"写入凭据失败（Windows 错误 {code}）"
    # 凭据写入本身不落日志（避免在此处触发任何子进程，口令不进命令行）；
    # 会话层的「打开/关闭远程桌面」统一写 oplog。
    return 0, ""


def forget_credential(host: str) -> None:
    """删掉临时凭据。连接建立后 mstsc 已经握手完毕，不再需要它。"""
    try:
        if _adv().CredDeleteW(cred_target(host), CRED_TYPE_GENERIC, 0):
            return
    except Exception:  # noqa: BLE001
        pass
    # 极少数情况 API 删不掉（凭据被别的会话占用），退回命令行——
    # 这条命令里没有密码，无所谓。
    try:
        subprocess.run(
            ["cmdkey", f"/delete:{cred_target(host)}"],
            capture_output=True, text=True, encoding="mbcs", errors="replace",
            creationflags=0x08000000, timeout=20,
        )
    except Exception:  # noqa: BLE001
        pass


def credential_exists(host: str) -> bool:
    """凭据管理器里是否还留着这台机器的 TERMSRV 项（测试与自检用）。"""
    try:
        p = subprocess.run(
            ["cmdkey", f"/list:{cred_target(host)}"],
            capture_output=True, text=True, encoding="mbcs", errors="replace",
            creationflags=0x08000000, timeout=15,
        )
    except Exception:  # noqa: BLE001
        return False
    return "无 *" not in (p.stdout or "") and "TERMSRV" in (p.stdout or "")


# ---------------------------------------------------------------- 启动
def mstsc_path() -> str:
    win = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.path.join(win, "System32", "mstsc.exe")


def launch(host: str, port: int = 3389, fullscreen: bool = False,
           width: int = 1280, height: int = 800) -> subprocess.Popen:
    """拉起 mstsc 直连。凭据必须先由 :func:`store_credential` 放好。"""
    exe = mstsc_path()
    if not os.path.exists(exe):
        raise FileNotFoundError("找不到 mstsc.exe，当前系统可能不是 Windows")
    args = [exe, f"/v:{host}:{int(port or 3389)}"]
    if fullscreen:
        args.append("/f")
    else:
        args += [f"/w:{int(width)}", f"/h:{int(height)}"]
    flags = 0
    if hasattr(subprocess, "DETACHED_PROCESS"):
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen(args, close_fds=True, creationflags=flags)


# ---------------------------------------------------------------- 提示自动化
def _click_prompts() -> str:
    """处理 mstsc 的连接提示（目前只剩证书一处）。

    内网主机多是自签证书，第一次连接会弹「由于安全证书存在问题……是否仍要连接」。
    勾上「不再询问我是否连接到此计算机」再点是，之后同一台机器不再打扰。
    """
    u, _ = _u32()
    for hwnd in _enum_top():
        if window_class(hwnd) != "#32770":
            continue
        title = window_text(hwnd)
        if "远程桌面" not in title and "Remote Desktop" not in title:
            continue
        kids = _children(hwnd)
        labels = [window_text(k) for k in kids]
        plain = [t.replace("&", "").strip() for t in labels]
        yes = next((k for k, t in zip(kids, plain) if t in ("是(Y)", "Yes", "是")), None)
        has_cert = any("证书" in t or "certificate" in t.lower() for t in labels)
        if yes is None or not has_cert:
            continue
        remember = next((k for k, t in zip(kids, labels) if t.startswith("不再询问")), None)
        if remember is not None:
            u.PostMessageW(remember, BM_SETCHECK, 1, 0)
        u.PostMessageW(yes, BM_CLICK, 0, 0)
        return "已忽略证书警告并继续连接"
    return ""


def watch_prompts(host: str, port: int = 3389, timeout: float = 30.0,
                  stop: threading.Event | None = None,
                  pids: set[int] | None = None, on_note=None) -> str:
    """盯着连接过程：自动处理证书提示，连上就收工。"""
    deadline = time.time() + timeout
    notes: list[str] = []
    while time.time() < deadline:
        if stop is not None and stop.is_set():
            break
        msg = _click_prompts()
        if msg and msg not in notes:
            notes.append(msg)
            if on_note is not None:
                on_note(msg)
        if is_connected(host, port, pids):
            break
        time.sleep(0.5)
    return "；".join(notes)


def close_sessions(pids: set[int] | None = None, host: str = "") -> int:
    """关闭远程桌面窗口：先礼后兵（WM_CLOSE），进程还留着就结束掉。"""
    u, _ = _u32()
    targets = [hwnd for hwnd, _t in rdp_sessions(host, pids)]
    for hwnd in targets:
        u.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    closed = len(targets)
    if closed:
        time.sleep(1.2)
    for pid in (pids or set()):
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, creationflags=0x08000000, timeout=10)
        except Exception:  # noqa: BLE001
            pass
    return closed
