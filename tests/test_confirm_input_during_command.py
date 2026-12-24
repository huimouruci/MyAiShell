"""回归测试：普通命令运行中等待确认（如 conda create 的 Proceed ([y]/n)?）时，
在输入框回答 y 并回车应把回答送进前台程序，而不是当成 Ctrl+C 中断命令。
"""
import os
import sys
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.ssh_session import SSHSession, _marker_echo, _marker_result_re  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


class StubSession:
    cwd = "/root"
    username = "root"

    def __init__(self):
        self.busy = False
        self.interrupt_calls = 0
        self.sent_lines = []

    def home_dir(self):
        return "/root"

    def listdir(self, path):
        return []

    def interrupt_current(self):
        self.interrupt_calls += 1
        return True

    def send_to_running(self, line):
        self.sent_lines.append(line)
        return True

    def close(self):
        pass


app = QApplication.instance() or QApplication([])
app.setStyleSheet(QSS)
store = ConfigStore()
srv = store.servers()[0] if store.servers() else {"name": "t", "host": "h", "port": 22, "username": "root"}


class Page(SessionPage):
    def connect_server(self):
        self.connected = True


page = Page(srv, store)
page.resize(1100, 700)
page.show()
page.connected = True


print("[1] 命令运行中，输入框回答 y 回车：送进前台程序，不中断")
s = StubSession()
page.session = s
page._set_cmd_running(True)
page.cmd_input.setText("y")
page._run_from_input()
check("收到输入 y", s.sent_lines == ["y"], s.sent_lines)
check("未发出中断", s.interrupt_calls == 0, s.interrupt_calls)
check("输入框已清空", page.cmd_input.text() == "", page.cmd_input.text())
check("按钮仍是「停止」", page.btn_run.text() == "停止", page.btn_run.text())

print("\n[2] 点「停止」按钮：即使输入框有残留文字也中断")
s = StubSession()
page.session = s
page._set_cmd_running(True)
page.cmd_input.setText("y")
page._on_run_button()
check("发出中断", s.interrupt_calls == 1, s.interrupt_calls)
check("未发送输入", s.sent_lines == [], s.sent_lines)

print("\n[3] 命令运行中 Ctrl+C：仍然中断")
s = StubSession()
page.session = s
page._set_cmd_running(True)
page.cmd_input.setText("y")
ev = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key_C, Qt.ControlModifier)
app.sendEvent(page.cmd_input, ev)
check("发出中断", s.interrupt_calls == 1, s.interrupt_calls)
check("未发送输入", s.sent_lines == [], s.sent_lines)
page.cmd_input.clear()

print("\n[4] 命令运行中空回车：仍然中断")
s = StubSession()
page.session = s
page._set_cmd_running(True)
page._run_from_input()
check("发出中断", s.interrupt_calls == 1, s.interrupt_calls)
page._set_cmd_running(False)

print("\n[5] SSHSession._collect：结束标记被 conda 吃掉后，回答 y 会补发标记并正常收尾")
sess = SSHSession.__new__(SSHSession)
sess._send_lock = threading.Lock()
sess._interrupt_evt = threading.Event()
sess.cwd = "/root"


class FakeChan:
    closed = False

    def __init__(self):
        self.sent = []

    def send(self, data):
        self.sent.append(data)


sess.chan = FakeChan()
marker = "NS_END_abc1234567:"
marker_cmd = _marker_echo(marker)
sess._active_marker = marker_cmd
sess._marker_eaten = False

seen_prompt = threading.Event()
answer_ready = threading.Event()
chunks = iter([
    # conda 把结束标记当成回答读走，报 Invalid choice 后重新提示
    f'Proceed ([y]/n)? Invalid choice: {marker_cmd}\nProceed ([y]/n)? ',
    # 用户回答 y 后 conda 安装完成，shell 才执行补发的结束标记
    f'\n{marker}0:root::function:/root\n',
])


def fake_recv(wait=0.15):
    try:
        data = next(chunks)
    except StopIteration:
        return ""
    if "Invalid choice" in data:
        seen_prompt.set()
    else:
        # 等用户回答并补发标记之后，才让 shell 吐出结束标记
        answer_ready.wait(3)
    return data


sess._recv = fake_recv
result = []


def collect():
    result.append(sess._collect(marker, None, None, "", 0, None))


t = threading.Thread(target=collect, daemon=True)
t.start()
check("收到 conda 确认提示", seen_prompt.wait(3))
deadline = __import__("time").time() + 3
while not sess._marker_eaten and __import__("time").time() < deadline:
    __import__("time").sleep(0.01)
check("已检测到结束标记被吃掉", sess._marker_eaten is True)
ok = sess.send_to_running("y")
answer_ready.set()
t.join(3)
check("send_to_running 成功", ok is True)
check("先送回答 y\\r", sess.chan.sent[0] == "y\r", sess.chan.sent)
check("随后补发结束标记", sess.chan.sent[1] == marker_cmd + "\n", sess.chan.sent)
check("补发后标记复位，避免重复", sess._marker_eaten is False)
check("命令正常收尾（exit=0）", bool(result) and result[0][1] == 0, result)
check("输出保留 conda 提示", "Proceed ([y]/n)?" in result[0][0], result[0][0])

print("\n" + "=" * 50)
if FAILS:
    print(f"{len(FAILS)} FAILED:", FAILS)
    sys.exit(1)
print("ALL PASSED")
