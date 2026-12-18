"""新建连接可以留空用户名/密码：首次登录弹框输入，连上后记住。

覆盖：
1. 用户名留空 → 连接时弹「输入用户名」，填完写进页面记录；
2. 密码留空 → 继续弹「输入密码」，填完用它建连；
3. 连上后用户名与密码都写回配置（下次双击不用再输）；
4. 弹框点取消 → 状态「已取消」，不发连接请求；
5. 连接成功后聊天区不再打印「[判定] 按服务器类型直接连接…」这类内部过程。

运行：.venv\\Scripts\\python.exe -u tests\\test_login_optional.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_login_"))
os.environ["MYSHELL_HOME"] = str(HOME)
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication          # noqa: E402

from myaishell import ui_session as ui              # noqa: E402
from myaishell.config_store import ConfigStore      # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


class _Signal:
    def connect(self, *_a, **_k) -> None:
        pass


class _FakeTask:
    def __init__(self, *_a, **_k):
        self.done = _Signal()
        self.failed = _Signal()

    def start(self) -> None:
        pass


class StubSession:
    """够 _on_connected 用就行。"""

    host = "10.0.0.9"
    user = "deploy"
    system = "linux"
    cwd = "/home/deploy"
    password = "secret-pwd"
    host_note = "按服务器类型直接连接（Linux · 端口 22）"
    connect_seconds = 1.6

    def run(self, cmd, timeout=60, on_chunk=None):
        return 0, ""


class Page(ui.SessionPage):
    def connect_server(self):        # 构造时别真去连（定时器调的是这个方法）
        pass

    def real_connect(self):          # 测试里显式走真正的连接流程
        ui.SessionPage.connect_server(self)

    def _sync_files_to_cwd(self):
        pass


def main() -> int:
    app = QApplication(sys.argv)  # noqa: F841
    ui.BackgroundTask = _FakeTask

    cfg = HOME / "servers.json"
    store = ConfigStore(cfg)
    rec = store.upsert({
        "id": "n1", "name": "新机器", "system": "linux", "group": "默认",
        "host": "10.0.0.9", "port": 22, "username": "", "password": "",
        "remember": True, "note": "",
    })

    page = Page(rec, store, None)

    print("[1] 用户名/密码留空时弹框补齐")
    asked: list[str] = []

    def fake_get(_parent, title, _label, *args, **kwargs):
        asked.append(title)
        if title == "输入用户名":
            return "deploy", True
        if title == "输入密码":
            return "secret-pwd", True
        return "", False

    ui.QInputDialog.getText = staticmethod(fake_get)
    page.real_connect()
    check("先问用户名，再问密码", asked == ["输入用户名", "输入密码"], str(asked))
    check("用户名写进页面记录", page.server.get("username") == "deploy", page.server.get("username"))
    check("密码写进页面记录", page.server.get("password") == "secret-pwd")
    check("本次连接确实用这个密码", page._used_pwd == "secret-pwd", page._used_pwd)

    print("[2] 连上后把账号写回配置")
    page._on_connected((StubSession(), "Linux 3.10.0", None))
    saved = store.get("n1") or {}
    check("配置里记住了用户名", saved.get("username") == "deploy", str(saved.get("username")))
    check("配置里记住了密码", saved.get("password") == "secret-pwd")

    print("[3] 不再打印内部判定过程")
    out = page.out.toPlainText()
    check("命令行没有「[判定]」", "[判定]" not in out, out[-160:])
    check("也不出现判定原话", "按服务器类型直接连接" not in out, out[-160:])
    check("连接成功提示还在", "连接成功" in out, out[-160:])

    print("[4] 弹框取消则不连接")
    # 用一条配置里还不存在的记录：凭据仍是空的，才会走到弹框
    page2 = Page({"id": "n2", "name": "另一台", "system": "linux", "group": "默认",
                  "host": "10.0.0.10", "port": 22, "username": "", "password": "",
                  "remember": True, "note": ""}, store, None)

    def cancel_get(*_a, **_k):
        return "", False

    ui.QInputDialog.getText = staticmethod(cancel_get)
    page2.real_connect()
    check("状态变「已取消」", "已取消" in page2.state_label.text(), page2.state_label.text())
    check("没有进入连接中", page2.connecting is False)

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：" + "、".join(FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
