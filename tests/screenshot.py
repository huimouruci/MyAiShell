"""离屏截图，用于检查界面排版（开发自用）。

用法：
    python -u tests/screenshot.py           # 有服务器时的主界面 → docs/screenshot-main.png
    python -u tests/screenshot.py --empty   # 首次启动的空列表 → docs/screenshot-empty.png

截图用的演示服务器只注入内存，不会写进 config/servers.json。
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

from myaishell.theme import QSS
from myaishell.ui_session import SessionPage

DEMO_SERVER = {
    "id": "demo-shot",
    "name": "演示服务器",
    "group": "演示分组",
    "host": "10.0.0.10",
    "port": 22,
    "username": "root",
    "password": "",
    "remember": True,
    "note": "截图用的演示数据，不落盘",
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
        """跳过真实连接，直接摆出已连接的样子。"""
        self.session = StubSession()
        self.connected = True
        self.state_label.setText("● 已连接")
        self.state_label.setStyleSheet("color:#4cc38a;")
        self._update_prompt()
        self.append_info("连接成功")
        self.append_output("Welcome to Linux node-demo\nLast login: Thu Oct 29 17:15:49 2026 from 10.0.0.1\n")
        self.append_cmd("df -h")
        self.append_output(
            "Filesystem      Size  Used Avail Use% Mounted on\n"
            "/dev/vda1       118G   45G   68G  40% /\n"
            "tmpfs            16G     0   16G   0% /dev/shm\n"
            "/dev/vdb1       1.8T  1.2T  570G  68% /data\n"
        )
        self.append_info("AI 任务：看看 /data 下占用最大的目录，超过 100G 的帮我列出来")
        self._chat_line("user", "看看 /data 下占用最大的目录，超过 100G 的帮我列出来")
        self._chat_line("assistant", "先只读探查磁盘占用：du -h --max-depth=1 /data | sort -rh | head -n 10")
        self._on_agent_message("cmd", "du -h --max-depth=1 /data | sort -rh | head -n 10")
        self.append_output("1.2T\t/data/models\n480G\t/data/datasets\n65G\t/data/logs\n120G\t/data/backup\n")
        self._chat_line("result", "执行成功\n1.2T\t/data/models\n480G\t/data/datasets\n65G\t/data/logs")
        self._chat_line("assistant", "/data/models 占 1.2T，/data/backup 120G 超过阈值；已达成目标，未做任何修改。")


def main() -> int:
    from myaishell.main_window import MainWindow

    empty = "--empty" in sys.argv[1:]
    print("init", flush=True)
    app = QApplication([])
    app.setStyleSheet(QSS)
    win = MainWindow()
    win.resize(1400, 860)

    if not empty:
        # 只在内存里放一台演示服务器，不写配置文件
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
    win.show()

    out_name = "screenshot-empty.png" if empty else "screenshot-main.png"
    out = Path(__file__).resolve().parents[1] / "docs" / out_name
    out.parent.mkdir(parents=True, exist_ok=True)

    # 不进 app.exec()：让窗口把首帧画完就截图，然后直接退出。
    # 之前用 QTimer + app.exec() + app.quit() 收尾，偶尔会在进程退出阶段
    # 卡住被信号杀掉，连跑它的命令都会一起终止；手动 pump 事件没有这个竞态。
    deadline = time.time() + 1.2
    while time.time() < deadline:
        app.processEvents()
        time.sleep(0.02)
    ok = win.grab().save(str(out))
    print("saved" if ok else "save failed", out, flush=True)
    sys.stdout.flush()
    os._exit(0 if ok else 1)


if __name__ == "__main__":
    sys.exit(main())
