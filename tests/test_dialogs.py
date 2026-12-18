"""集成自检：新建 / 编辑连接、AI 设置 对话框的保存链路（离屏）。"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit

from myaishell.config_store import ConfigStore
from myaishell.dialogs import AISettingsDialog, ServerDialog
from myaishell.theme import QSS

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f"  {extra}"))
    if not cond:
        FAILS.append(name)


def fill_and_accept(fill):
    def handler():
        w = QApplication.activeModalWidget()
        if isinstance(w, QDialog):
            fill(w)
            w.accept()

    return handler


def main() -> int:
    app = QApplication([])
    app.setStyleSheet(QSS)
    from myaishell.main_window import MainWindow

    tmp = Path(tempfile.mkdtemp()) / "servers.json"
    win = MainWindow()
    win.store = ConfigStore(tmp)
    win.refresh_tree()

    def fill_server(dlg):
        if isinstance(dlg, ServerDialog):
            dlg.name_edit.setText("测试节点")
            dlg.host_edit.setText("10.9.9.9")
            dlg.port_spin.setValue(2222)
            dlg.user_edit.setText("root")
            dlg.pwd_edit.setText("secret")

    tick = QTimer()
    tick.timeout.connect(fill_and_accept(fill_server))
    tick.start(120)

    win.new_server()
    servers = win.store.servers()
    check("新建连接已落盘", len(servers) == 1 and servers[0]["host"] == "10.9.9.9", str(servers))
    check("端口/用户/密码写入", servers and servers[0]["port"] == 2222 and servers[0]["username"] == "root")
    check("列表已刷新", win.tree.topLevelItem(0).childCount() >= 1)

    sid = servers[0]["id"]

    def fill_edit(dlg):
        if isinstance(dlg, ServerDialog):
            dlg.host_edit.setText("10.9.9.10")

    tick.timeout.disconnect()
    tick.timeout.connect(fill_and_accept(fill_edit))
    win.edit_server(sid)
    check("编辑连接已生效", win.store.get(sid)["host"] == "10.9.9.10", str(win.store.get(sid)))

    def fill_ai(dlg):
        if isinstance(dlg, AISettingsDialog):
            dlg.rounds_spin.setValue(9)

    tick.timeout.disconnect()
    tick.timeout.connect(fill_and_accept(fill_ai))
    win.ai_settings()
    check("AI 设置已保存", win.store.ai.get("max_rounds") == 9, str(win.store.ai))

    tick.stop()
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
