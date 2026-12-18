"""三套风格 + 赞助页截图（开发自检用）。

    python -u tests/screenshot_themes.py

走 windows 平台插件（offscreen 下中文字形是方块）；用临时配置与假输出，
不连真机、不写用户配置。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
ROOT = Path(__file__).resolve().parents[1]
os.environ["MYSHELL_HOME"] = str(Path(tempfile.mkdtemp(prefix="myshell_theme_shot_")))
sys.path.insert(0, str(ROOT))

from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell import theme  # noqa: E402
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.sponsor import SponsorDialog  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

SessionPage.connect_server = lambda self: None      # 截图里不发起连接

LISTING = """drwxr-xr-x 2 root root      4096 11月  6  2016 mysql-data
-rwxr-xr-x 1 root root       801 10月  2  2020 yum
-rw-r--r-- 1 root root 100045611 2月 17 17:57 mysql-8.0.36-linux-glibc2.12-x86_64.tar.xz
lrwxrwxrwx 1 root root         7 6月   7  2022 zsocoln -> seelin
-rw-r--r-- 1 root root      4096 4月 17 17:41 a.txt
-rw-r--r-- 1 root root      9680 6月  5  2022 zgrep
总用量 603592
"""

SPONSOR_TEXT = "赞助页"


def pump(app: QApplication, seconds: float = 0.4) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def main() -> int:
    app = QApplication([])
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setStyleSheet(theme.QSS)
    store = ConfigStore()
    page = SessionPage({"id": "s1", "name": "演示机", "host": "10.0.50.31", "port": 22,
                        "username": "root", "password": "x", "remember": False}, store)
    page.append_cmd("ls -l /xxdata")
    page.append_output(LISTING)
    page._chat_line("user", "看看 /xxdata 下有哪些大文件")
    page._chat_line("assistant", "最大的一个是 MySQL 安装包，约 95 MB。")
    page.append_cmd("df -h")
    page.append_output("Filesystem      Size  Used Avail Use% Mounted on\n/dev/sda1        99G   42G   52G  45% /\n")
    page.resize(1180, 760)
    page.show()

    out_dir = ROOT / "docs"
    out_dir.mkdir(exist_ok=True)
    ok = True
    for name in theme.THEME_ORDER:
        theme.apply_theme(app, name)
        pump(app, 0.35)
        path = out_dir / f"screenshot-theme-{name}.png"
        ok = page.grab().save(str(path)) and ok
        print("saved", path, flush=True)

    theme.apply_theme(app, "dark")
    sponsor = SponsorDialog(None)
    sponsor.resize(760, 620)
    sponsor.show()
    pump(app, 0.35)
    shot = out_dir / "screenshot-sponsor.png"
    ok = sponsor.grab().save(str(shot)) and ok
    print("saved", shot, flush=True)

    sys.stdout.flush()
    os._exit(0 if ok else 1)


if __name__ == "__main__":
    sys.exit(main())
