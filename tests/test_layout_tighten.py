"""锁定本轮三处细节：
1. 主标签栏与会话页「命令行」标签之间不再留一整条空带（隐形标签栏必须真隐藏）；
2. 切换大模型不弹提示（底边弹窗会挡住输入行）；
3. 大模型下拉一律向上展开（向下弹会被窗口裁掉且压住鼠标造成误选）。

运行：.venv\\Scripts\\python.exe -u tests\\test_layout_tighten.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from myaishell import theme
from myaishell.main_window import MainWindow
from myaishell.ui_session import SessionPage, UpwardComboBox


def _app():
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.build_qss(theme.DARK))
    return app


def check(name: str, ok: bool, extra: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  {extra}" if extra and not ok else ""))
    assert ok, f"{name} -> {extra}"


def _open_page(win: MainWindow) -> SessionPage:
    srv = {"id": "lt", "name": "紧凑", "host": "127.0.0.1", "port": 22,
           "username": "root", "password": "x", "remember": False}
    page = SessionPage(srv, win.store, win)
    win.pages["lt"] = page
    win.tabs.addTab(page, "紧凑")
    win.tabs.setCurrentWidget(page)
    return page


def test_no_blank_band() -> None:
    win = MainWindow()
    win.show()
    page = _open_page(win)
    QTest.qWait(80)
    try:
        bar = win.session_bar
        bar_bottom = bar.mapTo(win, QPoint(0, bar.height())).y()
        page_top = page.mapTo(win, QPoint(0, 0)).y()
        gap = page_top - bar_bottom
        check("主标签栏与会话页之间只留一条缝（≤2px）", 0 <= gap <= 2,
              f"gap={gap} bar_bottom={bar_bottom} page_top={page_top}")
        check("内容栈自带的标签栏已真正隐藏", not win.tabs.tabBar().isVisible(),
              f"visible={win.tabs.tabBar().isVisible()}")
        tab_top = page.tabs.tabBar().mapTo(win, QPoint(0, 0)).y()
        check("「命令行 / 文件」标签仍贴着会话页顶部（2px 内）", 0 <= tab_top - page_top <= 2,
              f"tab_top={tab_top} page_top={page_top}")
    finally:
        page.shutdown()
        page.deleteLater()
        win.close()
        win.deleteLater()
        QTest.qWait(20)


def test_no_toast_on_model_change() -> None:
    win = MainWindow()
    page = _open_page(win)
    page.shutdown()
    try:
        msgs: list[str] = []
        page.message.connect(msgs.append)
        combo = page.ai_model_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("DeepSeek", "pid-1")
        combo.blockSignals(False)
        page.store.set_active_ai = lambda pid: {"name": "DeepSeek", "model": "deepseek-flash"}
        page._on_ai_profile_changed(0)
        check("切换模型不再弹提示", not msgs, str(msgs))
    finally:
        page.shutdown()
        page.deleteLater()
        win.close()
        win.deleteLater()
        QTest.qWait(20)


def test_popup_opens_upward() -> None:
    win = MainWindow()
    win.show()
    page = _open_page(win)
    QTest.qWait(80)
    try:
        combo = page.ai_model_combo
        check("模型下拉用的是向上弹出控件", isinstance(combo, UpwardComboBox), type(combo).__name__)
        combo.blockSignals(True)
        combo.clear()
        for i in range(5):
            combo.addItem(f"模型 {i}", f"p{i}")
        combo.blockSignals(False)
        before = combo.currentIndex()
        combo.showPopup()
        QTest.qWait(120)
        popup = combo.view().window()
        top = combo.mapToGlobal(QPoint(0, 0))
        bottom = popup.geometry().bottom()
        check("下拉层整体位于控件上方", bottom <= top.y() + 1,
              f"popup_bottom={bottom} combo_top={top.y()}")
        check("弹出后没有误选别的模型", combo.currentIndex() == before,
              f"{before} -> {combo.currentIndex()}")
        combo.hidePopup()
    finally:
        page.shutdown()
        page.deleteLater()
        win.close()
        win.deleteLater()
        QTest.qWait(20)


if __name__ == "__main__":
    _app()
    test_no_blank_band()
    test_no_toast_on_model_change()
    test_popup_opens_upward()
    print("\n全部通过")
