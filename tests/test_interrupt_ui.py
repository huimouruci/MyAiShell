"""回归测试：busy 时输入新命令、点「停止」都能真正中断当前命令。"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.config_store import ConfigStore  # noqa: E402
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

    def __init__(self, interrupt_result=True):
        self.busy = False
        self.interrupt_result = interrupt_result
        self.interrupt_calls = 0
        self.executed = []

    def home_dir(self):
        return "/root"

    def listdir(self, path):
        return []

    def alive(self):
        return True

    def run(self, cmd, *a, **k):
        self.executed.append(cmd)
        return 0, "", self.cwd

    def interrupt_current(self):
        self.interrupt_calls += 1
        return self.interrupt_result

    def close(self):
        pass


class FakeAgent:
    def __init__(self):
        self.cancelled = False

    def is_alive(self):
        return True

    def cancel(self):
        self.cancelled = True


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

print("[1] _interrupt_busy_for_user：会话可中断")
s = StubSession(True)
page.session = s
page._agent = None
check("返回 True 放行新命令", page._interrupt_busy_for_user() is True)
check("确实调用了中断", s.interrupt_calls == 1, s.interrupt_calls)

print("\n[2] 会话没有中断能力时保持旧行为（返回 False）")


class NoInterruptSession(StubSession):
    interrupt_current = None      # getattr 取到不可调用对象，应被当成「无能力」


page.session = NoInterruptSession(True)
page._agent = None
check("返回 False", page._interrupt_busy_for_user() is False)

print("\n[3] AI 任务在跑时：先 cancel 再中断")
s = StubSession(True)
a = FakeAgent()
page.session = s
page._agent = a
check("返回 True", page._interrupt_busy_for_user() is True)
check("agent 已取消", a.cancelled is True)
check("会话已中断", s.interrupt_calls == 1, s.interrupt_calls)

print("\n[4] busy 时敲新命令：中断旧命令并执行新命令")
s = StubSession(True)
s.busy = True
page.session = s
page._agent = None
page.out.clear()
page.cmd_input.setText("find / -name passwd")
page._run_from_input()
page._wait_done() if hasattr(page, "_wait_done") else None
check("会话收到中断", s.interrupt_calls >= 1, s.interrupt_calls)
check("提示已中断并接管", "已中断" in page.out.toPlainText(), page.out.toPlainText()[-200:])
# 命令通过后台任务排队执行，等一小会儿
import time
dl = time.time() + 3
while time.time() < dl and not s.executed:
    app.processEvents()
    time.sleep(0.02)
check("新命令最终被执行（不再卡死）", "find / -name passwd" in s.executed, s.executed)

print("\n[5] 点「停止」：真的中断当前命令")
s = StubSession(True)
page.session = s
a = FakeAgent()
page._agent = a
page._set_agent_controls("running")
page._stop_agent()
check("agent 已取消", a.cancelled is True)
check("会话收到 Ctrl+C 中断", s.interrupt_calls == 1, s.interrupt_calls)
check("按钮进入「停止中」", page.btn_stop.text() == "停止中", page.btn_stop.text())

print("\n" + "=" * 50)
if FAILS:
    print(f"{len(FAILS)} FAILED:", FAILS)
    sys.exit(1)
print("ALL PASSED")
