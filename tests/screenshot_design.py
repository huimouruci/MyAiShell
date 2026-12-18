"""为设计规范生成三张关键界面截图（开发自用）：

    python -u tests/screenshot_design.py

产出：
    docs/screenshot-design-main.png      主界面（暗色四区结构）
    docs/screenshot-design-approval.png  命令确认弹窗（普通修改类）
    docs/screenshot-design-danger.png    高危操作确认弹窗（红色系）

演示数据只注入内存，不落盘。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from myaishell.dialogs import ApprovalDialog
from myaishell.theme import QSS
from myaishell.ui_session import SessionPage

DEMO_SERVER = {
    "id": "demo-shot", "name": "演示服务器", "group": "演示分组",
    "host": "10.0.0.10", "port": 22, "username": "root",
    "password": "", "remember": True, "note": "截图用的演示数据，不落盘",
}


class StubSession:
    def __init__(self):
        self.cwd = "/root/workspace"
        self.host = "10.0.0.10"
        self.username = "root"
        self.password = "x"
        self.env_info = "Linux 5.10.0\nnode-demo\nroot"


class DemoPage(SessionPage):
    def connect_server(self):
        self.session = StubSession()
        self.connected = True
        self.state_label.setText("● 已连接")
        self.state_label.setStyleSheet("color:#4cc38a;")
        self._update_prompt()
        self.append_info("连接成功")
        self.append_output("Welcome to Linux node-demo\n")
        self.append_cmd("df -h")
        self.append_output(
            "Filesystem      Size  Used Avail Use% Mounted on\n"
            "/dev/vda1       118G   45G   68G  40% /\n"
        )
        self._chat_line("user", "看看 /data 下占用最大的目录，超过 100G 的帮我列出来")
        self._chat_line("assistant", "先只读探查磁盘占用：du -h --max-depth=1 /data | sort -rh | head -n 10")
        self._chat_line("result", "执行成功\n1.2T\t/data/models\n120G\t/data/backup")
        self._chat_line("assistant", "/data/models 占 1.2T，/data/backup 120G 超过阈值；已达成目标，未做任何修改。")


def _pump(app, seconds=1.2):
    deadline = time.time() + seconds
    while time.time() < deadline:
        app.processEvents()
        time.sleep(0.02)


def main() -> int:
    app = QApplication([])
    app.setStyleSheet(QSS)
    from myaishell.main_window import MainWindow

    win = MainWindow()
    win.resize(1440, 960)
    win.store.data["groups"] = [DEMO_SERVER["group"]]
    win.store.data["servers"] = [dict(DEMO_SERVER)]
    srv = dict(DEMO_SERVER)
    page = DemoPage(srv, win.store, win)
    win.pages[srv["id"]] = page
    idx = win.tabs.addTab(page, srv["name"])
    win.tabs.setCurrentIndex(idx)
    if win.tabs.widget(0) is win.welcome:
        win.tabs.removeTab(0)
    win.refresh_tree()
    win._refresh_status()
    theme_key = os.environ.get("MYAISHELL_SHOT_THEME", "dark")
    win.set_ui_theme(theme_key)       # 主截图默认暗色；设 MYAISHELL_SHOT_THEME=light 出亮色版
    win.show()
    _pump(app, 1.0)

    # 给自然语言区更多竖向空间，让命令预览卡片完整露出
    try:
        page.split.setSizes([200, 680])
    except Exception:
        pass

    # 1) 主界面
    name = "screenshot-design-main.png" if theme_key == "dark" else f"screenshot-design-main-{theme_key}.png"
    out = Path(__file__).resolve().parents[1] / "docs" / name
    win.grab().save(str(out))
    print("saved", out, flush=True)
    if theme_key != "dark":          # 亮色版只出主界面，别把暗色弹窗图覆盖掉
        os._exit(0)

    # 2) 命令确认弹窗（中风险：中性卡片）
    page._current_goal = "把 /data/logs 下 7 天前的日志归档到 /data/archive"
    if getattr(page, "nl_input", None) is not None:
        page.nl_input.setText("清理 /tmp 下 7 天前的日志")
    _pump(app, 0.4)
    mid = ApprovalDialog(
        win,
        ["mkdir -p /data/archive",
         "find /data/logs -type f -mtime +7 -exec mv {} /data/archive/ \\;"],
        "该操作会移动 7 天前的日志文件到归档目录",
        ai=win.store.ai, goal=page._current_goal,
    )
    mid.show()
    _pump(app, 0.6)
    out = Path(__file__).resolve().parents[1] / "docs" / "screenshot-design-approval.png"
    mid.grab().save(str(out))
    print("saved", out, flush=True)
    mid.close()

    # 3) 高危操作确认弹窗（红色系）
    dlg = ApprovalDialog(
        win,
        ["rm -rf /data/backup/*",
         "find /data -type f -name '*.tmp' -delete"],
        "该命令将递归删除 /data/backup 下所有文件，且不可恢复",
        ai=win.store.ai, goal="清理 /data/backup 全部内容",
    )
    dlg.show()
    # 勾选"我已知晓风险"，使红色确认按钮进入启用（红色）状态，便于展示危险态视觉
    if getattr(dlg, "chk_ack", None) is not None:
        dlg.chk_ack.setChecked(True)
    _pump(app, 0.6)
    out = Path(__file__).resolve().parents[1] / "docs" / "screenshot-design-danger.png"
    dlg.grab().save(str(out))
    print("saved", out, flush=True)
    dlg.close()

    os._exit(0)


if __name__ == "__main__":
    sys.exit(main())
