"""交互式终端光标与光标形状回归测试（参照 Xshell/xterm 标准）。

Xshell 光标标准（xshellcn.com 官方说明 + xterm DECSCURSR）：
  * 样式三种：块 / 竖线 / 下划线；可闪烁。
  * vim 普通模式用实心块（CSI 2 q），insert 模式用竖线（CSI 6 q）。
核心回归：
  * vim 进 insert 后 ?25l 隐藏光标时，仍要能看到光标在哪（否则无法编辑）；
  * DECSCURSR 序列被 pyte 默认丢弃 → 本项目 TermStream 补 q 事件捕获形状。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.term_emulator import (  # noqa: E402
    _CURSOR_BAR, _CURSOR_BLOCK, _CURSOR_UNDER,
    TermScreen, TermStream, TerminalEmulator,
)

app = QApplication.instance() or QApplication([])
OK = 0
BAD = 0


def check(name, cond, detail=""):
    global OK, BAD
    if cond:
        OK += 1
        print(f"  ok   {name}")
    else:
        BAD += 1
        print(f"  FAIL {name}  {detail}")


def test_decscusr_capture():
    """DECSCURSR（CSI Ps q）被捕获为 cursor_shape。"""
    print("[1] DECSCURSR 光标形状捕获")
    s = TermScreen(40, 12)
    st = TermStream(s)
    check("默认实心块 shape=2", s.cursor_shape == 2, s.cursor_shape)
    st.feed("\x1b[6 q")   # insert 竖线
    check("CSI 6 q -> 竖线(6)", s.cursor_shape == 6, s.cursor_shape)
    check("6 归入 BAR", 6 in _CURSOR_BAR)
    st.feed("\x1b[2 q")   # normal 实心块
    check("CSI 2 q -> 块(2)", s.cursor_shape == 2, s.cursor_shape)
    check("2 归入 BLOCK", 2 in _CURSOR_BLOCK)
    st.feed("\x1b[4 q")   # 下划线
    check("CSI 4 q -> 下划线(4)", s.cursor_shape == 4, s.cursor_shape)
    check("4 归入 UNDER", 4 in _CURSOR_UNDER)
    st.feed("\x1b[q")     # 无参数容错
    check("CSI q 无参数不崩", s.cursor_shape in range(7), s.cursor_shape)


def test_cursor_always_visible_in_fullscreen():
    """全屏程序里 ?25l 隐藏光标时，光标仍要渲染出来（核心 bug 回归）。"""
    print("[2] insert 模式光标始终可见")
    emu = TerminalEmulator(cols=40, rows=12)
    emu.feed("\x1b[?1049h\x1b[2 qHello\x1b[1;6H")  # 普通模式，光标到第6列
    emu._render()
    html_normal = emu._last_html
    check("普通模式进入全屏", emu.in_alt is True)
    check("普通模式有高亮光标块",
          "text-decoration:underline" not in html_normal and "background-color:" in html_normal,
          html_normal[:200])

    # 模拟 vim 按 i：?25l 隐藏系统光标 + CSI 6 q 竖线 + 定位
    emu.feed("\x1b[?25l\x1b[6 q-- INSERT --\x1b[2;3H")
    emu._render()
    html_insert = emu._last_html
    check("insert 形状被记录", emu.screen.cursor_shape == 6, emu.screen.cursor_shape)
    check("?25l 后光标仍可见（竖线样式）",
          "text-decoration:underline" in html_insert, html_insert[:200])


def test_cursor_hidden_outside_alt():
    """非全屏输出尊重 ?25l（普通日志里的隐藏语义不改变）。"""
    print("[3] 非全屏尊重光标隐藏")
    s = TermScreen(40, 12)
    st = TermStream(s)
    st.feed("abc\x1b[?25l")
    check("?25l 后 hidden=True", s.cursor.hidden is True)
    st.feed("\x1b[?25h")
    check("?25h 后 hidden=False", s.cursor.hidden is False)


if __name__ == "__main__":
    test_decscusr_capture()
    test_cursor_always_visible_in_fullscreen()
    test_cursor_hidden_outside_alt()
    print(f"\n{OK} passed, {BAD} failed")
    sys.exit(1 if BAD else 0)
