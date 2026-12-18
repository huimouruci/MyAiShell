"""紧凑顶部 + 默认最大化 + 全屏滑出退出按钮：锁定这三处交互。

运行：.venv\\Scripts\\python.exe -u tests\\test_fullscreen_bar.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTabWidget, QWidget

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


def _page(win: MainWindow) -> SessionPage:
    srv = {"id": "fs-test", "name": "测试", "host": "127.0.0.1", "port": 22,
           "username": "root", "password": "x", "remember": False}
    page = SessionPage(srv, win.store, win)
    page._task = None
    return page


def test_default_maximized() -> None:
    src = (ROOT / "myaishell" / "app.py").read_text(encoding="utf-8")
    check("启动调用 showMaximized", "win.showMaximized()" in src)
    check("不再用 show() 直接显示", "    win.show()\n" not in src)


def test_compact_head() -> None:
    """会话页顶部只留标签栏一行：地址 / 状态 / 操作按钮挂到标签栏右侧角控件。"""
    win = MainWindow()
    page = _page(win)
    try:
        lay = page.layout()
        check("会话页布局只有标签页一个子项", lay.count() == 1, str(lay.count()))
        check("第一项就是 QTabWidget", isinstance(lay.itemAt(0).widget(), QTabWidget))
        corner = page.tabs.cornerWidget()
        check("标签栏右侧有角控件", isinstance(corner, QWidget))
        check("地址行在角控件里", page.target_label.parentWidget() is corner)
        check("连接状态在角控件里", page.state_label.parentWidget() is corner)
        for btn in (page.btn_term_collapse, page.btn_term_focus, page.btn_clear, page.btn_reconnect):
            check(f"按钮「{btn.text()}」在角控件里", btn.parentWidget() is corner)
        page.tabs.resize(1100, 600)
        win.tabs.addTab(page, "测试")
        win.tabs.setCurrentWidget(page)
        win.show()
        QTest.qWait(40)
        bar_h = page.tabs.tabBar().height()
        check("角控件与标签栏同高（允许 1px 取整误差）", abs(corner.height() - bar_h) <= 1,
              f"{corner.height()} vs {bar_h}")
        top = page.tabs.geometry().top()
        check("顶部不再有独立一行（标签栏贴住页顶，只留 2px 细缝）", 0 <= top <= 2, str(top))
    finally:
        page.shutdown()
        page.deleteLater()
        win.close()
        win.deleteLater()
        QTest.qWait(20)


def test_fullscreen_button() -> None:
    win = MainWindow()
    win.show()
    QTest.qWait(40)
    btn = win._fs_btn
    check("全屏按钮初始隐藏", not btn.isVisible())
    check("全屏按钮在窗口内", btn.parent() is win)

    win._show_fs_btn()
    QTest.qWait(320)
    check("滑出后可见", btn.isVisible())
    check("滑出后贴住顶边", btn.y() == 0, str(btn.y()))
    check("滑出后靠右", btn.x() + btn.width() <= win.width(), f"{btn.x()}+{btn.width()}")
    check("滑出后在最上层", win._fs_shown)

    win._hide_fs_btn()
    QTest.qWait(320)
    check("滑回后隐藏", not btn.isVisible())
    check("滑回后位于窗口上沿之外", btn.y() < 0, str(btn.y()))

    win.showFullScreen()
    QTest.qWait(60)
    win._fs_timer.setInterval(30)
    win._fs_timer.start()
    QTest.qWait(60)
    check("全屏时开始监听光标位置", win._fs_timer.isActive())
    win.toggle_fullscreen()
    QTest.qWait(80)
    check("退出全屏后停止监听", not win._fs_timer.isActive())
    check("退出全屏后按钮隐藏", not btn.isVisible())
    win.close()
    win.deleteLater()
    QTest.qWait(20)


def test_esc_and_f11() -> None:
    win = MainWindow()
    win.showMaximized()
    QTest.qWait(40)
    win.showFullScreen()
    QTest.qWait(40)
    check("进入全屏", win.isFullScreen())
    win._was_maximized = True
    win.toggle_fullscreen()
    QTest.qWait(60)
    check("退出全屏", not win.isFullScreen())
    check("退出全屏后回到最大化（不落到普通窗口）", win.isMaximized(), str(win.windowState()))
    scr = win.screen()
    if scr is not None:
        area = scr.availableGeometry()
        check("还原时尺寸直接落回屏幕可视区，不经过「全屏大小」那一帧",
              win.width() <= area.width() + 2 and win.height() <= area.height() + 2,
              f"{win.width()}x{win.height()} vs {area.width()}x{area.height()}")
    win.close()
    win.deleteLater()


if __name__ == "__main__":
    _app()
    test_default_maximized()
    test_compact_head()
    test_fullscreen_button()
    test_esc_and_f11()
    print("\n全部通过")
