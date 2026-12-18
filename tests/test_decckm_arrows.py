"""回归：vim 等全屏程序打开 DECCKM(CSI ?1h) 后，方向键必须发 SS3(ESC O X)。

根因：vim 进入全屏会发 \x1b[?1h（应用光标键模式），此后方向键的规范编码是
SS3（ESC O A/B/C/D）。旧代码无论模式一律发 CSI（ESC [ A），vim 把它当成
「向上滚一行」，于是用户在 insert 模式按方向键光标不动、看着像无法编辑。
之前所有 stub 测试都硬编码断言 CSI，等于把 bug 当成正确行为固化了。

覆盖：
1. TermScreen 跟踪 CSI ?1h / ?1l 的 app_cursor 状态；
2. 真实 Qt 按键：进 vim (?1h) 后方向键/Home/End/F1~F4 发 SS3，带修饰仍是 CSI；
3. 退出 vim (?1l) 或 reset 后方向键回落 CSI，不污染下一个程序。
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
from myaishell.term_emulator import TermScreen, TermStream, TerminalEmulator  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

FAILS = []

# TerminalEmulator 是 QWidget，必须早于它构造 QApplication
app = QApplication.instance() or QApplication([])


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


class StubSession:
    cwd = "/root"; username = "root"
    def __init__(self):
        self.interactive = True; self.busy = False; self.keys = []
    def resize_term(self, *a): pass
    def send_input(self, line): pass
    def close(self): pass
    def listdir(self, p): return []
    def home_dir(self): return "/root"
    def send_keys(self, data): self.keys.append(data)


print("[1] TermScreen 跟踪 DECCKM ?1h / ?1l")
s = TermScreen(40, 12)
st = TermStream(s)
check("初始为普通光标模式", s.app_cursor_effective is False, s.app_cursor_effective)
st.feed("\x1b[?1049h\x1b[?1h")
check("?1h 后进入应用光标模式", s.app_cursor_effective is True, s.app_cursor_effective)
check("交替屏幕同时置位", s.in_alt is True, s.in_alt)
st.feed("\x1b[?1l")
check("?1l 后回落普通模式", s.app_cursor_effective is False, s.app_cursor_effective)

print("\n[2] TerminalEmulator.reset 清理模式，避免污染下一个程序")
emu = TerminalEmulator(cols=40, rows=12)
ef = emu.stream
ef.feed("\x1b[?1h")
check("喂 ?1h 后 app_cursor=True", emu.app_cursor is True, emu.app_cursor)
emu.reset()
check("reset 后 app_cursor=False", emu.app_cursor is False, emu.app_cursor)

print("\n[3] 真实 Qt 按键：进 vim 后方向键发 SS3")
store = ConfigStore()
srv = {"name": "t", "host": "h", "port": 22, "username": "root"}


class Page(SessionPage):
    def connect_server(self):
        self.connected = True


page = Page(srv, store)
page.resize(1100, 720)
page.show()
app.processEvents()
page.connected = True
sess = StubSession()
page.session = sess
page._inter_use_emu = True
page._enter_interactive_ui("Vim 编辑器", "editor", "vim a.txt")
app.processEvents()

# vim 首帧：进交替屏幕 + 开 DECCKM + 关系统光标 + 实心块光标
page._feed_term("\x1b[?1049h\x1b[?1h\x1b[?25l\x1b[2J\x1b[H\x1b[2 q~ a.txt\x1b[1;1H")
app.processEvents()
QTest.qWait(60)
app.processEvents()
check("term_emu.app_cursor 已置位", page.term_emu.app_cursor is True,
      page.term_emu.app_cursor)

unmodified = [
    ("\x1bOA", Qt.Key_Up), ("\x1bOB", Qt.Key_Down),
    ("\x1bOC", Qt.Key_Right), ("\x1bOD", Qt.Key_Left),
    ("\x1bOH", Qt.Key_Home), ("\x1bOF", Qt.Key_End),
    ("\x1bOP", Qt.Key_F1), ("\x1bOS", Qt.Key_F4),
]
for expected, key in unmodified:
    sess.keys.clear()
    QTest.keyClick(page.term_emu, key)
    app.processEvents()
    got = "".join(sess.keys)
    check(f"vim 模式按键 {expected!r} 送达", got == expected, got)

# 带修饰的方向键：规范始终是 CSI 1;n，不受 DECCKM 影响
modified = [
    ("\x1b[1;5D", Qt.Key_Left, Qt.ControlModifier),
    ("\x1b[1;2C", Qt.Key_Right, Qt.ShiftModifier),
    ("\x1b[1;3A", Qt.Key_Up, Qt.AltModifier),
]
for expected, key, mods in modified:
    sess.keys.clear()
    QTest.keyClick(page.term_emu, key, mods)
    app.processEvents()
    got = "".join(sess.keys)
    check(f"vim 模式带修饰 {expected!r} 送达", got == expected, got)

# insert 模式普通字符仍逐字直达（不受 DECCKM 影响）
sess.keys.clear()
QTest.keyClicks(page.term_emu, "iHELLO")
app.processEvents()
check("insert 文字逐字送达", "".join(sess.keys) == "iHELLO", sess.keys)

print("\n[4] 退出 vim (?1l) 后方向键回落 CSI")
page._feed_term("\x1b[?1l\x1b[?1049l")
app.processEvents()
QTest.qWait(60)
app.processEvents()
check("app_cursor 已复位", page.term_emu.app_cursor is False, page.term_emu.app_cursor)
sess.keys.clear()
QTest.keyClick(page.term_emu, Qt.Key_Up)
app.processEvents()
got = "".join(sess.keys)
check("普通模式方向键为 CSI \\x1b[A", got == "\x1b[A", got)

print("\n" + "=" * 50)
if FAILS:
    print(f"{len(FAILS)} FAILED:", FAILS)
    sys.exit(1)
print("ALL PASSED")
