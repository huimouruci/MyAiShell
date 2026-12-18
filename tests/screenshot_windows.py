"""Windows 主机模式的界面截图（离屏渲染，开发自检用）。

    python -u tests/screenshot_windows.py     :: → docs/screenshot-windows.png / screenshot-windows-files.png

用假会话（本地临时目录冒充 C$ 共享）渲染，不需要真实 Windows 机器。
注意这里走的是真实 windows 平台而不是 offscreen：offscreen 插件在本机取不到中文字形，
渲染出来全是方块。
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
HOME = Path(tempfile.mkdtemp(prefix="myshell_shot_"))
os.environ["MYSHELL_HOME"] = str(HOME)          # 不碰用户真实配置
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402
from myaishell.windows_session import WindowsSession  # noqa: E402


class FakeShare:
    """把 UNC 路径映射到本地临时目录，让真实的 listdir 跑起来。"""

    def __init__(self, base: str):
        self.base = base

    def to_unc(self, path: str) -> str:
        text = str(path or "")
        marker = "\\C$"
        if marker in text:
            tail = text.split(marker, 1)[1].lstrip("\\")
            return os.path.join(self.base, *[p for p in tail.split("\\") if p])
        return self.base


class FakeWinSession(WindowsSession):
    def __init__(self, server: dict, base: str):
        super().__init__(server["host"], server["username"], "x", rdp_port=3389)
        self.share = FakeShare(base)
        self.root = "\\\\10.0.50.31\\C$"
        self.cwd = self.root + "\\Users\\administrator"
        self.computer = "BK001"
        self.os_name = "Windows 8.1 / Server 2012 R2"
        self.os_build = (6, 3, 9600, 0)
        self.opened = False

    def _need_root(self):
        pass

    def connect(self):
        return "Windows 8.1 / Server 2012 R2 · BK001 · \\\\10.0.50.31\\C$"

    def rdp_running(self):
        return self.opened

    def open_rdp(self, **kw):
        self.opened = True
        return "已打开 10.0.50.31:3389 的远程桌面"

    def close_rdp(self):
        self.opened = False
        return "已关闭远程桌面"


def seed(base: Path) -> None:
    user = base / "Users" / "administrator"
    for name in ("Desktop", "Documents", "Downloads", "AppData"):
        (user / name).mkdir(parents=True, exist_ok=True)
    (user / "NTUSER.DAT").write_bytes(b"0" * 262144)
    (user / "报表-2026Q3.xlsx").write_bytes(b"0" * 51200)


def seed_local() -> Path:
    """本地栏也换成临时目录，避免把本机家目录里的东西拍进文档配图。"""
    local = Path(tempfile.gettempdir()) / "myshell_demo" / "下载"
    if local.exists():
        shutil.rmtree(local, ignore_errors=True)
    local.mkdir(parents=True, exist_ok=True)
    for name in ("财务报表", "日志备份", "安装包"):
        (local / name).mkdir(parents=True, exist_ok=True)
    (local / "上线清单.txt").write_bytes(b"0" * 2048)
    (local / "巡检记录.xlsx").write_bytes(b"0" * 40960)
    return local


def main() -> int:
    base = Path(tempfile.mkdtemp(prefix="myshell_share_"))
    seed(base)

    app = QApplication(sys.argv)
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setStyleSheet(QSS)

    server = {"id": "w1", "name": "财务机-10.0.50.31", "host": "10.0.50.31", "port": 22,
              "username": "administrator", "password": "x", "remember": False}
    page = SessionPage(server, ConfigStore())
    # 别真的去连那台演示机：禁掉自动连接，只摆出连接后的样子
    page.connect_server = lambda: None
    page.session = FakeWinSession(server, str(base))
    page.kind = "windows"
    page.connected = True
    # 真实流程里 _on_connected 会把状态灯改成「已连接」，截图也要一致，
    # 否则配图看起来像还在连
    page.state_label.setText("● 已连接")
    page.state_label.setStyleSheet("color:#4cc38a;")
    page.resize(1180, 720)
    page._setup_windows_ui(None, "Windows 8.1 / Server 2012 R2 · BK001")
    page.files._goto_local(str(seed_local()))
    page.show()

    for idx, name in ((0, "screenshot-windows.png"), (1, "screenshot-windows-files.png")):
        page.tabs.setCurrentIndex(idx)
        for _ in range(4):
            app.processEvents()
        out = ROOT / "docs" / name
        page.grab().save(str(out))
        print("saved", out, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
