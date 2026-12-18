"""FinalShell 风格命令行交互的锁定测试：底部命令栏工具行 / 历史 / 查找 / 双击Ctrl。

运行：.venv\\Scripts\\python.exe -u tests\\test_finalshell_ui.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_fsui_"))
os.environ["MYSHELL_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell import theme  # noqa: E402
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

app = QApplication.instance() or QApplication([])
app.setStyleSheet(theme.build_qss(theme.DARK))


def check(name: str, ok: bool, extra: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  {extra}" if extra and not ok else ""))
    assert ok, f"{name} -> {extra}"


store = ConfigStore(str(HOME))
SRV = {"id": "fsui", "name": "测试", "host": "127.0.0.1", "port": 22,
       "username": "root", "password": "x", "remember": False}
pg = SessionPage(SRV, store)
pg.resize(1000, 700)
pg.show()
app.processEvents()

# ---------------------------------------------------------------- 底部命令栏
check("有统一的命令栏容器", pg._command_bar.objectName() == "commandBar")
# 工具行（历史/选项/快捷/上传/下载/查找/字号/回底）已按需求删除
for name in ("btn_history", "btn_options", "btn_quick", "btn_upload",
             "btn_download", "btn_find", "btn_font", "btn_bottom", "cmd_hint"):
    check(f"工具行 {name} 已移除", not hasattr(pg, name))
check("历史菜单保留（Alt+↑ 用）", hasattr(pg, "history_menu"))
check("查找快捷键保留", hasattr(pg, "short_find"))
check("字号快捷键状态存在", hasattr(pg, "_term_font_px"))

# 批量仍在「执行」右侧（不破坏既有布局自检）
crow = pg._cmd_row
check("批量执行仍在「执行」右侧", crow.indexOf(pg.btn_batch) == crow.indexOf(pg.btn_run) + 1)

# ---------------------------------------------------------------- 历史
pg._history[:] = ["echo one", "echo two", "echo one"]
pg._fill_history_menu()
acts = [a.text() for a in pg.history_menu.actions() if a.text()]
check("历史去重且倒序", acts[:3] == ["echo one", "echo two"], str(acts))
pg._use_history_command("echo two")
check("点历史回填输入框", pg.cmd_input.text() == "echo two")

# ---------------------------------------------------------------- 查找条
check("查找条默认隐藏", not pg.find_bar.isVisible())
pg._toggle_find()
check("Ctrl+F / 查找按钮打开查找条", pg.find_bar.isVisible())
pg.find_input.setText("needle")
pg.append_line("a needle in text")
pg._find_text(True)
check("查找不报错", True)
pg.find_input.setText("")
QTest.keyClick(pg.find_input, Qt.Key_Escape)
app.processEvents()
check("Esc 关闭查找条", not pg.find_bar.isVisible())

# ---------------------------------------------------------------- 双击 Ctrl 切换焦点
pg.cmd_input.setFocus()
pg._last_ctrl_at = 0.0
QTest.keyClick(pg.cmd_input, Qt.Key_Control)   # 第一次：记录时间
app.processEvents()
QTest.keyClick(pg.cmd_input, Qt.Key_Control)   # 第二次：落在 0.4s 窗内 -> 切换
app.processEvents()
check("双击 Ctrl 把焦点从输入框切到终端", pg.out.hasFocus() or pg.term_emu.hasFocus())
focus_term = pg.out if pg.out.hasFocus() else pg.term_emu
pg._last_ctrl_at = 0.0
QTest.keyClick(focus_term, Qt.Key_Control)
app.processEvents()
QTest.keyClick(focus_term, Qt.Key_Control)
app.processEvents()
check("再双击 Ctrl 切回输入框", pg.cmd_input.hasFocus())

# ---------------------------------------------------------------- 终端视觉风格
dark = theme.PALETTES["dark"]
r = int(dark["TERM_BG"][1:3], 16)
b = int(dark["TERM_BG"][5:7], 16)
check("暗色终端为蓝灰底（蓝>红）", b > r, dark["TERM_BG"])
check("终端色写进 QSS", dark["TERM_BG"] in theme.build_qss("dark"))

print("ALL_FINAL_SHELL_UI_TESTS_PASSED")
