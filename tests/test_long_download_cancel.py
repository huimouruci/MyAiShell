"""回归测试（2026-11-24）：wget 长下载被 120 秒总超时误杀 + 无中断入口。

两个修复点：
1. SSH 层保留可选「空闲超时」API，供低层调用方显式启用。
2. UI 层不再传 idle_timeout，只保留显式「停止」/ Ctrl+C；常驻服务与日志静默
   不会被自动中断。执行期间「执行」变「停止」可点。

运行：.venv\\Scripts\\python.exe tests\\test_long_download_cancel.py
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.ssh_session import SSHSession  # noqa: E402

app = QApplication.instance() or QApplication([])

PASS: list[str] = []
FAIL: list[str] = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("PASS " if ok else "FAIL ") + name + ("  " + str(detail) if detail else ""))


# ---------------------------------------------------------------- 会话层：持续输出的下载
class StreamingChan:
    """模拟 wget：每 20ms 吐一次进度（\\r），mark 到达后吐结束标记。

    总时长可以远超 120 秒；只要字节不停，空闲超时就不该触发。
    """

    def __init__(self, seconds: float):
        self.closed = False
        self.sent: list[str] = []
        self.seconds = seconds
        self.started = time.time()
        self._marker = None
        self._released = False

    def settimeout(self, _t):
        pass

    def send(self, data):
        text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else data
        self.sent.append(text)
        if 'echo "NS_END_' in text and ':$?' in text:
            self._marker = text.split('echo "', 1)[1].split(":", 1)[0]

    def recv(self, _n):
        elapsed = time.time() - self.started
        if elapsed >= self.seconds and not self._released:
            self._released = True
            m = self._marker or "NS_END_DONE"
            return f"\r{m}:0:root:/root\r\n".encode()
        # 持续吐进度字节
        time.sleep(0.02)
        return f"\r下载中 {int(elapsed / self.seconds * 100)}%".encode()


class S(SSHSession):
    def __init__(self, chan):
        super().__init__("127.0.0.1", 22, "root", "x")
        self.chan = chan
        self.client = object()

    @property
    def alive(self):
        return True


print("[1] 持续输出的下载不会被空闲超时误杀")
# 总时长给足、空闲阈值 1.0 秒；下载每 20ms 吐一次进度，远小于空闲阈值 ->
# 应正常跑完，且不能发 Ctrl+C。这正是 wget 进度条场景。
chan = StreamingChan(seconds=2.6)
s = S(chan)
t0 = time.time()
code, out, cwd = s.run("wget http://big/file.iso", timeout=20.0, idle_timeout=1.0)
elapsed = time.time() - t0
check("持续输出的下载正常完成", code == 0, (code, elapsed))
check("\x03 没有被发给远端", "\x03" not in chan.sent, chan.sent)
check("跑满了整个下载时长", elapsed >= 2.4, elapsed)
check("进度字节都收到了", "下载中" in out, out[-60:])

print("\n[2] 真正的卡死（连续无输出）靠空闲超时判定")
class SilentChan(StreamingChan):
    def recv(self, _n):
        # 永不吐任何字节
        time.sleep(0.02)
        raise socket.timeout()

chan2 = SilentChan(seconds=999)
s2 = S(chan2)
t0 = time.time()
code2, out2, _ = s2.run("wget http://stalled", timeout=999.0, idle_timeout=0.6)
elapsed2 = time.time() - t0
# _recover() 里会发 Ctrl+C、复位终端并跑一条 `true` 探针（该探针也在这条静默通道上，
# 要再等它自己的超时），所以整体比 0.6 秒多几秒；关键是远小于 999 秒的旧总超时。
check("空闲超时按时触发（远小于总时长）", elapsed2 < 8.0, elapsed2)
check("输出标明是空闲中断", "无输出" in out2, out2[-80:])
check("发了 Ctrl+C 打断", "\x03" in chan2.sent, chan2.sent)

print("\n[3] 不传 idle_timeout 时保持旧的总时长语义")
class NoDataChan(StreamingChan):
    def recv(self, _n):
        time.sleep(0.02)
        raise socket.timeout()

chan3 = NoDataChan(seconds=999)
s3 = S(chan3)
code3, out3, _ = s3.run("cmd", timeout=0.6)
check("总超时仍生效", "执行超时" in out3 or code3 == -1, (code3, out3[-60:]))

print("\n[4] UI 停止按钮 / Ctrl+C 中断链路")
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.ui_session import SessionPage, CMD_IDLE_TIMEOUT, CMD_TOTAL_TIMEOUT  # noqa: E402

check("命令总超时已取消（None=永久等待）", CMD_TOTAL_TIMEOUT is None, CMD_TOTAL_TIMEOUT)
check("UI 不再启用空闲自动中断", CMD_IDLE_TIMEOUT is None, CMD_IDLE_TIMEOUT)

store = ConfigStore()
srv = {"name": "t", "host": "h", "port": 22, "username": "root"}
page = SessionPage(srv, store)
check("初始 _cmd_running=False", page._cmd_running is False)

page._set_cmd_running(True)
check("执行中按钮变「停止」", page.btn_run.text() == "停止", page.btn_run.text())
check("执行中 _cmd_running=True", page._cmd_running is True)

class InterruptingSession:
    def __init__(self):
        self.calls = []

    def interrupt_current(self):
        self.calls.append("ctrlc")
        return True

page.session = InterruptingSession()
page._interrupt_command()
check("停止按钮确实调用中断", page.session.calls == ["ctrlc"], page.session.calls)

page._set_cmd_running(False)
check("结束后按钮恢复「执行」", page.btn_run.text() == "执行", page.btn_run.text())
check("结束后 _cmd_running=False", page._cmd_running is False)

print()
if FAIL:
    print(f"FAILED {len(FAIL)}: {FAIL}")
    sys.exit(1)
print(f"ALL PASS ({len(PASS)})")
sys.exit(0)
