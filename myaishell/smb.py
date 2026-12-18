"""Windows 共享通道（SMB / admin share）。

不支持 SSH 的 Windows 主机（Win10/11、Server 默认都不带 sshd）没有命令行，
但一定开着 445。管理员账号可以访问 ``C$``、``D$`` 这类管理共享，于是文件
管理、拖拽上传下载都能直接走 Windows 自己的重定向器：

  * 建立会话用 ``NetUseAdd``（密码在内存里传给 API，不出现在命令行）；
  * 建好后 ``\\\\主机\\C$`` 就是一个普通路径，读写用 ``os`` / ``ntpath`` 即可；
  * 断开时 ``NetUseDel``，避免把凭据留在系统里。

刻意**不用** ``net use`` 子进程：它的密码只能作为命令行参数传递，任务管理器
和 WMI 里都能看到。``NetUseAdd`` 在少数老环境会失败，此时宁可报错让人看到
真实原因（错误码已翻成中文），也不拿明文密码换一次重试。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import ntpath
import os
import subprocess
import threading

# NetUseAdd 的 struct（USE_INFO_2，level=2）
USE_DISKDEV = 0
USE_WILDCARD = 0xFFFFFFFF

ERR_TEXT = {
    5: "拒绝访问：账号没有权限，或已被安全策略限制",
    53: "找不到网络路径：主机不可达，或 445 端口被防火墙拦下",
    64: "网络名不再可用：目标主机已离线",
    67: "找不到网络名：该共享不存在（可能不是管理员账号）",
    86: "密码不正确",
    87: "参数无效：Windows 共享客户端拒绝了请求",
    1219: "同名服务器已有其它凭据的连接，请先在命令行执行 `net use * /delete /y`",
    1326: "用户名或密码不正确（本地账号请填 主机名\\用户名，或只填用户名）",
    1385: "该账号没有网络登录权限",
    1909: "账号已被锁定",
    2202: "指定的用户名无效",
    2250: "尚未连接到该共享",
    2404: "设备正在使用中，无法断开",
}


class SmbError(Exception):
    """SMB 建连 / 读写失败。"""


class _USE_INFO_2(ctypes.Structure):
    _fields_ = [
        ("ui2_local", wt.LPWSTR),
        ("ui2_remote", wt.LPWSTR),
        ("ui2_password", wt.LPWSTR),
        ("ui2_status", wt.DWORD),
        ("ui2_asg_type", wt.DWORD),
        ("ui2_refcount", wt.DWORD),
        ("ui2_usecount", wt.DWORD),
        ("ui2_username", wt.LPWSTR),
        ("ui2_domainname", wt.LPWSTR),
    ]


def _netapi():
    dll = ctypes.WinDLL("netapi32.dll")
    add = dll.NetUseAdd
    add.argtypes = [wt.LPWSTR, wt.DWORD, ctypes.POINTER(_USE_INFO_2), ctypes.POINTER(wt.DWORD)]
    add.restype = wt.DWORD
    dele = dll.NetUseDel
    dele.argtypes = [wt.LPWSTR, wt.LPWSTR, wt.DWORD]
    dele.restype = wt.DWORD
    return add, dele


def err_text(code: int) -> str:
    return ERR_TEXT.get(code) or f"Windows 错误 {code}"


def net_use_add(unc: str, user: str, password: str, domain: str = "") -> int:
    """建立到 ``\\\\host\\share`` 的会话，返回 0 表示成功。"""
    add, _dele = _netapi()
    info = _USE_INFO_2()
    info.ui2_remote = unc
    info.ui2_password = password
    info.ui2_asg_type = USE_WILDCARD
    info.ui2_username = user
    info.ui2_domainname = domain or None
    parm = wt.DWORD(0)
    return int(add(None, 2, ctypes.byref(info), ctypes.byref(parm)))


def net_use_del(unc: str, force: bool = False) -> int:
    _add, dele = _netapi()
    return int(dele(None, unc, 1 if force else 0))


def net_use_add_cli(unc: str, user: str, password: str) -> tuple[int, str]:
    """已弃用：``net use`` 只能把密码放在命令行上，现在一律走 :func:`net_use_add`。

    保留函数只为兼容旧脚本；传入密码时直接返回失败，避免误用。
    """
    return -1, "已停用 net use 兜底（密码会出现在命令行上）；请检查 NetUseAdd 的返回码"


def shares_of(host: str) -> list[str]:
    """列出主机上的共享名（``net view``），用于管理共享被改名时兜底。"""
    try:
        p = subprocess.run(
            ["net", "view", f"\\\\{host}"], capture_output=True, text=True,
            encoding="mbcs", errors="replace", creationflags=0x08000000, timeout=20,
        )
    except Exception:  # noqa: BLE001
        return []
    names = []
    for line in (p.stdout or "").splitlines():
        head = line.strip()
        if not head or head.startswith("-") or "Disk" not in line:
            continue
        name = head.split()[0]
        if name not in names:
            names.append(name)
    return names


class SmbShare:
    """一个 Windows 管理共享的挂载状态。"""

    def __init__(self, host: str, user: str, password: str):
        self.host = host
        self.user = user or ""
        self.password = password or ""
        self.unc = ""            # \\host\C$
        self.root = ""           # 目标主机上的 C:\ 对应的 UNC 根
        self._mounted: list[str] = []
        self._lock = threading.RLock()
        self.last_error = ""

    # ------------------------------------------------------------------ 连接
    def _auth_pairs(self) -> list[tuple[str, str]]:
        """本地账号用「主机名做域」，域账号用「域\\用户」；两种都试一遍。"""
        pairs: list[tuple[str, str]] = []
        user = self.user
        if "\\" in user:
            dom, _, name = user.partition("\\")
            pairs.append((name, dom))
            pairs.append((user, ""))
        else:
            pairs.append((user, self.host))
            pairs.append((user, ""))
            pairs.append((f"{self.host}\\{user}", ""))
        return pairs

    def _try_mount(self, unc: str) -> bool:
        errors = []
        for user, domain in self._auth_pairs():
            # 清掉可能残留的同名连接，否则会报 1219
            net_use_del(unc, force=True)
            code = net_use_add(unc, user, self.password, domain)
            if code == 0 and self._probe(unc):
                self._mounted.append(unc)
                return True
            errors.append(f"{domain or '本机'}\\{user}: {err_text(code)}")
        self.last_error = "；".join(errors[:3])
        return False

    @staticmethod
    def _probe(unc: str) -> bool:
        try:
            with os.scandir(unc) as it:
                next(it, None)
            return True
        except OSError:
            return False

    def mount(self) -> str:
        """按 C$ → D$ → E$ → 其它共享 的顺序尝试，返回 UNC 根。"""
        with self._lock:
            for share in ("C$", "D$", "E$"):
                unc = f"\\\\{self.host}\\{share}"
                if self._try_mount(unc):
                    self.unc, self.root = unc, unc
                    try:
                        from . import oplog
                        oplog.write(self.host, "SMB", "连接共享", unc, "成功")
                    except Exception:
                        pass
                    return unc
            for share in shares_of(self.host):
                if share.endswith("$") and share.upper() not in ("C$", "D$", "E$"):
                    unc = f"\\\\{self.host}\\{share}"
                    if self._try_mount(unc):
                        self.unc, self.root = unc, unc
                        try:
                            from . import oplog
                            oplog.write(self.host, "SMB", "连接共享", unc, "成功")
                        except Exception:
                            pass
                        return unc
        hint = ""
        if self.last_error:
            hint = f"（{self.last_error}）"
        raise SmbError(
            "无法通过 Windows 共享访问该主机" + hint +
            "。确认账号是管理员（能访问 C$）、445 端口未被防火墙拦截，"
            "且没有用其它账号连过这台机器（可在本机执行 `net use * /delete /y` 后再试）。"
        )

    def unmount(self) -> None:
        with self._lock:
            for unc in self._mounted:
                net_use_del(unc, force=True)
                try:
                    from . import oplog
                    oplog.write(self.host, "SMB", "断开共享", unc, "完成")
                except Exception:
                    pass
            self._mounted.clear()
            self.unc = ""
            self.root = ""

    @property
    def mounted(self) -> bool:
        return bool(self.root)

    # ------------------------------------------------------------------ 路径
    @staticmethod
    def _norm(path: str) -> str:
        """规整 UNC 路径：统一反斜杠，去掉多余尾随反斜杠（``\\\\h\\C$\\`` → ``\\\\h\\C$``）。"""
        out = ntpath.normpath(path)
        if len(out) > 2 and out.endswith("\\"):
            out = out.rstrip("\\")
        return out

    def to_unc(self, path: str) -> str:
        """把 ``C:\\Users`` / ``/Users`` / 相对路径 统一成 UNC 路径。"""
        if not path:
            return self.root
        p = path.replace("/", "\\")
        if p.startswith("\\\\"):
            return self._norm(p)
        m = p.split("\\", 1)
        if len(m[0]) == 2 and m[0][1] == ":" and m[0][0].isalpha():
            drive = m[0][0].upper()
            rest = m[1] if len(m) > 1 else ""
            base = self.root
            if not base.upper().endswith("\\" + drive + "$"):
                base = f"\\\\{self.host}\\{drive}$"
            return self._norm(f"{base}\\{rest}" if rest else base)
        if p.startswith("\\"):
            p = p.lstrip("\\")
        return self._norm(f"{self.root}\\{p}")

    def dirname(self, path: str) -> str:
        p = self.to_unc(path)
        if p.upper() == self.root.upper():
            return self.root
        parent = ntpath.dirname(p)
        return self._norm(parent) if parent else self.root

    def join(self, base: str, *names: str) -> str:
        out = self.to_unc(base)
        for n in names:
            out = ntpath.join(out, n)
        return out

    def basename(self, path: str) -> str:
        return ntpath.basename(self.to_unc(path))
