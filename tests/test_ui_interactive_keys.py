"""回归：交互模式下，真实 Qt 按键事件必须原样送到远端交互程序。

此前测试只验证 sess.send_keys() 本身，没有验证键盘事件 -> 事件过滤器 -> send_keys
这一段；vim 里按 i / 方向键失效正出在这段链路上。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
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

    def __init__(self):
        self.interactive = True
        self.busy = False
        self.keys = []
        self.lines = []
        self.finish_calls = 0

    def resize_term(self, *_args):
        pass

    def send_keys(self, data):
        self.keys.append(data)

    def send_input(self, line):
        self.lines.append(line)

    def finish_interactive(self):
        self.finish_calls += 1

    def close(self):
        pass

    def listdir(self, _path):
        return []

    def home_dir(self):
        return "/root"


class Page(SessionPage):
    def connect_server(self):
        self.connected = True


app = QApplication.instance() or QApplication([])
app.setStyleSheet(QSS)
store = ConfigStore()
srv = store.servers()[0] if store.servers() else {
    "name": "t", "host": "h", "port": 22, "username": "root",
}
page = Page(srv, store)
page.resize(1100, 720)
page.show()
app.processEvents()
page.connected = True
sess = StubSession()
page.session = sess

print("[1] 进入 vim 全屏交互后，焦点应直接落在终端显示区")
page._inter_use_emu = True
page._enter_interactive_ui("Vim 编辑器", "editor", "vim a.txt")
app.processEvents()
check("焦点在 term_emu", QApplication.focusWidget() is page.term_emu,
      QApplication.focusWidget())
check("显示终端模拟器", page.term_stack.currentWidget() is page.term_emu,
      page.term_stack.currentWidget())

print("\n[2] vim 重绘后焦点仍应留在终端（setHtml / 30ms 延迟渲染不能吞键）")
page._feed_term(
    "\x1b[?1049h\x1b[?25l\x1b[2J\x1b[H\x1b[2 q"
    "line one\r\n~line two\x1b[1;1H"
)
app.processEvents()
QTest.qWait(80)
app.processEvents()
check("vim 首帧后焦点仍在 term_emu", QApplication.focusWidget() is page.term_emu,
      QApplication.focusWidget())

print("\n[3] 点击终端内部后，Qt 把按键投递给 viewport 时也必须透传")
sess.keys.clear()
page.term_emu.viewport().setFocus()
QTest.keyClick(page.term_emu.viewport(), Qt.Key_I)
app.processEvents()
check("viewport 上的 i 原样送达", "".join(sess.keys) == "i", sess.keys)
sess.keys.clear()
QTest.keyClick(page.out.viewport(), Qt.Key_Escape)
app.processEvents()
check("日志视图 viewport 上的 Esc 原样送达", "".join(sess.keys) == "\x1b", sess.keys)
page.term_emu.setFocus()

print("\n[4] vim insert 模式状态与光标形状")
page._feed_term("\x1b[?25l\x1b[6 q-- INSERT --\x1b[2;5H")
QTest.qWait(80)
app.processEvents()
check("DECSCURSR 竖线光标生效", page.term_emu.screen.cursor_shape == 6,
      page.term_emu.screen.cursor_shape)
check("insert 状态文字已渲染", "--&nbsp;INSERT&nbsp;--" in page.term_emu._last_html,
      page.term_emu._last_html[-160:])
check("insert 帧没有误触发自动结束", page._interactive_mode is True)

print("\n[5] vim 编辑常用按键必须逐键透传（不等回车）")
cases = [
    ("i", Qt.Key_I, Qt.NoModifier),
    ("hello", None, Qt.NoModifier),
    ("\x1b[D", Qt.Key_Left, Qt.NoModifier),
    ("\x1b[C", Qt.Key_Right, Qt.NoModifier),
    ("\x1b[A", Qt.Key_Up, Qt.NoModifier),
    ("\x1b[B", Qt.Key_Down, Qt.NoModifier),
    ("\x7f", Qt.Key_Backspace, Qt.NoModifier),
    ("\x1b", Qt.Key_Escape, Qt.NoModifier),
    ("\r", Qt.Key_Return, Qt.NoModifier),
    ("\x1d", Qt.Key_BracketRight, Qt.ControlModifier),
    ("\x1c", Qt.Key_Backslash, Qt.ControlModifier),
    ("\x1b[1;5D", Qt.Key_Left, Qt.ControlModifier),
    ("\x1b[1;2C", Qt.Key_Right, Qt.ShiftModifier),
    ("\x1b[1;3A", Qt.Key_Up, Qt.AltModifier),
    ("\x1b[1;6D", Qt.Key_Left, Qt.ControlModifier | Qt.ShiftModifier),
    ("\x1b[Z", Qt.Key_Tab, Qt.ShiftModifier),
]
for expected, key, mods in cases:
    sess.keys.clear()
    if expected == "hello":
        QTest.keyClicks(page.term_emu, expected)
    else:
        QTest.keyClick(page.term_emu, key, mods)
    app.processEvents()
    got = "".join(sess.keys)
    check(f"按键 {expected!r} 原样送达", got == expected, got)

print("\n[5b] 交互模式下纯 Ctrl+C = 点「结束交互」，不再透传 \\x03 给 vim")
page._interactive_mode = True
page._inter_use_emu = True
sess.interactive = True
page.term_emu.setFocus()
sess.keys.clear()
sess.finish_calls = 0
QTest.keyClick(page.term_emu, Qt.Key_C, Qt.ControlModifier)
app.processEvents()
check("Ctrl+C 触发结束交互", sess.finish_calls == 1, sess.finish_calls)
check("Ctrl+C 未当作原始按键透传", "\x03" not in "".join(sess.keys), sess.keys)

print("\n[5c] Ctrl+Shift+C 不触发结束交互（保持原有透传语义，不误伤 vim 组合键）")
sess.keys.clear()
sess.finish_calls = 0
QTest.keyClick(page.term_emu, Qt.Key_C, Qt.ControlModifier | Qt.ShiftModifier)
app.processEvents()
check("Ctrl+Shift+C 不触发结束交互", sess.finish_calls == 0, sess.finish_calls)
check("Ctrl+Shift+C 仍透传给程序（既有行为）", "\x03" in "".join(sess.keys), sess.keys)

print("\n[6] 焦点误落到底部输入框时，按键也必须直达 vim（不再缓存在输入框里）")
sess.keys.clear()
sess.lines.clear()
page.cmd_input.setFocus()
QTest.keyClicks(page.cmd_input, ":wq")
QTest.keyClick(page.cmd_input, Qt.Key_Return)
app.processEvents()
check("输入框按键逐键送达", "".join(sess.keys) == ":wq\r", sess.keys)
check("没有走整行 send_input 旧路径", not sess.lines, sess.lines)
check("输入框自身保持为空（不残留半条命令）", page.cmd_input.text() == "",
      page.cmd_input.text())

print("\n" + "=" * 50)
if FAILS:
    print(f"{len(FAILS)} FAILED:", FAILS)
    sys.exit(1)
print("ALL PASSED")
