"""Windows 主机会话：远程桌面（RDP）+ 共享文件（SMB）。

Windows 默认不带 sshd，因此这类主机没有可用的命令行。这里用两条系统自带的
通道把它接进 MyAIShell：

  * **远程桌面**：``mstsc`` + 预填好账号密码的 .rdp 文件，一键拉起；
  * **文件**：管理员共享 ``\\\\主机\\C$``，上传下载就是本地文件复制，还顺带
    支持整目录（拖拽文件夹直接传）。

命令行相关的方法保留但直接抛 :class:`WindowsNoShell`，让上层给出明确提示，
而不是抛一个看不懂的 AttributeError。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import ntpath
import os
import shutil
import threading
import time

from . import rdp
from .smb import ERR_TEXT, SmbError, SmbShare


class WindowsNoShell(Exception):
    """该主机没有可用的命令行通道。"""


class RdpError(Exception):
    """远程桌面操作失败。"""


# ---------------------------------------------------------------- 系统信息
class _VS_FIXEDFILEINFO(ctypes.Structure):
    _fields_ = [
        ("dwSignature", wt.DWORD), ("dwStrucVersion", wt.DWORD),
        ("dwFileVersionMS", wt.DWORD), ("dwFileVersionLS", wt.DWORD),
        ("dwProductVersionMS", wt.DWORD), ("dwProductVersionLS", wt.DWORD),
        ("dwFileFlagsMask", wt.DWORD), ("dwFileFlags", wt.DWORD),
        ("dwFileOS", wt.DWORD), ("dwFileType", wt.DWORD),
        ("dwFileSubtype", wt.DWORD), ("dwFileDateMS", wt.DWORD), ("dwFileDateLS", wt.DWORD),
    ]


def file_version(path: str) -> tuple[int, int, int, int]:
    """读任意路径（含 UNC）上 PE 文件的版本号，失败返回 (0,0,0,0)。"""
    try:
        v = ctypes.WinDLL("version.dll")
        v.GetFileVersionInfoSizeW.argtypes = [wt.LPCWSTR, ctypes.POINTER(wt.DWORD)]
        v.GetFileVersionInfoSizeW.restype = wt.DWORD
        v.GetFileVersionInfoW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p]
        v.VerQueryValueW.argtypes = [ctypes.c_void_p, wt.LPCWSTR,
                                     ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wt.UINT)]
        dummy = wt.DWORD(0)
        size = v.GetFileVersionInfoSizeW(path, ctypes.byref(dummy))
        if not size:
            return (0, 0, 0, 0)
        buf = ctypes.create_string_buffer(size)
        if not v.GetFileVersionInfoW(path, 0, size, buf):
            return (0, 0, 0, 0)
        ptr = ctypes.c_void_p()
        length = wt.UINT()
        if not v.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return (0, 0, 0, 0)
        info = ctypes.cast(ptr, ctypes.POINTER(_VS_FIXEDFILEINFO)).contents
        ms, ls = info.dwFileVersionMS, info.dwFileVersionLS
        return (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
    except Exception:  # noqa: BLE001
        pass
    return (0, 0, 0, 0)


def version_name(major: int, minor: int, build: int) -> str:
    """把 6.3.9600 这类版本号翻成人话。"""
    if major == 0:
        return ""
    if major == 6:
        table = {1: "Windows 7 / Server 2008 R2", 2: "Windows 8 / Server 2012",
                 3: "Windows 8.1 / Server 2012 R2"}
        return table.get(minor, f"Windows {major}.{minor}")
    if major == 10:
        if build >= 22000:
            return "Windows 11"
        if build >= 17763 and build < 22000 and build >= 20348:
            return "Server 2022"
        return "Windows 10 / Server 2016+"
    return f"Windows {major}.{minor}"


class _WKSTA_INFO_100(ctypes.Structure):
    _fields_ = [
        ("wki100_platform_id", wt.DWORD), ("wki100_computername", wt.LPWSTR),
        ("wki100_langroup", wt.LPWSTR), ("wki100_ver_major", wt.DWORD),
        ("wki100_ver_minor", wt.DWORD),
    ]


def remote_computer_name(host: str) -> str:
    """远程计算机名（走 netapi，失败就用 IP）。"""
    try:
        netapi = ctypes.WinDLL("netapi32.dll")
        buf = ctypes.c_void_p()
        rc = netapi.NetWkstaGetInfo(wt.LPCWSTR("\\\\" + host), 100, ctypes.byref(buf))
        if rc != 0 or not buf:
            return ""
        try:
            info = ctypes.cast(buf, ctypes.POINTER(_WKSTA_INFO_100)).contents
            return info.wki100_computername or ""
        finally:
            netapi.NetApiBufferFree(buf)
    except Exception:  # noqa: BLE001
        return ""


def _friendly(exc: OSError, path: str = "") -> str:
    code = getattr(exc, "winerror", None) or 0
    text = ERR_TEXT.get(code)
    if text:
        return f"{text}（{path}）" if path else text
    return f"{exc}"


class WindowsSession:
    """一个 Windows 主机：SMB 文件通道 + 可选的 RDP 窗口。"""

    system = "windows"
    remote_style = "windows"
    supports_dir = True

    def __init__(self, host: str, username: str, password: str,
                 rdp_port: int = 3389, timeout: float = 10.0, rdp_open: bool = True):
        self.host = host
        self.username = username or ""
        self.password = password or ""
        self.user = self.username
        self.rdp_port = int(rdp_port or 3389)
        self.rdp_open = bool(rdp_open)
        self.timeout = timeout
        self.share = SmbShare(host, username, password)
        self.root = ""                    # \\host\C$
        self.cwd = ""
        self.file_error = ""              # 共享连不上时的原因（远程桌面仍可用）
        self.computer = host
        self.os_build = (0, 0, 0, 0)
        self.os_name = ""
        self._rdp_proc = None
        self._rdp_before: set[int] = set()
        self.rdp_fullscreen = False       # 当前窗口是全屏还是固定尺寸窗口
        self._cert_stop = threading.Event()
        self._cert_notes: list[str] = []
        self._lock = threading.RLock()
        self.last_rdp_error = ""

    # ------------------------------------------------------------------ 连接
    def connect(self) -> str:
        """连共享（可选）并采集系统信息。

        共享连不上不影响远程桌面：非管理员账号访问不了 C$ 是常事，
        这时把原因记在 ``file_error`` 里，界面只在「文件」页提示，
        远程桌面照常可用。
        """
        self.file_error = ""
        try:
            self.root = self.share.mount()
        except SmbError as exc:
            self.file_error = str(exc)
            self.root = ""
            if not self.rdp_open:
                raise
        if self.root:
            self.cwd = self._pick_home()
        else:
            self.cwd = f"\\\\{self.host}"
        self.computer = remote_computer_name(self.host) or self.host
        if self.root:
            self.os_build = file_version(self.share.join(self.root, "Windows\\System32\\kernel32.dll"))
        self.os_name = version_name(*self.os_build[:3])
        parts = [self.os_name or "Windows"]
        if self.computer and self.computer != self.host:
            parts.append(self.computer)
        parts.append(self.root or "仅远程桌面（共享不可用）")
        return " · ".join(parts)

    def _pick_home(self) -> str:
        candidates = []
        if self.username:
            candidates.append(f"Users\\{self.username}")
        candidates += ["Users\\Public", ""]
        for sub in candidates:
            path = self.share.join(self.root, sub) if sub else self.root
            try:
                if os.path.isdir(path):
                    return path
            except OSError:
                continue
        return self.root

    def close(self) -> None:
        self._cert_stop.set()
        self.share.unmount()
        self.cwd = ""

    @property
    def alive(self) -> bool:
        return self.share.mounted

    # ------------------------------------------------------- 命令行（不支持）
    def run(self, cmd: str, timeout: float = 60.0, on_chunk=None, **_kw):
        raise WindowsNoShell(
            "该主机是 Windows 且没有可用的 SSH 服务，MyAIShell 不提供命令行。"
            "请用「远程桌面」页操作，或用「文件」页传文件。"
        )

    def run_with_password(self, cmd: str, ask_password, timeout: float = 180.0, on_chunk=None):
        raise WindowsNoShell("该主机没有命令行通道，无法执行需要密码的命令。")

    def run_interactive(self, cmd: str, timeout: float = 1800.0, on_chunk=None):
        raise WindowsNoShell("该主机没有命令行通道，无法执行交互式命令。")

    @property
    def busy(self) -> bool:
        return False

    @property
    def interactive(self) -> bool:
        return False

    def send_input(self, line: str) -> None:
        raise WindowsNoShell("该主机没有命令行通道。")

    def send_keys(self, data: str) -> None:
        raise WindowsNoShell("该主机没有命令行通道。")

    def finish_interactive(self) -> None:
        return None

    def home_dir(self) -> str:
        return self.cwd or self.root

    def _need_root(self) -> None:
        """共享没连上时，文件操作统一给出人话错误，而不是抛 NoneType 之类。"""
        if not self.root:
            raise OSError(self.file_error or
                          "文件共享不可用：账号可能不是管理员（访问不了 C$），或 445 端口被拦截。")

    def normalize(self, path: str) -> str:
        return self.share.to_unc(path or self.cwd)

    # ------------------------------------------------------------ 路径工具
    def join(self, base: str, *names: str) -> str:
        return self.share.join(base, *names)

    def dirname(self, path: str) -> str:
        return self.share.dirname(path)

    def basename(self, path: str) -> str:
        return self.share.basename(path)

    # ------------------------------------------------------------ 文件浏览
    def listdir(self, path: str) -> list[dict]:
        self._need_root()
        target = self.share.to_unc(path or self.cwd or self.root)
        out: list[dict] = []
        try:
            with os.scandir(target) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    out.append({
                        "name": entry.name,
                        "path": ntpath.normpath(entry.path),
                        "is_dir": is_dir,
                        "is_link": False,
                        "size": 0 if is_dir else st.st_size,
                        "mtime": st.st_mtime * 1000,
                        "perm": "drwxr-xr-x" if is_dir else "-rw-r--r--",
                    })
        except OSError as exc:
            raise OSError(_friendly(exc, target)) from exc
        out.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
        return out

    def mkdir(self, path: str) -> None:
        self._need_root()
        target = self.share.to_unc(path)
        try:
            os.makedirs(target, exist_ok=False)
        except FileExistsError:
            raise OSError(f"目录已存在：{target}") from None
        except OSError as exc:
            raise OSError(_friendly(exc, target)) from exc

    def rename(self, old: str, new: str) -> None:
        self._need_root()
        src, dst = self.share.to_unc(old), self.share.to_unc(new)
        try:
            os.rename(src, dst)
        except OSError as exc:
            raise OSError(_friendly(exc, src)) from exc

    def remove(self, path: str, is_dir: bool) -> None:
        self._need_root()
        target = self.share.to_unc(path)
        try:
            if is_dir:
                shutil.rmtree(target, ignore_errors=False)
            else:
                os.remove(target)
        except OSError as exc:
            raise OSError(_friendly(exc, target)) from exc

    def read_text(self, path: str, limit: int = 200000) -> str:
        self._need_root()
        target = self.share.to_unc(path)
        try:
            with open(target, "rb") as fh:
                return fh.read(limit).decode("utf-8", "replace")
        except OSError as exc:
            raise OSError(_friendly(exc, target)) from exc

    # ------------------------------------------------------------ 传输
    @staticmethod
    def _copy_file(src: str, dst: str, progress=None) -> int:
        total = 0
        try:
            total = os.path.getsize(src)
        except OSError:
            total = 0
        done = 0
        os.makedirs(ntpath.dirname(dst) or ".", exist_ok=True)
        with open(src, "rb") as fi, open(dst, "wb") as fo:
            while True:
                chunk = fi.read(1024 * 1024)
                if not chunk:
                    break
                fo.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total or done)
        return done

    def upload(self, local: str, remote: str, progress=None) -> None:
        """本地上传：文件直接复制，目录递归复制到远端目录下。"""
        self._need_root()
        try:
            if os.path.isdir(local):
                self._copy_tree(local, self.share.to_unc(remote), progress)
            else:
                self._copy_file(local, self.share.to_unc(remote), progress)
        except OSError as exc:
            raise OSError(_friendly(exc, local)) from exc

    def download(self, remote: str, local: str, progress=None) -> None:
        self._need_root()
        src = self.share.to_unc(remote)
        try:
            if os.path.isdir(src):
                self._copy_tree(src, local, progress)
            else:
                self._copy_file(src, local, progress)
        except OSError as exc:
            raise OSError(_friendly(exc, src)) from exc

    def _copy_tree(self, src_dir: str, dst_dir: str, progress=None) -> None:
        """递归复制目录内容到 ``dst_dir``（dst 就是最终目录，不再套一层名字）。"""
        base = dst_dir
        os.makedirs(base, exist_ok=True)
        files = []
        for root, _dirs, names in os.walk(src_dir):
            for n in names:
                files.append((os.path.join(root, n),
                              os.path.join(base, os.path.relpath(os.path.join(root, n), src_dir))))
        total = len(files)
        for idx, (s, d) in enumerate(files, 1):
            os.makedirs(ntpath.dirname(d), exist_ok=True)
            self._copy_file(s, d)
            if progress:
                progress(idx, total)

    # ------------------------------------------------------------ 远程桌面
    def own_pids(self) -> set[int]:
        """本次由 MyAIShell 拉起的 mstsc 进程（启动前的那些不算）。"""
        try:
            return rdp.mstsc_pids() - self._rdp_before
        except Exception:  # noqa: BLE001
            return set()

    def rdp_running(self) -> bool:
        # 先看 TCP：一次系统调用，最便宜也最准
        if rdp.is_connected(self.host, self.rdp_port):
            return True
        if self._rdp_proc is not None and self._rdp_proc.poll() is None:
            return True
        if self._rdp_proc is None and not self._rdp_before:
            return False        # 这里没启动过，不用去枚举窗口
        return bool(rdp.rdp_sessions(pids=self.own_pids()))

    def open_rdp(self, fullscreen: bool = True, clipboard: bool = True,
                 ignore_cert: bool = True) -> str:
        """拉起远程桌面窗口，返回一句可展示的说明。

        默认全屏、默认自动处理证书警告——界面上不再提供这两个开关。
        """
        with self._lock:
            if self.rdp_running():
                return "远程桌面已经在运行"
            self.last_rdp_error = ""
            self._rdp_before = rdp.mstsc_pids()
            self._cert_notes = []
            # 凭据先进凭据管理器，mstsc 连上后立刻删；失败也能继续（mstsc 会自己弹密码框）
            rc, out = rdp.store_credential(self.host, self.username, self.password)
            if rc != 0:
                self.last_rdp_error = out or f"写入凭据失败（{rc}）"
            try:
                self._rdp_proc = rdp.launch(self.host, self.rdp_port, fullscreen=fullscreen)
            except Exception as exc:  # noqa: BLE001
                rdp.forget_credential(self.host)
                raise RdpError(f"启动远程桌面失败：{exc}") from exc
            if ignore_cert:
                self._cert_stop.clear()
                threading.Thread(
                    target=self._watch_connect, name="rdp-watch", daemon=True
                ).start()
            else:
                threading.Thread(target=self._drop_credential_later, daemon=True).start()
            self.rdp_fullscreen = bool(fullscreen)
            try:
                from . import oplog
                oplog.write(self.host, "远程桌面", "打开远程桌面",
                            f"port={self.rdp_port} user={self.username}", "已发起")
            except Exception:
                pass
        return f"已打开 {self.host}:{self.rdp_port} 的远程桌面（{'全屏' if fullscreen else '窗口模式'}）"

    def _watch_connect(self) -> None:
        try:
            rdp.watch_prompts(self.host, self.rdp_port, timeout=45.0,
                              stop=self._cert_stop, pids=self.own_pids() or None,
                              on_note=self._cert_notes.append)
        finally:
            rdp.forget_credential(self.host)

    def _drop_credential_later(self) -> None:
        time.sleep(8)
        rdp.forget_credential(self.host)

    @property
    def cert_note(self) -> str:
        return "；".join(self._cert_notes)

    def close_rdp(self) -> str:
        with self._lock:
            self._cert_stop.set()
            pids = self.own_pids()
            closed = rdp.close_sessions(pids, self.host)
            rdp.forget_credential(self.host)
            self._rdp_proc = None
            try:
                from . import oplog
                oplog.write(self.host, "远程桌面", "关闭远程桌面",
                            f"closed={closed} pids={len(pids)}", "完成")
            except Exception:
                pass
            return "已关闭远程桌面" if (closed or pids) else "没有找到正在运行的远程桌面窗口"

    def reopen_rdp(self, fullscreen: bool, ignore_cert: bool = True,
                   wait: float = 12.0) -> str:
        """关掉当前窗口，再按指定模式重开一次。

        窗口模式（``mstsc /w /h``）的客户端没法就地切成全屏——这是 mstsc 自己的
        限制，只能重开。服务器上的桌面会话不会因此消失：重连后回到原来的桌面，
        正在运行的程序都还在。
        """
        with self._lock:
            if self.rdp_running():
                self.close_rdp()
            deadline = time.time() + wait
            while time.time() < deadline:
                if not rdp.is_connected(self.host, self.rdp_port):
                    break
                time.sleep(0.3)
            if rdp.is_connected(self.host, self.rdp_port):
                raise RdpError("旧的远程桌面窗口还没断开，稍等一下再点「切换全屏」")
            return self.open_rdp(fullscreen=fullscreen, ignore_cert=ignore_cert)

    # ------------------------------------------------------------ 其它
    def info_text(self) -> str:
        bits = [self.os_name or "Windows"]
        if self.computer and self.computer != self.host:
            bits.append(f"计算机名 {self.computer}")
        if self.os_build[0]:
            bits.append(f"版本 {'.'.join(str(x) for x in self.os_build[:3])}")
        return " · ".join(bits)
