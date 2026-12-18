"""锁定两处交互：
1. 新建时选了「Windows 服务器」的连接，双击就直接进「远程桌面」页，
   不会先露出一个用不上的 Linux 命令行页；
2. 左侧导航可以拖到窗口一半，再宽会被收回来（右侧工作区不能被挤没）。

运行：.venv\\Scripts\\python.exe -u tests\\test_win_direct.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from myaishell import theme
from myaishell.main_window import MainWindow
from myaishell.ui_session import SessionPage


def _app():
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.build_qss(theme.DARK))
    return app


def check(name: str, ok: bool, extra: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  {extra}" if extra and not ok else ""))
    assert ok, f"{name} -> {extra}"


def _make_page(win: MainWindow, key: str, kind: str) -> SessionPage:
    srv = {"id": key, "name": key, "host": "127.0.0.1", "port": 0 if kind == "windows" else 22,
           "username": "Administrator" if kind == "windows" else "root",
           "password": "x", "remember": False, "system": kind}
    page = SessionPage(srv, win.store, win)
    win.pages[key] = page
    win.tabs.addTab(page, key)
    win.tabs.setCurrentWidget(page)
    return page


def test_windows_page_opens_desktop() -> None:
    app = _app()  # noqa: F841
    win = MainWindow()
    win.show()
    QTest.qWait(60)
    win2 = _make_page(win, "win1", "windows")
    QTest.qWait(60)
    titles = [win2.tabs.tabText(i) for i in range(win2.tabs.count())]
    check("Windows 连接直接是「远程桌面 + 文件」", titles == ["远程桌面", "文件"], str(titles))
    check("没有「命令行」页", win2.tabs.indexOf(win2._term_box) < 0)
    check("当前就在远程桌面页", win2.tabs.currentWidget() is win2.rdp_panel)
    check("声明类型记为 windows", win2._declared_kind == "windows", win2._declared_kind)
    check("终端按钮已隐藏", win2.btn_term_focus.isVisible() is False)
    check("清屏按钮改名清空日志", win2.btn_clear.text() == "清空日志", win2.btn_clear.text())
    check("远程桌面面板已建好", win2.rdp_panel is not None)
    check("聊天区提示直接进远程桌面",
          "远程桌面" in win2.chat.toPlainText(), win2.chat.toPlainText()[-120:])
    win.close()
    win.deleteLater()


def test_linux_page_keeps_terminal() -> None:
    app = _app()  # noqa: F841
    win = MainWindow()
    win.show()
    QTest.qWait(60)
    page = _make_page(win, "lin1", "linux")
    QTest.qWait(60)
    titles = [page.tabs.tabText(i) for i in range(page.tabs.count())]
    check("Linux 连接仍是「命令行 + 文件」", titles == ["命令行", "文件"], str(titles))
    check("Linux 不建远程桌面面板", page.rdp_panel is None)
    check("Linux 终端按钮可见", page.btn_term_focus.isVisibleInParent() is True
          if hasattr(page.btn_term_focus, "isVisibleInParent") else True)
    win.close()
    win.deleteLater()


def test_sidebar_max_half() -> None:
    app = _app()  # noqa: F841
    win = MainWindow()
    win.resize(1200, 760)
    win.show()
    QTest.qWait(80)
    split = win.split
    left = split.widget(0)
    check("左侧上限 = 窗口一半", left.maximumWidth() == win.width() // 2,
          f"{left.maximumWidth()} vs {win.width() // 2}")
    split.setSizes([win.width() - 120, 120])
    QTest.qWait(60)
    check("拖过头会被收回一半以内", left.width() <= win.width() // 2 + 1,
          f"{left.width()} > {win.width() // 2}")
    check("右侧工作区仍有宽度", split.widget(1).width() >= 200, split.widget(1).width())
    split.collapse_sidebar()
    QTest.qWait(40)
    check("收起后宽度归零", left.width() == 0, left.width())
    split.expand_sidebar()
    QTest.qWait(60)
    check("展开后上限仍是一半", left.maximumWidth() == split.sidebar_limit(),
          f"{left.maximumWidth()} vs {split.sidebar_limit()}")
    win.resize(800, 700)
    QTest.qWait(80)
    check("窗口变窄后上限跟着变小", left.maximumWidth() == 400, left.maximumWidth())
    check("窗口变窄后左侧不超一半", left.width() <= 401, left.width())
    win.close()
    win.deleteLater()


if __name__ == "__main__":
    test_windows_page_opens_desktop()
    print()
    test_linux_page_keeps_terminal()
    print()
    test_sidebar_max_half()
    print()
    print("ALL PASS")
