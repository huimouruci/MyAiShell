"""回归测试：交互式命令不再一刀切拦掉，而是接进「交互透传」模式。

验证两层：
  1. SSHSession.run_interactive —— 发命令 → 用户逐行输入 → 结束标记收尾；
  2. SessionPage —— mysql/vi/python 进入交互模式，yes 这类纯输出洪水仍拦。

运行：.venv\\Scripts\\python.exe -u tests\\test_interactive_tty.py
"""
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_tty_"))
os.environ["MYSHELL_HOME"] = str(HOME)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.ssh_session import SSHSession  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import CMD_PLACEHOLDER, INTER_PLACEHOLDER, SessionPage  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


def wait_until(pred, seconds=6.0):
    """等条件成立；顺便把 Qt 事件转起来，否则后台线程的信号永远到不了界面。"""
    app = QApplication.instance()
    end = time.time() + seconds
    while time.time() < end:
        if app is not None:
            app.processEvents()
        if pred():
            return True
        time.sleep(0.02)
    return pred()


# ------------------------------------------------------------------ 1. 会话层
print("[1] 会话层：交互透传 + 结束标记")


class FakeDbChan:
    """假 pty：执行 mysql 会进入交互态，marker 在交互态下会被当成 SQL 吃掉。"""

    def __init__(self):
        self.pending = ""
        self.typed = []          # 收到过的原始文本
        self.in_db = False
        self.closed = False

    def settimeout(self, _t):
        pass

    def recv(self, _n):
        if self.pending:
            data, self.pending = self.pending, ""
            return data.encode()
        time.sleep(0.01)
        raise socket.timeout()

    def send(self, text):
        self.typed.append(text)
        for line in text.replace("\r", "").split("\n"):
            if not line.strip():
                continue
            self._handle(line)

    def _marker_line(self, line):
        inner = line.split('"')[1]
        # 模拟远端把结束标记里的各个变量展开（含 conda 状态，root 没跑 conda init）
        inner = (inner.replace("$?", "130").replace("$(id -un)", "root")
                 .replace("${CONDA_DEFAULT_ENV:-}", "")
                 .replace("$(type -t conda 2>/dev/null)", "")
                 .replace("$PWD", "/root"))
        return inner + "\r\n"

    def _handle(self, line):
        if self.in_db:
            if line == "exit":
                self.in_db = False
                self.pending += "Bye\r\n"
            elif line.startswith('echo "NS_END_'):
                # 程序还在跑，marker 被当成 SQL 语句，报语法错误
                self.pending += "ERROR 1064 (42000): You have an error in your SQL syntax\r\nmysql> "
            elif line == "\x03":
                self.pending += "^C\r\nmysql> "
            else:
                self.pending += "Query OK, 0 rows affected\r\nmysql> "
            return
        if line.startswith("mysql"):
            self.in_db = True
            self.pending += "Welcome to the MySQL monitor\r\nmysql> "
        elif line.startswith('echo "NS_END_'):
            self.pending += self._marker_line(line)
        elif line == "\x03":
            self.pending += "^C\r\n"
        else:
            self.pending += ""


class TSession(SSHSession):
    @property
    def alive(self):
        return bool(self.chan and not self.chan.closed)


sess = TSession("127.0.0.1", 22, "root", "x")
sess.chan = FakeDbChan()
sess.finish_wait = 1.0            # 真实环境 10 秒，测试里缩短
sess.cwd = "/root"
chunks = []
result = {}


def _worker():
    result["value"] = sess.run_interactive("mysql -u root", timeout=30, on_chunk=chunks.append)


th = threading.Thread(target=_worker, daemon=True)
th.start()
check("命令已发出", wait_until(lambda: any("mysql -u root" in t for t in sess.chan.typed)), sess.chan.typed[:3])
check("进入交互后能看到程序输出", wait_until(lambda: "Welcome" in "".join(chunks)), "".join(chunks)[:120])
check("会话标记为交互态", sess.interactive is True)

sess.send_input("show databases")
check("输入逐行送进远端程序", wait_until(lambda: any("show databases" in t for t in sess.chan.typed)),
      sess.chan.typed[-3:])
check("SQL 结果回流到界面", wait_until(lambda: "Query OK" in "".join(chunks)), "".join(chunks)[-120:])

sess.finish_interactive()
check("程序没退出时点结束会提示正在重发退出键",
      wait_until(lambda: "交互程序仍未退出" in "".join(chunks)
                 or "仍停在交互程序里" in "".join(chunks), 4), "".join(chunks)[-160:])
check("提示之后仍在交互模式（没有把会话丢掉）", sess.interactive is True)

sess.send_input("exit")
check("exit 后程序退出", wait_until(lambda: sess.chan.in_db is False, 3))

sess.finish_interactive()
th.join(8)
check("收尾线程已返回", not th.is_alive())
if result.get("value"):
    code, out, cwd = result["value"]
    check("拿到退出码", code in (0, 130), code)
    check("目录由标记带回", cwd == "/root", cwd)
    check("输出里带 mysql 欢迎语", "Welcome" in out, out[:80])
else:
    check("拿到执行结果", False, "线程未返回")

# ------------------------------------------------------------------ 2. 界面层
print("\n[2] 界面层：不再拦截，改切交互模式")
app = QApplication([])
app.setStyleSheet(QSS)
store = ConfigStore(HOME / "servers.json")
SRV = {"name": "t", "host": "h", "port": 22, "username": "root"}


class StubTty:
    def __init__(self):
        self.busy = False
        self.interactive = False
        self.cmd = ""
        self.cwd = "/root"
        self.sent = []
        self.keys = []
        self.finished = 0

    def run_interactive(self, cmd, timeout=None, on_chunk=None):
        self.cmd = cmd
        self.interactive = True
        if on_chunk:
            on_chunk("Welcome to the MySQL monitor\r\nmysql> ")
        end = time.time() + 8
        while not self.finished and time.time() < end:
            time.sleep(0.02)
        self.interactive = False
        return 0, "Bye", "/root"

    def send_input(self, line):
        self.sent.append(line)

    def send_keys(self, data):
        self.keys.append(data)

    def finish_interactive(self):
        self.finished += 1

    def close(self):
        pass


class Page(SessionPage):
    def connect_server(self):
        # SessionPage 构造里还会 QTimer.singleShot(80, connect_server) 自动连一次；
        # 复用同一个 StubTty，避免自动连接把交互中的会话对象换成一个全新的空壳。
        if getattr(self, "_stub_session", None) is None:
            self._stub_session = StubTty()
        self.session = self._stub_session
        self.connected = True
        self._update_prompt()


pg = Page(SRV, store)
pg.resize(900, 620)
pg.show()
pg.connect_server()
app.processEvents()


def send(text):
    # QTest 在页面刚显示时可能仍把焦点留在标签栏；真实用户点输入框后焦点会在
    # cmd_input。显式设一次，避免把测试工具本身的焦点行为当成产品缺陷。
    pg.cmd_input.setFocus()
    pg.cmd_input.clear()
    QTest.keyClicks(pg.cmd_input, text)
    QTest.keyClick(pg.cmd_input, Qt.Key_Return)
    app.processEvents()


send("mysql -u root")
check("mysql 不再被拦截", "[已拦截]" not in pg.out.toPlainText(), pg.out.toPlainText()[-200:])
check("进入交互模式", pg._interactive_mode is True)
check("会话已切到交互态", wait_until(lambda: pg.session.interactive is True, 5),
      (pg.session.interactive, pg.session.finished, pg.session.cmd))
check("提示条出现", pg.inter_bar.isVisible())
check("输入框占位提示切换成交互说明", pg.cmd_input.placeholderText() == INTER_PLACEHOLDER,
      pg.cmd_input.placeholderText())
check("底部提示条说明怎么回到命令行", "结束交互" in pg.inter_tip.text(), pg.inter_tip.text())

send("show databases")
# 交互模式下终端和输入框都是原始按键通道：字符逐键送达，回车发 \r，
# 不再经过「输入框缓存整行 -> returnPressed -> send_input」的旧路径。
check("交互模式下的输入逐键送给程序",
      "".join(pg.session.keys) == "show databases\r", pg.session.keys)
check("没有走整行 send_input 旧路径", not pg.session.sent, pg.session.sent)
check("这段时间里没有另起一条 shell 命令", "show databases" not in pg.session.cmd)

pg.session.keys.clear()
pg._interrupt_interactive()
check("中断按钮发 Ctrl+C", pg.session.keys == ["\x03"], pg.session.keys)

# 交互模式下按 Ctrl+C 应等价于点「结束交互」：走 finish_interactive，
# 而不是把 \x03 当普通按键透传。这是用户明确要求的「Ctrl+C 退出交互」。
pg.session.keys.clear()
before_finish = pg.session.finished
pg.cmd_input.setFocus()
QTest.keyClick(pg.cmd_input, Qt.Key_C, Qt.ControlModifier)
app.processEvents()
check("Ctrl+C 触发结束交互（等同按钮）", pg.session.finished == before_finish + 1,
      (before_finish, pg.session.finished))
check("Ctrl+C 不再当原始按键透传", "\x03" not in "".join(pg.session.keys), pg.session.keys)

# 收尾已由上面的 Ctrl+C 触发；这里不再重复调按钮，直接用已有的 finished 计数断言。
check("结束交互已生效", pg.session.finished >= before_finish + 1, pg.session.finished)
check("回到普通模式", wait_until(lambda: pg._interactive_mode is False, 5))
check("终端不再打印退出交互的提示", "已回到命令行" not in pg.out.toPlainText(),
      pg.out.toPlainText()[-200:])
check("占位提示恢复", pg.cmd_input.placeholderText() == CMD_PLACEHOLDER, pg.cmd_input.placeholderText())
check("提示条收起", pg.inter_bar.isVisible() is False)

before = pg.out.toPlainText()
send("yes")
check("yes 这类纯输出洪水仍然拦", "[已拦截]" in pg.out.toPlainText()[len(before) - 5:], pg.out.toPlainText()[-160:])
check("被拦时没进入交互模式", pg._interactive_mode is False)

from myaishell.cmd_guard import interactive_kind, password_reason  # noqa: E402

check("su 仍归密码通道，不进交互模式",
      interactive_kind("su -") == "" and bool(password_reason("su -")),
      (interactive_kind("su -"), password_reason("su -")))

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS}")
    os._exit(1)
print("ALL PASS")
os._exit(0)
