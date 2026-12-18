"""回归测试：空回车换行、交互模式只按 Ctrl+C 退出、exit 不登出、进出不再刷终端提示。

运行：.venv\\Scripts\\python.exe -u tests\\test_interactive_q_exit_empty_enter.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_qexit_"))
os.environ["MYSHELL_HOME"] = str(HOME)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import CMD_PLACEHOLDER, INTER_PLACEHOLDER, SessionPage  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


app = QApplication.instance() or QApplication([])
app.setStyleSheet(QSS)
store = ConfigStore()
SRV = {"id": "qexit", "name": "qexit", "host": "1.2.3.4", "port": 22, "username": "root"}


class Stub:
    def __init__(self):
        self.interactive = False
        self.keys = []
        self.sent = []
        self.finished = 0
        self.cwd = "/root"
        self.busy = False

    def resize_term(self, *_a):
        pass

    def send_keys(self, data):
        self.keys.append(data)

    def send_input(self, line):
        self.sent.append(line)

    def finish_interactive(self):
        self.finished += 1

    def close(self):
        pass


class Page(SessionPage):
    def connect_server(self):
        if getattr(self, "_stub", None) is None:
            self._stub = Stub()
        self.session = self._stub
        self.connected = True
        self._update_prompt()


pg = Page(SRV, store)
pg.resize(1000, 700)
pg.show()
pg.connect_server()
app.processEvents()

# ---------------------------------------------------------------- 1. 空命令行回车
print("[1] 空命令行回车：终端另起一行，不执行命令")
before = pg.out.toPlainText()
hist_len = len(pg._history)
pg.cmd_input.clear()
pg._run_from_input()
app.processEvents()
after = pg.out.toPlainText()
check("空回车在终端留下新提示符行", after.rstrip().endswith("$"), after[-80:])
check("空回车写到上一行之后", len(after) > len(before), (len(before), len(after)))
check("空回车不进历史", len(pg._history) == hist_len)
check("空回车不执行命令", pg.session.sent == [] and pg.session.keys == [],
      (pg.session.sent, pg.session.keys))

# ---------------------------------------------------------------- 2. top 的 q
print("[2] top 交互模式：只有 Ctrl+C 结束交互，q 原样送给程序")


def enter_top():
    pg.session.finished = 0
    pg.session.keys.clear()
    pg.session.sent.clear()
    pg.session.interactive = True
    pg._inter_use_emu = True
    pg._enter_interactive_ui("实时查看界面", "monitor", "top")
    app.processEvents()


enter_top()
check("终端没有打印进入交互提示", "[交互模式]" not in pg.out.toPlainText(),
      pg.out.toPlainText()[-120:])
check("提示条只提 Ctrl+C 退出", "Ctrl+C" in pg.inter_tip.text() and "按 q" not in pg.inter_tip.text(),
      pg.inter_tip.text())
check("输入框占位提示 Ctrl+C 退出", "Ctrl+C" in INTER_PLACEHOLDER, INTER_PLACEHOLDER)
check("不再有 q 退出开关", not hasattr(pg, "_inter_q_exits"))

pg.term_emu.setFocus()
QTest.keyClick(pg.term_emu, Qt.Key_Q)
app.processEvents()
check("q 不再结束交互", pg.session.finished == 0, pg.session.finished)
check("q 原样透传给 top", pg.session.keys == ["q"], pg.session.keys)

QTest.keyClick(pg.term_emu, Qt.Key_C, Qt.ControlModifier)
app.processEvents()
check("Ctrl+C 结束交互", pg.session.finished == 1, pg.session.finished)

# ---------------------------------------------------------------- 3. exit 不登出
print("[3] top 交互模式：输入 exit 不会登出，也不再代替 Ctrl+C 退出")
enter_top()
for ch in "exit":
    pg._send_keys_to_session(ch)
pg._send_keys_to_session("\r")
check("逐键 exit 回车不结束交互", pg.session.finished == 0, pg.session.finished)
check("exit 的回车没有发给远端 shell", "\r" not in "".join(pg.session.keys),
      pg.session.keys)
check("回车前用 Ctrl+C 清掉 shell 半行", "\x03" in pg.session.keys, pg.session.keys)
check("提示条说明只支持 Ctrl+C 退出", "Ctrl+C" in pg.inter_tip.text(), pg.inter_tip.text())

enter_top()
pg._send_interactive_line("exit")
check("输入框整行 exit 也不结束交互", pg.session.finished == 0, pg.session.finished)
check("输入框整行 exit 没有发给远端", pg.session.sent == [], pg.session.sent)

# ---------------------------------------------------------------- 3b. vim 不拦回车
print("[3b] vim 等编辑器：exit + 回车是正常输入，不被拦也不误发 Ctrl+C")
pg.session.finished = 0
pg.session.keys.clear()
pg.session.sent.clear()
pg.session.interactive = True
pg._inter_use_emu = True
pg._enter_interactive_ui("编辑器", "editor", "vim /tmp/a")
check("编辑器不启用 exit 拦截", pg._inter_exit_guard is False)
for ch in "exit":
    pg._send_keys_to_session(ch)
pg._send_keys_to_session("\r")
check("vim 里回车照常送达", pg.session.keys[-1:] == ["\r"], pg.session.keys)
check("vim 里不误发 Ctrl+C", "\x03" not in pg.session.keys, pg.session.keys)
check("vim 里不结束交互", pg.session.finished == 0, pg.session.finished)
pg._send_interactive_line("exit")
check("vim 里整行 exit 也照常送出", pg.session.sent == ["exit"], pg.session.sent)

# ---------------------------------------------------------------- 4. 退出提示清理
print("[4] 退出交互：终端不再打印多余提示")
before = pg.out.toPlainText()
pg._reset_interactive()
app.processEvents()
after = pg.out.toPlainText()
check("没有「已回到命令行」终端提示", "已回到命令行" not in after[len(before):],
      after[len(before):])
check("没有「已退出全屏交互程序」终端提示",
      "已退出全屏交互程序" not in after[len(before):], after[len(before):])

print("\nFAILED:", FAILS)
sys.exit(1 if FAILS else 0)
