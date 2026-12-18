"""Ctrl+滚轮调整两个区域字号的锁定测试。

运行：.venv\\Scripts\\python.exe -u tests\\test_font_wheel.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_fontwheel_"))
os.environ["MYSHELL_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell import theme  # noqa: E402
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

app = QApplication.instance() or QApplication([])
app.setStyleSheet(theme.build_qss(theme.DARK))


def check(name: str, ok: bool, extra: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  {extra}" if extra and not ok else ""))
    assert ok, f"{name} -> {extra}"


def wheel(y: int, ctrl: bool = True) -> QWheelEvent:
    mods = Qt.ControlModifier if ctrl else Qt.NoModifier
    return QWheelEvent(QPointF(10, 10), QPointF(10, 10), QPoint(0, 0),
                       QPoint(0, y), Qt.NoButton, mods, Qt.NoScrollPhase, False)


store = ConfigStore(str(HOME))
SRV = {"id": "fw", "name": "测试", "host": "127.0.0.1", "port": 22,
       "username": "root", "password": "x", "remember": False}
pg = SessionPage(SRV, store)
pg.resize(1000, 700)
pg.show()
app.processEvents()

# 初始字号：命令行区 12，自然语言区 9，两区彼此独立
check("命令行区初始字号 12", pg._term_font_px == 12, str(pg._term_font_px))
check("自然语言区初始字号 9", pg._chat_font_px == 9, str(pg._chat_font_px))

# 先显式设一次字号，让 setFont 接管（抵消 QSS 的 13px 初始基准），
# 之后滚轮的步进基准就是这里设的值，便于精确断言。
pg._set_terminal_font(12)
pg._set_chat_font(9)

# --- 命令行区 Ctrl+滚轮向上放大 ---
t0 = pg._term_font_px
c0 = pg._chat_font_px
nl_ps_before = pg.nl_input.font().pointSize()
assert pg.eventFilter(pg.out, wheel(120)) is True
check("命令行区滚轮上滚 +1", pg._term_font_px == t0 + 1, str(pg._term_font_px))
check("命令行区滚轮不改自然语言区字号", pg._chat_font_px == c0, str(pg._chat_font_px))
check("out 字体跟随命令行字号", pg.out.font().pointSize() == t0 + 1,
      str(pg.out.font().pointSize()))
check("命令行区字体族 Consolas", pg.out.font().family() == "Consolas", pg.out.font().family())
check("cmd_input 跟随命令行字号", pg.cmd_input.font().pointSize() == t0 + 1,
      str(pg.cmd_input.font().pointSize()))
check("nl_input 不跟命令行字号", pg.nl_input.font().pointSize() == nl_ps_before,
      str(pg.nl_input.font().pointSize()))

# --- 自然语言区 Ctrl+滚轮向上放大 ---
assert pg.eventFilter(pg.chat, wheel(120)) is True
check("自然语言区滚轮上滚 +1", pg._chat_font_px == c0 + 1, str(pg._chat_font_px))
check("自然语言区滚轮不改命令行字号", pg._term_font_px == t0 + 1, str(pg._term_font_px))
check("chat 字体跟随自然语言字号", pg.chat.font().pointSize() == c0 + 1,
      str(pg.chat.font().pointSize()))
check("自然语言区字体族 YaHei", pg.chat.font().family() == "Microsoft YaHei UI",
      pg.chat.font().family())
check("nl_input 跟随自然语言字号", pg.nl_input.font().pointSize() == c0 + 1,
      str(pg.nl_input.font().pointSize()))

# --- 交互模拟器 viewport 也算命令行区 ---
assert pg.eventFilter(pg.term_emu.viewport(), wheel(120)) is True
check("交互模拟器滚轮也调命令行字号", pg._term_font_px == t0 + 2, str(pg._term_font_px))

# --- 向下滚动缩小 ---
assert pg.eventFilter(pg.out, wheel(-120)) is True
check("命令行区滚轮下滚 -1", pg._term_font_px == t0 + 1, str(pg._term_font_px))

# --- 未按住 Ctrl 时放行滚动，字号不变 ---
before_term, before_chat = pg._term_font_px, pg._chat_font_px
check("无 Ctrl 滚轮被放行", pg.eventFilter(pg.out, wheel(120, ctrl=False)) is False)
check("无 Ctrl 不改命令行字号", pg._term_font_px == before_term)
check("无 Ctrl 滚轮自然语言区放行", pg.eventFilter(pg.chat, wheel(120, ctrl=False)) is False)
check("无 Ctrl 不改自然语言字号", pg._chat_font_px == before_chat)

# --- 非目标控件不消费 ---
check("非目标控件滚轮放行", pg.eventFilter(pg.btn_send, wheel(120)) is False)

# --- 范围钳制 9..28 ---
pg._set_terminal_font(1)
check("命令行字号下限 9", pg._term_font_px == 9, str(pg._term_font_px))
pg._set_terminal_font(999)
check("命令行字号上限 28", pg._term_font_px == 28, str(pg._term_font_px))
pg._set_chat_font(1)
check("自然语言字号下限 9", pg._chat_font_px == 9, str(pg._chat_font_px))
pg._set_chat_font(999)
check("自然语言字号上限 28", pg._chat_font_px == 28, str(pg._chat_font_px))

# --- Ctrl+= / Ctrl+- 快捷键仍只调命令行区 ---
pg._set_terminal_font(12)
pg._set_chat_font(9)
pg._set_terminal_font(pg._term_font_px + 1)
check("快捷键路径仍调命令行字号", pg._term_font_px == 13, str(pg._term_font_px))
check("快捷键不碰自然语言字号", pg._chat_font_px == 9, str(pg._chat_font_px))

# --- 首次滚轮基于控件当前显示字号（QSS 13px），不会反向跳变 ---
pg2 = SessionPage({**SRV, "id": "fw2"}, ConfigStore(str(HOME)))
pg2.resize(1000, 700)
pg2.show()
app.processEvents()
base_pt = pg2._display_font_pt(pg2.out)
check("QSS 初始字号可折算为 pt", base_pt is not None and base_pt > 0, str(base_pt))
assert pg2.eventFilter(pg2.out, wheel(-120)) is True  # 首次即下滚，应缩小
check("首次下滚按显示字号缩小而非跳大", pg2._term_font_px == base_pt - 1,
      f"base={base_pt} got={pg2._term_font_px}")

print("ALL PASS")
