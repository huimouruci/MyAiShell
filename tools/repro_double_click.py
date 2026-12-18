"""复现「测试连接成功、双击登录失败」。

用法：python tools/repro_double_click.py <sid>
读 dist/config/servers.json，按主窗口双击的那条路径构造 SessionPage，
把 connect_server 真正发出的参数打印出来，再等连接结果。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QTimer                      # noqa: E402
from PySide6.QtWidgets import QApplication             # noqa: E402

from myaishell import ui_session                        # noqa: E402
from myaishell.config_store import ConfigStore          # noqa: E402


def main() -> int:
    sid = sys.argv[1] if len(sys.argv) > 1 else "a16"
    store = ConfigStore(ROOT / "dist" / "config" / "servers.json")
    srv = store.get(sid)
    if not srv:
        print("没有这条记录", sid)
        return 2
    print("记录：", {k: (len(v) if k == "password" else v) for k, v in srv.items()})

    app = QApplication(sys.argv)
    page = ui_session.SessionPage(srv, store)

    # 拦截后台任务，把真正传给 open_connection 的参数打出来
    real_task = ui_session.BackgroundTask

    def spy(fn, *args, **kwargs):
        if fn is ui_session.open_connection:
            host, port, user, pwd, st, kind = (list(args) + ["", "", "", "", None, ""])[:6]
            print(f"open_connection -> host={host!r} port={port!r} user={user!r} "
                  f"kind={kind!r} pwd_len={len(pwd)} pwd_head={pwd[:1]!r} pwd_tail={pwd[-1:]!r}")
            print("   页面内 server.password 长度 =", len(page.server.get("password") or ""))
            print("   存储里 password 长度     =", len(store.get(sid).get("password") or ""))
        return real_task(fn, *args, **kwargs)

    ui_session.BackgroundTask = spy
    page.state_changed.connect(lambda s: print("状态 ->", s))
    page.message.connect(lambda m: print("提示 ->", m))

    QTimer.singleShot(12000, app.quit)
    app.exec()
    print("页面 connected =", page.connected)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
