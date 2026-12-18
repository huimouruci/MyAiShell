"""紧凑化 UI 的锁定测试：左侧不带「连接」标题行 / 会话页标签更矮 /
模型下拉贴在发送按钮左侧 / 聊天每条消息独立成行。

运行：.venv\\Scripts\\python.exe -u tests\\test_compact_ui.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from myaishell import theme
from myaishell.exit_codes import result_line
from myaishell.main_window import MainWindow
from myaishell.ui_session import SessionPage


def _app():
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.build_qss(theme.DARK))
    return app


def check(name: str, ok: bool, extra: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  {extra}" if extra and not ok else ""))
    assert ok, f"{name} -> {extra}"


def _open_page(win: MainWindow) -> SessionPage:
    srv = {"id": "cu", "name": "紧凑", "host": "127.0.0.1", "port": 22,
           "username": "root", "password": "x", "remember": False}
    page = SessionPage(srv, win.store, win)
    win.pages["cu"] = page
    win.tabs.addTab(page, "紧凑")
    win.tabs.setCurrentWidget(page)
    return page


def test_left_nav() -> None:
    win = MainWindow()
    try:
        check("左侧不再有「连接」标题行", not hasattr(win, "btn_nav") and not hasattr(win, "lbl_count"))
        root = win.tree.topLevelItem(0)
        check("台数并进树根节点", root is not None and "台" in root.text(0), root.text(0) if root else "")
        check("搜索框仍在", win.search.isVisible() or win.search is not None)
    finally:
        win.close()
        win.deleteLater()
        QTest.qWait(20)


def test_page_tabs_and_combo() -> None:
    win = MainWindow()
    win.show()
    page = _open_page(win)
    page.shutdown()
    QTest.qWait(30)
    try:
        h = page.tabs.tabBar().height()
        check("会话页「命令行 / 文件」标签已压矮（≤30px）", h <= 30, str(h))
        check("标签栏贴着会话页顶部", page.tabs.tabBar().geometry().top() == 0,
              str(page.tabs.tabBar().geometry()))
        combo, send = page.ai_model_combo, page.btn_send
        check("模型下拉在发送按钮左侧", combo.x() + combo.width() <= send.x(),
              f"{combo.x()}+{combo.width()} vs {send.x()}")
        check("模型下拉与发送按钮同一行", abs(combo.y() - send.y()) <= 4,
              f"{combo.y()} vs {send.y()}")
    finally:
        page.shutdown()
        page.deleteLater()
        win.close()
        win.deleteLater()
        QTest.qWait(20)


def test_chat_lines() -> None:
    win = MainWindow()
    page = _open_page(win)
    page.shutdown()
    try:
        page._chat_line("user", "跳到 /xxdata")
        page._chat_line("cmd", "ls -ld /xxdata")
        page._chat_line("result", "退出码 2 · 用法或参数有误")
        page._chat_line("warn", "常见原因：参数写错")
        page._chat_line("result", result_line(0))
        lines = [x for x in page.chat.toPlainText().splitlines() if x.strip()]
        check("每条消息各占一行（不再挤成一行）", len(lines) == 5, f"{len(lines)}: {lines}")
        check("第一行是用户指令", lines[0].startswith("[我]"), lines[0])
        check("执行与结果各自独立", lines[1].startswith("[执行]") and lines[2].startswith("[结果]"), str(lines))
        check("注意单独一行", lines[3].startswith("[注意]"), lines[3])
        check("成功只写「执行成功」，不带退出码 0", lines[4] == "[结果] 执行成功", lines[4])
    finally:
        page.shutdown()
        page.deleteLater()
        win.close()
        win.deleteLater()
        QTest.qWait(20)


if __name__ == "__main__":
    _app()
    test_left_nav()
    test_page_tabs_and_combo()
    test_chat_lines()
    print("\n全部通过")
