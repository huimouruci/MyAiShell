"""回归测试（2026-12-17）：命令执行不设超时，只有用户点「停止」才断开。

三条命令路径（手动普通命令、交互命令 tail -f、AI 代理命令）都不再有总时长
上限；底层 SSH/local 会话在 timeout=None 时永久等待，但用户中断仍可收尾。
内部探活（uname / true / sudo -n true）仍用短超时，不受影响。

运行：QT_QPA_PLATFORM=offscreen python tests/test_no_command_timeout.py
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.ssh_session import SSHSession  # noqa: E402
from myaishell import ui_session  # noqa: E402

app = QApplication.instance() or QApplication([])

PASS: list[str] = []
FAIL: list[str] = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("PASS " if ok else "FAIL ") + name + ("  " + str(detail) if detail else ""))


# ------------------------------------------------------------------ 会话层桩
class SilentChan:
    """recv 永远静默（抛 socket.timeout），模拟 tail -f 停在那里等新日志。

    send 捕获结束标记；一旦测试代码置位 release，就吐出结束标记让 _collect 收尾。
    """

    def __init__(self):
        self.closed = False
        self.sent: list[str] = []
        self._marker = None
        self._release = threading.Event()

    def settimeout(self, _t):
        pass

    def send(self, data):
        text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else data
        self.sent.append(text)
        if 'echo "NS_END_' in text and ':$?' in text:
            self._marker = text.split('echo "', 1)[1].split(":", 1)[0]

    def recv(self, _n):
        if self._release.is_set():
            m = self._marker or "NS_END_DONE"
            return f"\r{m}:0:root:/root\r\n".encode()
        time.sleep(0.02)
        raise socket.timeout()

    def release(self):
        self._release.set()


class S(SSHSession):
    def __init__(self, chan):
        super().__init__("127.0.0.1", 22, "root", "x")
        self.chan = chan
        self.client = object()

    @property
    def alive(self):
        return True


print("[1] SSH 普通命令 timeout=None：静默命令不会因总时长被掐断")
chan = SilentChan()
s = S(chan)
result = {}


def run_cmd():
    # 用普通静默命令测 run() 的总时长语义；tail -f 这类交互命令被 run() 拦截、
    # 实际走 run_interactive（见 [4]），这里用 sleep 等价模拟「永久不返回」。
    result["ret"] = s.run("sleep 100000", timeout=None)


th = threading.Thread(target=run_cmd, daemon=True)
th.start()
time.sleep(1.2)  # 远超旧逻辑里任何「空闲/短总时长」阈值
check("静默 1.2s 命令仍在运行（未超时）", th.is_alive() and "ret" not in result,
      {"alive": th.is_alive(), "ret": result.get("ret")})
check("没有发 Ctrl+C 掐断命令", "\x03" not in chan.sent, chan.sent)

print("[2] 用户点停止（_interrupt_evt）：无超时命令也能收尾返回")
chan.release()   # 结束标记回来
th.join(timeout=6)
check("结束标记到达后命令返回", "ret" in result and not th.is_alive(), result.get("ret"))
if "ret" in result:
    code, out, cwd = result["ret"]
    check("正常退出码 0", code == 0, (code, out[-80:]))

print("[3] timeout=None 且无结束标记、随后用户中断：靠 interrupt_grace 收尾")
chan2 = SilentChan()
s2 = S(chan2)
result2 = {}


def run_cmd2():
    result2["ret"] = s2._run_plain("tail -f /var/log/x", timeout=None, recover=False)


th2 = threading.Thread(target=run_cmd2, daemon=True)
th2.start()
time.sleep(0.5)
check("[中断前] 命令仍在跑", th2.is_alive(), th2.is_alive())
s2._interrupt_evt.set()   # 用户点「停止」
th2.join(timeout=8)
# 关键点：无总时长（deadline=None）时，中断事件把 deadline 收缩成 interrupt_grace，
# 命令必须在几秒内返回，而不是永远挂着。Ctrl+C 由上层 interrupt_current() 负责发。
check("[中断后] _run_plain 已返回（未永久挂起）",
      "ret" in result2 and not th2.is_alive(), result2.get("ret"))
check("[中断后] 退出码为 -1（被中断）",
      "ret" in result2 and result2["ret"][0] == -1, result2.get("ret"))

print("[4] UI 三条路径都不设命令超时")
check("CMD_TOTAL_TIMEOUT is None", ui_session.CMD_TOTAL_TIMEOUT is None,
      ui_session.CMD_TOTAL_TIMEOUT)
check("CMD_IDLE_TIMEOUT is None", ui_session.CMD_IDLE_TIMEOUT is None,
      ui_session.CMD_IDLE_TIMEOUT)

import inspect  # noqa: E402
# 交互命令：BackgroundTask(sess.run_interactive, cmd, None, ...) —— 用源码断言，
# 因为该方法会起真实交互 UI，桩环境不适合直接跑。
src = inspect.getsource(ui_session.SessionPage._exec_interactive)
check("交互命令传 None 超时", "run_interactive, cmd, None" in src, src[-400:])
# AI 代理命令：cmd_timeout=None
src_nl = inspect.getsource(ui_session.SessionPage._send_natural)
check("AI 代理 cmd_timeout=None", "cmd_timeout=None" in src_nl,
      [ln for ln in src_nl.splitlines() if "cmd_timeout" in ln])

print("[5] 底层交互等待：Event.wait(None) 即永久等待")
# push_password 命令的 180s 是「等用户输入密码」的交互时限，必须保留
src_pwd = inspect.getsource(ui_session.SessionPage._ask_password)
check("等密码交互时限保留（不改为无限）", "_pwd_event.wait(180.0)" in src_pwd,
      [ln for ln in src_pwd.splitlines() if "wait" in ln])

print()
if FAIL:
    print(f"FAILED {len(FAIL)}: {FAIL}")
    sys.exit(1)
print(f"ALL PASS ({len(PASS)})")
sys.exit(0)
