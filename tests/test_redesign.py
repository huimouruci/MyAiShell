"""本次界面重构的锁定性测试：设计 token + 左右两栏主窗口 + 命令确认弹窗 + 高危弹窗。

运行：.venv\\Scripts\\python.exe -u tests\\test_redesign.py
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QObject
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFrame, QLabel, QStatusBar, QPushButton, QTabBar,
)

from myaishell import theme
from myaishell.ai_engine import classify, is_dangerous
from myaishell.dialogs import ApprovalDialog
from myaishell.main_window import MainWindow

QSS = theme.build_qss(theme.DARK)


def _app():
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(QSS)
    return app


def check(name: str, ok: bool, extra: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  {extra}" if extra and not ok else ""))
    assert ok, f"{name} -> {extra}"


def _by_obj(widget, name: str):
    for obj in widget.findChildren(QObject):
        if obj.objectName() == name:
            return obj
    return None


# ---------------------------------------------------------------- 设计 token
def test_tokens() -> None:
    bg = theme.PALETTES[theme.DARK]["BG"]
    check("暗色背景非纯黑", bg not in ("#000000", "#000", "black"), bg)
    for name in theme.THEME_ORDER:
        p = theme.PALETTES[name]
        for key in ("BG", "PANEL", "TEXT", "MUTED", "ACCENT", "OK", "WARN", "DANGER", "BORDER"):
            check(f"{name} 含 {key}", p.get(key, "").startswith("#"), p.get(key, ""))
    # 0px 仅用于 QTabBar::tab 的 border-bottom / QProgressBar 等无需圆角部位，允许
    radii = set(re.findall(r"border-radius:\s*(\d+)px", QSS))
    check("圆角仅 0/4/6/7/8px（无大于8的大圆角）", radii <= {"0", "4", "6", "7", "8"}, str(radii))
    check("无大于8px的大圆角", max(map(int, radii)) <= 8, str(radii))
    sizes = set(re.findall(r"font-size:\s*(\d+)px", QSS))
    check("字号仅 12/13/14/16", sizes <= {"12", "13", "14", "16"}, str(sizes))
    check("暗色强调色为蓝", theme.PALETTES[theme.DARK]["ACCENT"].lower().startswith("#4"),
          theme.PALETTES[theme.DARK]["ACCENT"])


# ---------------------------------------------------------------- 危险命令识别
def test_danger_patterns() -> None:
    dangerous = [
        "rm -rf /data/backup/*", "rm -rf /", "rm -rf /*",
        "find /data -type f -name '*.tmp' -delete", "find / -exec rm {} \\;",
        "dd if=/dev/zero of=/dev/sda", "shutdown -h now", "mkfs.ext4 /dev/sdb1",
        "chmod -R 777 /", "userdel -r alice",
    ]
    safe = [
        "df -h", "rm -f /tmp/foo", "rm /tmp/foo", "mkdir -p /data/archive",
        "find /data -mtime +7 -name '*.tmp'", "ls -l /var/log",
    ]
    for c in dangerous:
        check(f"高危判定: {c}", is_dangerous(c))
    for c in safe:
        check(f"非高危: {c}", not is_dangerous(c))
    check("df -h 判为只读(免确认)", classify("df -h")[0] is False)
    check("mkdir 判为需确认", classify("mkdir -p /data/x")[0] is True)


# ---------------------------------------------------------------- 命令确认弹窗
def test_approval_dialog_normal() -> None:
    """风险命令改回模态弹窗：普通修改类用中性确认框，不再嵌非模态卡片。"""
    _app()
    dlg = ApprovalDialog(
        None,
        ["mkdir -p /data/archive",
         "cp /data/logs/old.log /data/archive/"],
        "该操作会归档旧日志", ai={}, goal="把 /data/logs 下的旧日志归档",
    )
    check("普通确认框标题=命令预览与确认", dlg.windowTitle() == "命令预览与确认", dlg.windowTitle())
    check("普通态不是红色高危模式", dlg.objectName() == "approvalDialog", dlg.objectName())
    check("普通态无强制勾选框", getattr(dlg, "chk_ack", None) is None)
    allow = [b for b in dlg.findChildren(QPushButton) if b.text() == "允许执行"]
    check("允许执行按钮存在且可用", bool(allow) and allow[0].isEnabled())

    import inspect

    import myaishell.ui_session as _us
    from myaishell.ui_session import SessionPage
    src = inspect.getsource(SessionPage._on_need_approval)
    check("审批走 ApprovalDialog 模态", "ApprovalDialog" in src and "exec()" in src)
    check("会话页不再挂内嵌预览卡片", "preview_host" not in inspect.getsource(_us))


# ---------------------------------------------------------------- 高危弹窗红色模式
def test_danger_dialog() -> None:
    _app()
    dlg = ApprovalDialog(
        None, ["rm -rf /data/backup/*", "find /data -name '*.tmp' -delete"],
        "该命令将递归删除 /data/backup 下所有文件，且不可恢复",
        goal="清理 /data/backup 全部内容",
    )
    check("高危标题", dlg.windowTitle() == "高危操作确认", dlg.windowTitle())
    check("高危红色边框(objectName=dangerDialog)", dlg.objectName() == "dangerDialog", dlg.objectName())
    check("高危警示条(dangerBar)存在",
          _by_obj(dlg, "dangerBar") is not None)
    ack = dlg.findChild(QCheckBox)
    check("知晓风险勾选框存在", ack is not None and "知晓风险" in ack.text(), ack.text() if ack else "")
    ok_btn = next((b for b in dlg.findChildren(QPushButton) if b.property("danger")), None)
    check("红色允许执行按钮存在", ok_btn is not None)
    if ok_btn is not None:
        check("未勾选时禁用", ok_btn.isEnabled() is False)
        if ack is not None:
            ack.setChecked(True)
            check("勾选后启用", ok_btn.isEnabled() is True)
    reject = next((b for b in dlg.findChildren(QPushButton) if b.text() == "拒绝"), None)
    check("拒绝按钮存在", reject is not None)
    if reject is not None:
        check("拒绝是默认焦点", reject.autoDefault() or reject.isDefault())
    all_text = " ".join(w.text() for w in dlg.findChildren(QLabel) + dlg.findChildren(QPushButton))
    check("弹窗无赞助入口", "赞助" not in all_text, all_text[:80])
    dlg.close()


# ---------------------------------------------------------------- 四区主窗口结构
def test_main_window_structure() -> None:
    _app()
    os.environ["MYSHELL_HOME"] = tempfile.mkdtemp(prefix="myshell_rd_")
    w = MainWindow()
    w.resize(1440, 900)
    check("窗口标题=MyAIShell服务器与网络管理系统", w.windowTitle() == "MyAIShell服务器与网络管理系统",
          w.windowTitle())
    check("左右布局: 左侧导航(leftNav)", _by_obj(w, "leftNav") is not None)
    check("顶部工具条已移除(topToolbar 不存在)", _by_obj(w, "topToolbar") is None)
    check("底部状态栏已移除(statusBar 未创建)", w.findChild(QStatusBar) is None)
    check("会话标签栏(sessionTabsBar)存在", _by_obj(w, "sessionTabsBar") is not None)
    check("起始页展示使用说明(欢迎页内嵌 helpDoc)",
          _by_obj(w, "helpDoc") is not None)
    wb = getattr(w, "welcome_browser", None)
    if wb is not None:
        check("起始页内嵌使用说明文档(功能特色)", "功能特色" in (wb.toPlainText() or ""),
              (wb.toPlainText() or "")[:40])
    title_lbl = next((lbl for lbl in w.findChildren(QLabel)
                      if lbl.property("role") == "pageTitle"), None)
    if title_lbl is not None:
        check("起始页标题含「使用说明」", "使用说明" in (title_lbl.text() or ""), title_lbl.text())
    check("会话标签栏存在", len(w.findChildren(QTabBar)) >= 1)
    tool_actions = [a.text() for a in w.menus["工具"].actions()]
    view_actions = [a.text() for a in w.menus["视图"].actions()]
    check("风格设置双入口",
          ("风格设置" in tool_actions) and ("风格设置" in view_actions),
          f"{tool_actions} | {view_actions}")
    help_actions = [a.text() for a in w.menus["帮助"].actions()]
    check("帮助含使用说明", "使用说明" in help_actions, str(help_actions))
    check("帮助默认不含赞助（showDonate=0）", "赞助" not in help_actions, str(help_actions))


def main() -> int:
    test_tokens()
    test_danger_patterns()
    test_approval_dialog_normal()
    test_danger_dialog()
    test_main_window_structure()
    print("\n全部通过（0 失败）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
