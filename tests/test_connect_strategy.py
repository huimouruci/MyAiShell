"""连接策略测试：按端口直连 + 记住系统类型，只有失败才探测。

运行：
    .venv\\Scripts\\python.exe -u tests\\test_connect_strategy.py
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_strategy_"))
os.environ["MYSHELL_HOME"] = str(HOME)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from myaishell import ui_session as ui  # noqa: E402
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.ssh_session import SSHError  # noqa: E402

FAILS = []
CALLS = {"probe": 0, "ssh": 0, "win": 0, "banner": 0}
SSH_ERROR = [""]          # 非空则 FakeSSH.connect 抛这个错误
PROBE_SYSTEM = ["unknown"]
SSH_BANNER = [""]         # 非空表示该端口上有 SSH 服务（用于「Windows 后来装了 OpenSSH」）


def check(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"  -> {detail}" if not ok else ""), flush=True)
    if not ok:
        FAILS.append(name)


class FakeSSH:
    system = "linux"

    def __init__(self, host, port, user, pwd, timeout=10, **kwargs):
        CALLS["ssh"] += 1
        self.host = host
        self.port = port
        self.password = pwd
        self.timeout = timeout

    def connect(self):
        if SSH_ERROR[0]:
            raise SSHError(SSH_ERROR[0])
        return "Linux 5.10.0 x86_64"


class FakeWin:
    system = "windows"

    def __init__(self, host, user, pwd, rdp_port=3389, rdp_open=True, timeout=10):
        CALLS["win"] += 1
        self.host = host
        self.rdp_port = rdp_port
        self.password = pwd
        self.root = f"\\\\{host}\\C$"

    def connect(self):
        return f"Windows 8.1 · BK001 · {self.root}"


class FakeInfo:
    def __init__(self, system):
        self.system = system
        self.rdp_port = 3389
        self.rdp_open = True

    def describe(self):
        return "22 不通，3389 开放，445 开放"

    def summary(self):
        return "SSH 端口不通，但 3389 开放"

    def port_advice(self):
        return ""


def fake_probe(host, port, timeout=1.2, rdp_port=3389):
    CALLS["probe"] += 1
    return FakeInfo(PROBE_SYSTEM[0])


def reset():
    CALLS.update({"probe": 0, "ssh": 0, "win": 0, "banner": 0})
    SSH_ERROR[0] = ""
    PROBE_SYSTEM[0] = "unknown"
    SSH_BANNER[0] = ""


def fake_banner(host, port, timeout=0.5):
    CALLS["banner"] += 1
    return SSH_BANNER[0]


ui.SSHSession = FakeSSH
ui.WindowsSession = FakeWin
ui.probe = fake_probe
ui.read_ssh_banner = fake_banner

cfg = Path(tempfile.mkdtemp(prefix="myshell_cfg_")) / "servers.json"
store = ConfigStore(cfg)

# ---------------------------------------------------------------- [1] 首次：按端口直连
print("[1] 没有记录时按端口直接连，不探测")
reset()
sess, info, hostinfo = ui.open_connection("10.1.1.10", 22, "root", "x", store)
check("非 3389/445 端口直接按 Linux 连", sess.system == "linux", sess.system)
check("这一步没有探测", CALLS["probe"] == 0, str(CALLS))
check("用时被记录下来", getattr(sess, "connect_seconds", -1) >= 0, sess.connect_seconds)
check("日志说明判定来源", "按端口 22" in sess.host_note, sess.host_note)
check("连上后记住是 Linux", store.host_system("10.1.1.10") == "linux", store.host_system("10.1.1.10"))

reset()
sess, info, hostinfo = ui.open_connection("10.1.1.31", 3389, "administrator", "x", store)
check("3389 端口直接按 Windows 连", sess.system == "windows", sess.system)
check("3389 也不探测", CALLS["probe"] == 0, str(CALLS))
check("远程桌面端口沿用填写的 3389", sess.rdp_port == 3389, sess.rdp_port)
check("连上后记住是 Windows", store.host_system("10.1.1.31") == "windows", store.host_system("10.1.1.31"))

reset()
sess, info, hostinfo = ui.open_connection("10.1.1.32", 445, "administrator", "x", store)
check("445 端口也按 Windows 连", sess.system == "windows", sess.system)
check("445 时远程桌面仍走 3389", sess.rdp_port == 3389, sess.rdp_port)

# ---------------------------------------------------------------- [2] 二次连接：走记忆
print("\n[2] 连过一次之后直接走记忆，不再判定")


def boom(*a, **kw):
    CALLS["probe"] += 1
    raise AssertionError("有记忆时不应该再探测")


ui.probe = boom
reset()
sess, info, hostinfo = ui.open_connection("10.1.1.10", 22, "root", "x", store)
check("记住 Linux 后直接 SSH", sess.system == "linux" and CALLS["ssh"] == 1, str(CALLS))
check("没有触发探测", CALLS["probe"] == 0, str(CALLS))
check("日志写明用的是上次记录", "服务器类型" in sess.host_note, sess.host_note)

reset()
sess, info, hostinfo = ui.open_connection("10.1.1.31", 22, "administrator", "x", store)
check("记住 Windows 后即使端口填 22 也走 Windows", sess.system == "windows" and CALLS["win"] == 1, str(CALLS))
check("用的是记录里的远程桌面端口", sess.rdp_port == 3389, sess.rdp_port)

reset()
sess, info, hostinfo = ui.open_connection("10.1.1.10", 3389, "root", "x", store)
check("端口改成 3389 时以端口为准（覆盖记录）", sess.system == "windows", sess.system)

reset()
sess, info, hostinfo = ui.open_connection("10.1.1.60", 3389, "administrator", "x", store)
reset()
SSH_BANNER[0] = "SSH-2.0-OpenSSH_for_Windows_8.1"
sess, info, hostinfo = ui.open_connection("10.1.1.60", 22, "administrator", "x", store)
check("记录是 Windows 但装了 OpenSSH → 给回命令行", sess.system == "linux" and CALLS["ssh"] == 1, str(CALLS))
check("日志说明是后来装了 OpenSSH", "OpenSSH" in sess.host_note, sess.host_note)

reset()
sess, info, hostinfo = ui.open_connection("10.1.1.60", 3389, "administrator", "x", store)
check("端口填 3389 时不去查 SSH", sess.system == "windows" and CALLS["banner"] == 0, str(CALLS))

# 「22 上没有 SSH」这个结论要被记住，否则每次连都要白等 0.5 秒
reset()
sess, info, hostinfo = ui.open_connection("10.1.1.50", 3389, "administrator", "x", store)
reset()
sess, info, hostinfo = ui.open_connection("10.1.1.50", 22, "administrator", "x", store)
check("第一次连 22 会查一次 banner", CALLS["banner"] == 1, str(CALLS))
reset()
sess, info, hostinfo = ui.open_connection("10.1.1.50", 22, "administrator", "x", store)
check("查过没 SSH 之后不再重复等", CALLS["banner"] == 0, str(CALLS))

# 但结论会过期：一小时后复查，装了 OpenSSH 能被发现
store.data["hosts"]["10.1.1.50"]["ssh_absent_at"] = 0.0
reset()
SSH_BANNER[0] = "SSH-2.0-OpenSSH_for_Windows_8.1"
sess, info, hostinfo = ui.open_connection("10.1.1.50", 22, "administrator", "x", store)
check("过期的结论会复查，装完 OpenSSH 能自动发现", sess.system == "linux" and CALLS["banner"] == 1, str(CALLS))

ui.probe = fake_probe

# ---------------------------------------------------------------- [3] 快路径失败才探测
print("\n[3] 快路径连不上时才探测一次")
reset()
SSH_ERROR[0] = "SSH 握手失败：No existing session"
PROBE_SYSTEM[0] = "windows"
sess, info, hostinfo = ui.open_connection("10.1.1.40", 22, "administrator", "x", store)
check("端口 22 上没有 SSH → 探测后改用 Windows", sess.system == "windows", sess.system)
check("探测只做了一次", CALLS["probe"] == 1, str(CALLS))
check("探测结论带到界面", hostinfo is not None and "3389" in hostinfo.summary(), hostinfo)
check("记录改成 Windows", store.host_system("10.1.1.40") == "windows", store.host_system("10.1.1.40"))

reset()
SSH_ERROR[0] = "认证失败：用户名或密码错误"
try:
    ui.open_connection("10.1.1.41", 22, "root", "bad", store)
    ok = False
except SSHError as exc:
    ok = "认证失败" in str(exc)
check("密码错直接报错，不浪费时间探测", ok and CALLS["probe"] == 0, str(CALLS))

reset()
SSH_ERROR[0] = "连接超时"
PROBE_SYSTEM[0] = "unknown"
try:
    ui.open_connection("10.1.1.42", 22, "root", "x", store)
    ok = False
except ConnectionError as exc:
    ok = "连不上" in str(exc)
check("两边都不通时给出端口清单", ok and CALLS["probe"] == 1, str(CALLS))

reset()
SSH_ERROR[0] = "SSH 握手失败"
PROBE_SYSTEM[0] = "windows"
sess, info, hostinfo = ui.open_connection("10.1.1.10", 22, "root", "x", store)
check("记录过期（对方关了 SSH）→ 清掉记录重新判定", store.host_system("10.1.1.10") == "windows",
      store.host_system("10.1.1.10"))

# ---------------------------------------------------------------- [4] 落盘
print("\n[4] 记忆写进配置文件，重启后仍然有效")
store.remember_host_system("10.9.9.9", "linux", port=22)
raw = cfg.read_text(encoding="utf-8")
check("配置文件里有 hosts 段", '"hosts"' in raw, raw[:120])
fresh = ConfigStore(cfg)
check("新实例读到 Linux 记录", fresh.host_system("10.9.9.9") == "linux", fresh.host_system("10.9.9.9"))
check("没有记录的机器返回空串", fresh.host_system("8.8.8.8") == "", fresh.host_system("8.8.8.8"))
fresh.forget_host_system("10.9.9.9")
check("能忘掉单台机器的记录", fresh.host_system("10.9.9.9") == "", fresh.host_system("10.9.9.9"))
check("其它记录不受影响", fresh.host_system("10.1.1.31") == "windows", fresh.host_system("10.1.1.31"))
check("旧配置没有 hosts 字段也不报错",
      ConfigStore(Path(HOME) / "none.json").host_system("1.1.1.1") == "", "")

print()
if FAILS:
    print(f"{len(FAILS)} 项失败：" + "、".join(FAILS))
    sys.exit(1)
print("全部通过")
