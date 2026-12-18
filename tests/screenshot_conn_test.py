"""编辑服务器对话框 + 测试连接成功截图（开发自用）。

用法：
    python -u tests/screenshot_conn_test.py     # → docs/screenshot-test-conn.png

走 windows 平台插件，字体才正常；offscreen 下会全是方块。
端口探测是打桩的，不会真去连网络，也不写任何配置文件。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtWidgets import QApplication

from myaishell import conn_test as ct
from myaishell.dialogs import ServerDialog
from myaishell.theme import QSS


class StubStore:
    def host_record(self, host):
        return {}

    def groups(self):
        return ["机房", "默认"]


def main() -> int:
    app = QApplication([])
    app.setStyleSheet(QSS)

    orig = ct.tcp_open
    ct.tcp_open = lambda host, port, timeout=1.2: True     # 两个端口都通
    try:
        srv = {"id": "svn", "name": "SVN", "group": "机房", "host": "10.0.50.31",
               "port": 3389, "username": "administrator", "password": "bk100!!!",
               "remember": True, "note": ""}
        dlg = ServerDialog(None, srv, ["机房", "默认"], StubStore())
        dlg._test()
        deadline = time.time() + 3.0
        while time.time() < deadline and not dlg.hint.text().startswith("连接成功"):
            app.processEvents()
            time.sleep(0.02)
        print("hint:", dlg.hint.text(), flush=True)
        dlg.show()
        end = time.time() + 0.6
        while time.time() < end:
            app.processEvents()
            time.sleep(0.02)

        out = Path(__file__).resolve().parents[1] / "docs" / "screenshot-test-conn.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        ok = dlg.grab().save(str(out))
        print("saved" if ok else "save failed", out, flush=True)
    finally:
        ct.tcp_open = orig

    sys.stdout.flush()
    os._exit(0 if ok else 1)


if __name__ == "__main__":
    sys.exit(main())
