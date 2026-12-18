"""Windows 主机模式测试：系统自动判定 / RDP 配置 / SMB 文件通道 / 拖拽 / 界面切换。

运行：
    .venv\\Scripts\\python.exe -u tests\\test_windows_mode.py

真实主机联调（可选，需要环境变量，不写进代码）：
    set MYSHELL_WIN_HOST=10.0.50.31
    set MYSHELL_WIN_USER=administrator
    set MYSHELL_WIN_PASS=***
    .venv\\Scripts\\python.exe -u tests\\test_windows_mode.py --live
"""
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_win_"))
os.environ["MYSHELL_HOME"] = str(HOME)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ctypes  # noqa: E402

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell import probe as probe_mod  # noqa: E402
from myaishell import rdp as rdp_mod  # noqa: E402
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.files_panel import REMOTE_MIME, FilePanel, _Paths  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402
from myaishell.windows_session import (  # noqa: E402
    WindowsNoShell,
    WindowsSession,
    version_name,
)

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


def wait_for(pred, seconds=5.0):
    end = time.time() + seconds
    app = QApplication.instance()
    while time.time() < end:
        if app is not None:
            app.processEvents()
        if pred():
            return True
        time.sleep(0.02)
    return pred()


class FakeShare:
    """把 `\\\\HOST\\C$` 映射到本地临时目录，避免测试真的去连 445。"""

    def __init__(self, root):
        self.root = str(root)
        self.unc = "\\\\HOST\\C$"
        self._mounted = True

    def mount(self):
        return self.root

    def unmount(self):
        self._mounted = False

    @property
    def mounted(self):
        return self._mounted

    def to_unc(self, path):
        p = (path or "").replace("/", "\\")
        if p.upper().startswith(self.root.upper()):
            return p                      # 已经是"UNC"（测试里就是真实路径）
        prefix = self.unc
        if p.upper().startswith(prefix.upper()):
            rest = p[len(prefix):].lstrip("\\")
        elif len(p) > 1 and p[1] == ":":
            rest = p[3:] if len(p) > 2 else ""
        else:
            rest = p.lstrip("\\")
        return os.path.join(self.root, rest) if rest else self.root

    def dirname(self, path):
        p = self.to_unc(path).rstrip("\\")
        if p == self.root:
            return self.root
        return os.path.dirname(p) or self.root

    def join(self, base, *names):
        out = self.to_unc(base)
        for n in names:
            out = os.path.join(out, n)
        return out

    def basename(self, path):
        return os.path.basename(self.to_unc(path).rstrip("\\"))


def make_win_session(root):
    sess = WindowsSession("10.0.50.31", "administrator", "x", rdp_port=3389)
    sess.share = FakeShare(root)
    sess.root = str(root)
    sess.cwd = str(root)
    return sess


# ---------------------------------------------------------------- [1] 系统判定
print("[1] 连接前自动判定系统类型（不新增系统选项）")
_orig_banner = probe_mod.read_ssh_banner
_orig_tcp = probe_mod.tcp_open


def fake_probe(banner, open_ports):
    probe_mod.read_ssh_banner = lambda host, port, timeout=1.5: banner
    probe_mod.tcp_open = lambda host, port, timeout=1.2: int(port) in open_ports


fake_probe("SSH-2.0-OpenSSH_8.9p1 Ubuntu-3ubuntu0.6", {22, 3389})
info = probe_mod.probe("h", 22)
check("Linux 的 SSH banner → linux", info.system == "linux", info.system)
check("判定依据可展示", "OpenSSH_8.9" in info.summary(), info.summary())

fake_probe("SSH-2.0-OpenSSH_for_Windows_8.6", {22, 3389, 445})
info = probe_mod.probe("h", 22)
check("Windows 版 OpenSSH → windows", info.system == "windows", info.system)

fake_probe("", {3389, 445})
info = probe_mod.probe("h", 22)
check("没有 SSH 但 3389/445 通 → windows", info.system == "windows", info.system)
check("端口状态写进说明", "3389 开放" in info.describe(), info.describe())

fake_probe("", set())
info = probe_mod.probe("h", 22)
check("全都不通 → unknown", info.system == "unknown", info.system)
check("unknown 的说明里有全部端口", "SSH、远程桌面、共享端口都不通" in info.summary(), info.summary())

# 用户把「端口」填成 3389：以前会读 3389 回的那段二进制当 banner → 误判 linux
# → paramiko 在 3389 上握手 → 报「SSH 握手失败：No existing session」
fake_probe("\x03\x00\x00\x13\x0e\xd0\x00\x00\x124\x00\x01\x08\x00\x0b\x00\x00\x00", {3389, 445})
info = probe_mod.probe("h", 3389)
check("端口填 3389 仍判为 Windows", info.system == "windows", info.system)
check("端口填错被标记出来", info.port_is_rdp is True, info.port_is_rdp)
check("端口填错有补救提示", "改回 SSH 端口" in info.port_advice(), info.port_advice())
check("端口说明不再谎报 SSH 不通", "远程桌面端口" in info.describe(), info.describe())

fake_probe("", set())
info = probe_mod.probe("h", 3389)
check("3389 填错且端口不通 → unknown 也带端口提示", info.system == "unknown"
      and "改回 SSH 端口" in info.port_advice(), info.summary())

# 只有以 SSH- 开头的才算 banner；RDP 端口回的是二进制，不能当 SSH 服务
probe_mod.read_ssh_banner = _orig_banner   # 上面打桩过，这里先还原再测真实现
probe_mod.tcp_open = _orig_tcp

import socket as _socket  # noqa: E402
import threading as _threading  # noqa: E402


def _rdp_like_server(payload: bytes):
    srv = _socket.socket()
    srv.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def serve():
        try:
            conn, _ = srv.accept()
            conn.sendall(payload)
            conn.close()
        except OSError:
            pass
        finally:
            srv.close()

    _threading.Thread(target=serve, daemon=True).start()
    return srv.getsockname()[1]


_port = _rdp_like_server(b"\x03\x00\x00\x13\x0e\xd0\x00\x00\x124\x00\x01\x08\x00\x0b\x00\x00\x00")
check("RDP 的二进制响应不算 SSH banner",
      probe_mod.read_ssh_banner("127.0.0.1", _port, 2.0) == "",
      probe_mod.read_ssh_banner("127.0.0.1", _port, 2.0))
_port = _rdp_like_server(b"SSH-2.0-OpenSSH_8.9p1 Ubuntu-3\r\n")
check("真正的 SSH banner 正常返回", "OpenSSH_8.9" in probe_mod.read_ssh_banner("127.0.0.1", _port, 2.0),
      probe_mod.read_ssh_banner("127.0.0.1", _port, 2.0))

check("版本号翻译：6.3 → 2012 R2", "2012 R2" in version_name(6, 3, 9600), version_name(6, 3, 9600))
check("版本号翻译：10.0.22631 → 11", version_name(10, 0, 22631) == "Windows 11", version_name(10, 0, 22631))

# ---------------------------------------------------------------- [2] 远程桌面
print("\n[2] 远程桌面：凭据预置 + mstsc 直连参数")
check("mstsc 存在于系统目录", os.path.exists(rdp_mod.mstsc_path())
      and rdp_mod.mstsc_path().lower().endswith("mstsc.exe"), rdp_mod.mstsc_path())

calls = []
_orig_popen = rdp_mod.subprocess.Popen


class _FakeProc:
    pid = 4321

    def poll(self):
        return None


rdp_mod.subprocess.Popen = lambda args, **kw: (calls.append((args, kw)), _FakeProc())[1]
rdp_mod.launch("10.0.50.31", 3389, fullscreen=False)
rdp_mod.launch("10.0.50.31", 3389, fullscreen=True)
rdp_mod.subprocess.Popen = _orig_popen
args_win, _kw = calls[0]
args_full, _kw2 = calls[1]
check("窗口模式带 /v:主机:端口", "/v:10.0.50.31:3389" in args_win, args_win)
check("窗口模式带 /w 与 /h", any(a.startswith("/w:") for a in args_win)
      and any(a.startswith("/h:") for a in args_win), args_win)
check("全屏模式带 /f", "/f" in args_full, args_full)
check("启动时不把密码放进命令行",
      not any("pw" in a or "pass" in a.lower() for a in args_win), args_win)

# 凭据用 CredWriteW 直接写，全程不产生子进程（密码不会出现在命令行上）
seen_cmds = []
_orig_run = rdp_mod.subprocess.run


def _fake_run(cmd, **kw):
    seen_cmds.append(list(cmd))

    class _R:
        returncode = 0
        stdout = "命令成功完成"
        stderr = ""

    return _R()


rdp_mod.subprocess.run = _fake_run
rc, out = rdp_mod.store_credential("10.0.50.31", "administrator", "pw!123")
rdp_mod.subprocess.run = _orig_run
check("凭据写入成功返回 0", rc == 0, (rc, out))
check("写凭据不拉起子进程（密码不进命令行）", seen_cmds == [], seen_cmds)
check("凭据确实落进了凭据管理器", rdp_mod.credential_exists("10.0.50.31"))
check("凭据目标名是 TERMSRV/主机", rdp_mod.cred_target("10.0.50.31") == "TERMSRV/10.0.50.31",
      rdp_mod.cred_target("10.0.50.31"))
check("空密码不写凭据也能返回成功", rdp_mod.store_credential("10.0.50.31", "a", "") == (0, ""))

rdp_mod.forget_credential("10.0.50.31")
check("连上后删除临时凭据", not rdp_mod.credential_exists("10.0.50.31"))

rows = rdp_mod.tcp_rows()
check("能读本机 TCP 连接表", isinstance(rows, list), type(rows))
check("没连过的端口判为未连接", rdp_mod.is_connected("10.0.50.31", 1) is False)

# ---------------------------------------------------------------- [3] SMB 文件通道
print("\n[3] 共享文件通道（SMB）的读写")
root = Path(tempfile.mkdtemp(prefix="myshell_smb_"))
(root / "Users" / "administrator").mkdir(parents=True)
(root / "Users" / "administrator" / "desktop.txt").write_text("hello", encoding="utf-8")
(root / "Windows" / "System32").mkdir(parents=True)
sess = make_win_session(root)

entries = sess.listdir("")
names = [e["name"] for e in entries]
check("列目录：目录排在文件前", names[0] == "Users", names)
check("列目录能拿到根下的目录", set(names) >= {"Users", "Windows"}, names)

sess.cwd = sess.share.join(sess.root, "Users", "administrator")
sub = sess.listdir(sess.cwd)
check("列目录能拿到文件", any(e["name"] == "desktop.txt" for e in sub), [e["name"] for e in sub])
file_entry = next(e for e in sub if e["name"] == "desktop.txt")
check("目录项带大小/时间/权限", file_entry["size"] > 0 and file_entry["mtime"] > 0
      and file_entry["perm"].startswith("-"), file_entry)
check("目录项 is_dir 正确", next(e for e in entries if e["name"] == "Users")["is_dir"] is True)
check("home 目录能定位到用户目录", os.path.basename(sess.cwd) == "administrator", sess.cwd)

sess.mkdir(sess.share.join(sess.root, "Users", "administrator", "newdir"))
check("新建目录", os.path.isdir(root / "Users" / "administrator" / "newdir"))

src = Path(tempfile.mkdtemp(prefix="myshell_up_")) / "up.txt"
src.write_bytes(b"x" * 4096)
seen = []
dst = sess.share.join(sess.root, "Users", "administrator", "up.txt")
sess.upload(str(src), dst, progress=lambda d, t: seen.append((d, t)))
check("上传文件落地", (root / "Users" / "administrator" / "up.txt").read_bytes() == b"x" * 4096)
check("上传有进度回调", seen and seen[-1][0] == 4096, seen[-3:])

back = Path(tempfile.mkdtemp(prefix="myshell_dn_")) / "back.txt"
sess.download(dst, str(back))
check("下载回来内容一致", back.read_bytes() == b"x" * 4096)

tree_src = Path(tempfile.mkdtemp(prefix="myshell_tree_")) / "folder"
(tree_src / "sub").mkdir(parents=True)
(tree_src / "sub" / "inner.txt").write_text("in", encoding="utf-8")
(tree_src / "a.txt").write_text("a", encoding="utf-8")
sess.upload(str(tree_src), sess.share.join(sess.root, "Users", "administrator", "folder"))
check("整目录上传（含子目录）",
      (root / "Users" / "administrator" / "folder" / "sub" / "inner.txt").exists()
      and (root / "Users" / "administrator" / "folder" / "a.txt").exists())

sess.rename(dst, sess.share.join(sess.root, "Users", "administrator", "renamed.txt"))
check("重命名", (root / "Users" / "administrator" / "renamed.txt").exists())

sess.remove(sess.share.join(sess.root, "Users", "administrator", "renamed.txt"), False)
check("删除文件", not (root / "Users" / "administrator" / "renamed.txt").exists())
sess.remove(sess.share.join(sess.root, "Users", "administrator", "newdir"), True)
check("删除目录", not (root / "Users" / "administrator" / "newdir").exists())

check("路径：C:\\Temp → 共享根下", sess.share.to_unc("C:\\Temp") == os.path.join(sess.root, "Temp"),
      sess.share.to_unc("C:\\Temp"))
check("上级目录停在根", sess.dirname(sess.root) == sess.root, sess.dirname(sess.root))
check("上级目录退回上一级",
      sess.dirname(sess.share.join(sess.root, "Users")) == sess.root,
      sess.dirname(sess.share.join(sess.root, "Users")))

try:
    sess.run("dir")
    check("Windows 会话拒绝命令行", False, "没有抛异常")
except WindowsNoShell as exc:
    check("Windows 会话拒绝命令行并给出说明", "远程桌面" in str(exc), str(exc))

sess.close()
check("断开后共享被卸载", sess.share.mounted is False)

# ---------------------------------------------------------------- [4] 拖拽
print("\n[4] 拖拽上传 / 下载与路径适配")
app = QApplication.instance() or QApplication([])
app.setStyleSheet(QSS)

root2 = Path(tempfile.mkdtemp(prefix="myshell_drag_"))
(root2 / "Users").mkdir()
sess2 = make_win_session(root2)
panel = FilePanel(lambda: sess2)
panel.remote_path = sess2.root

drop_dir = Path(tempfile.mkdtemp(prefix="myshell_drop_"))
(drop_dir / "dropped.txt").write_text("drop", encoding="utf-8")
panel._on_drop_files([str(drop_dir / "dropped.txt")])
ok = wait_for(lambda: (root2 / "dropped.txt").exists() and not panel._busy)
check("拖文件到远程栏 → 上传到当前目录", ok, list(root2.iterdir()))

# 拖文件夹（Windows 会话支持整目录）
(drop_dir / "sub").mkdir()
(drop_dir / "sub" / "x.txt").write_text("x", encoding="utf-8")
panel._on_drop_files([str(drop_dir / "sub")])
check("拖文件夹到远程栏 → 递归上传",
      wait_for(lambda: (root2 / "sub" / "x.txt").exists() and not panel._busy),
      list(root2.iterdir()))

paths = _Paths(sess2)
check("Windows 路径拼接用反斜杠",
      paths.join(sess2.root, "a.txt").endswith("a.txt") and "\\" in paths.join(sess2.root, "a.txt"),
      paths.join(sess2.root, "a.txt"))
check("Windows 路径 basename", paths.basename(sess2.root + "\\a.txt") == "a.txt",
      paths.basename(sess2.root + "\\a.txt"))


class _PosixSess:
    cwd = "/root"
    supports_dir = False

    def listdir(self, path):
        return []


pos = _Paths(_PosixSess())
check("Linux 路径仍用 posixpath", pos.join("/var/log", "a.txt") == "/var/log/a.txt",
      pos.join("/var/log", "a.txt"))
check("Linux 上级目录到根仍是 /", pos.parent("/var") == "/", pos.parent("/var"))

# ---------------------------------------------------------------- [5] 界面切换
print("\n[5] 连上 Windows 后的界面：远程桌面页 + 文件页")
store = ConfigStore()


class FakeWinSession(WindowsSession):
    """不走真实 SMB，只验证界面行为。"""

    def __init__(self, server):
        super().__init__(server["host"], server["username"], "x", rdp_port=3389)
        self.root = "\\\\10.0.50.31\\C$"
        self.cwd = self.root + "\\Users\\administrator"
        self.computer = "BK001"
        self.os_name = "Windows 8.1 / Server 2012 R2"
        self.os_build = (6, 3, 9600, 0)
        self.opened = False

    def connect(self):
        return "Windows 8.1 / Server 2012 R2 · BK001 · \\\\10.0.50.31\\C$"

    def rdp_running(self):
        return self.opened

    def open_rdp(self, **kw):
        self.opened = True
        return "已打开 10.0.50.31:3389 的远程桌面"

    def close_rdp(self):
        self.opened = False
        return "已关闭远程桌面"

    def listdir(self, path):
        return []


page = SessionPage({"id": "w1", "name": "Win测试", "host": "10.0.50.31", "port": 22,
                    "username": "administrator", "password": "x", "remember": False},
                   store)
page.session = FakeWinSession(page.server)
page.kind = "windows"
page.connected = True
page._setup_windows_ui(None, "Windows 8.1 / Server 2012 R2 · BK001")
page.show()
app.processEvents()

titles = [page.tabs.tabText(i) for i in range(page.tabs.count())]
check("标签页变成 远程桌面 + 文件", titles == ["远程桌面", "文件"], titles)
check("命令行页已移除", page.tabs.indexOf(page._term_box) < 0)
check("终端全屏按钮在这种模式下隐藏", page.btn_term_focus.isVisible() is False)
check("头部显示 Windows 标识", "Windows" in page.target_label.text(), page.target_label.text())
check("提示里说明了为什么没有命令行",
      "远程桌面" in page.out.toPlainText() and "共享" in page.out.toPlainText(),
      page.out.toPlainText()[-200:])

panel_w = page.rdp_panel
check("远程桌面页显示目标", "10.0.50.31:3389" in panel_w.rows["target"].text(),
      panel_w.rows["target"].text())
check("远程桌面页显示系统信息", "2012 R2" in panel_w.rows["system"].text(),
      panel_w.rows["system"].text())
check("远程桌面页显示共享路径", "C$" in panel_w.rows["files"].text(), panel_w.rows["files"].text())

panel_w.open_rdp()
app.processEvents()
check("点「打开远程桌面」调用会话并提示", page.session.opened and "已打开" in panel_w.hint.text(),
      panel_w.hint.text())
check("打开后按钮状态翻转", wait_for(lambda: panel_w.btn_close.isEnabled()), "关闭按钮未启用")
panel_w.close_rdp()
app.processEvents()
check("关闭远程桌面后回到未打开", wait_for(lambda: panel_w.btn_open.isEnabled()), "打开按钮未恢复")

page.cmd_input.setText("dir")
page._run_from_input()
check("Windows 模式输入命令给出明确提示", "命令行不可用" in page.out.toPlainText(),
      page.out.toPlainText()[-160:])

page._restore_linux_tabs()
titles = [page.tabs.tabText(i) for i in range(page.tabs.count())]
check("切回 Linux 模式后命令行页回来了", titles == ["命令行", "文件"], titles)
check("终端全屏按钮恢复显示", page.btn_term_focus.isVisible() is True)
page.shutdown()

# ---------------------------------------------------------------- [6] 真实主机
def live_test():
    host = os.environ.get("MYSHELL_WIN_HOST", "")
    user = os.environ.get("MYSHELL_WIN_USER", "")
    pwd = os.environ.get("MYSHELL_WIN_PASS", "")
    if not (host and user and pwd):
        print("\n[6] 真实主机联调  —— 跳过（未设置 MYSHELL_WIN_HOST/USER/PASS）")
        return
    print(f"\n[6] 真实主机联调 {host}")
    from myaishell.ui_session import open_connection

    sess, info, hostinfo = open_connection(host, 22, user, pwd)
    check("真实主机判定为 Windows", hostinfo.system == "windows", hostinfo.system)
    check("能连上共享", bool(sess.root), info)
    print("     环境信息：", info)
    entries = sess.listdir(sess.root)
    check("能列 C 盘根目录", len(entries) > 3, len(entries))
    check("能读出 Windows 目录版本", bool(sess.os_name), sess.os_build)

    tmp_src = Path(tempfile.mkdtemp()) / "myshell_ping.txt"
    tmp_src.write_text("ping from myaishell", encoding="utf-8")
    remote = sess.share.join(sess.root, "Windows", "Temp", "myshell_ping.txt")
    sess.upload(str(tmp_src), remote)
    check("上传到 Windows\\Temp", os.path.exists(remote), remote)
    back = Path(tempfile.mkdtemp()) / "back.txt"
    sess.download(remote, str(back))
    check("下载回来内容一致", back.read_text(encoding="utf-8") == "ping from myaishell")
    sess.remove(remote, False)
    check("远端临时文件已删除", not os.path.exists(remote))

    sess.open_rdp(ignore_cert=True)
    end = time.time() + 40
    while time.time() < end and not rdp_mod.is_connected(host, 3389):
        time.sleep(1)
    running = rdp_mod.is_connected(host, 3389)
    check("远程桌面连接已建立（TCP ESTABLISHED）", running, rdp_mod.tcp_rows())
    # 会话窗口比 TCP 晚一两秒出现，给它一点时间
    end = time.time() + 12
    while time.time() < end and not rdp_mod.rdp_sessions():
        time.sleep(1)
    check("会话窗口可见", bool(rdp_mod.rdp_sessions()), rdp_mod.rdp_sessions())
    note = sess.cert_note
    print("     提示处理：", note or "（本次没有出现提示）")

    sess.close_rdp()
    time.sleep(3)
    check("关闭后连接断开", not rdp_mod.is_connected(host, 3389), rdp_mod.tcp_rows())
    sess.close()
    sess.close_rdp()
    time.sleep(2)
    check("关闭后远程桌面窗口消失", not rdp_mod.rdp_sessions(host), rdp_mod.rdp_sessions(host))
    sess.close()


if "--live" in sys.argv:
    live_test()

print("\n" + ("全部通过" if not FAILS else f"失败 {len(FAILS)} 项：" + "、".join(FAILS)))
sys.exit(1 if FAILS else 0)
