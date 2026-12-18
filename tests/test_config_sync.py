"""「测试连接成功、双击登录失败」的回归测试。

根因是两处快照不一致：
  1. 页面构造时把服务器记录复制了一份，编辑里改了密码/端口后不同步，
     双击已打开的标签页只会拿旧密码重连；
  2. 配置加载时把 system（linux/windows）归一化丢了，重启后类型失效。

覆盖：
1. load() 保留 system 字段；
2. apply_server() 同步密码/端口/主机，空密码不覆盖手工输入的那份，
   取消「记住密码」时清空；
3. 连接前 _sync_server_from_store() 会读最新配置；
4. 认证失败时若配置里已有新密码，自动按新密码重试一次且只重试一次；
5. 非认证类失败（端口不通等）不触发密码重试。

运行：.venv\\Scripts\\python.exe -u tests\\test_config_sync.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_sync_"))
os.environ["MYSHELL_HOME"] = str(HOME)
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication          # noqa: E402

from myaishell import ui_session as ui              # noqa: E402
from myaishell.config_store import ConfigStore      # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))
    if not cond:
        FAILED.append(name)


class _Signal:
    def connect(self, *_a, **_k) -> None:
        pass


class _FakeTask:
    """不真的起线程：测试只关心参数与状态流转。"""

    def __init__(self, *_a, **_k):
        self.done = _Signal()
        self.failed = _Signal()

    def start(self) -> None:
        pass


def main() -> int:
    app = QApplication(sys.argv)  # noqa: F841
    ui.BackgroundTask = _FakeTask

    cfg = HOME / "servers.json"
    cfg.write_text(json.dumps({
        "version": 3,
        "servers": [{
            "id": "s1", "name": "国际招生1", "system": "linux",
            "group": "阿里云", "host": "120.27.246.158", "port": 11122,
            "username": "root", "password": "old-pwd-12345678",
            "remember": True, "note": "",
        }],
        "groups": ["阿里云"],
    }, ensure_ascii=False), encoding="utf-8")

    store = ConfigStore(cfg)

    print("[1] load 保留 system")
    rec = store.get("s1")
    check("system=linux 未被丢弃", (rec or {}).get("system") == "linux", repr((rec or {}).get("system")))

    print("[2] apply_server 同步快照")
    page = ui.SessionPage(rec, store)
    check("初始密码来自配置", page.server.get("password") == "old-pwd-12345678")

    check("改密码能同步", page.apply_server({**rec, "password": "new-pwd-87654321"}) is True)
    check("页面已用新密码", page.server.get("password") == "new-pwd-87654321")

    check("无变化时返回 False", page.apply_server({**rec, "password": "new-pwd-87654321"}) is False)

    before = page.server.get("password")
    page.apply_server({**rec, "password": "", "remember": True})
    check("空密码且仍记住 → 不覆盖页面里手工输入的那份",
          page.server.get("password") == before, repr(page.server.get("password")))

    page.apply_server({**rec, "password": "", "remember": False})
    check("取消记住密码 → 清空", page.server.get("password") == "")

    page.apply_server({**rec, "port": 2222, "host": "10.0.0.9", "password": "x1"})
    check("端口/主机跟着变", (page.server.get("port"), page.server.get("host")) == (2222, "10.0.0.9"))

    print("[3] 连接前从配置重读")
    store.save_password("s1", "after-edit-pwd", True)
    page.server["password"] = "stale-pwd"
    page._sync_server_from_store()
    check("_sync_server_from_store 取到最新密码", page.server.get("password") == "after-edit-pwd")

    print("[4] 认证失败按新密码自动重试一次")
    page.server["password"] = "stale-pwd"
    page._used_pwd = "stale-pwd"
    page._auth_retried = False
    store.save_password("s1", "after-edit-pwd", True)
    calls: list[int] = []
    page.connect_server = lambda: calls.append(1)   # noqa: E731
    page._on_connect_failed("认证失败：用户名或密码错误（Authentication failed.）")
    check("触发了一次补连", calls == [1], str(calls))

    calls.clear()
    page._on_connect_failed("认证失败：用户名或密码错误（Authentication failed.）")
    check("不无限重试", calls == [], str(calls))

    print("[5] 非认证失败不重试")
    page2 = ui.SessionPage(store.get("s1"), store)
    page2._auth_retried = False
    page2._used_pwd = "whatever"
    calls2: list[int] = []
    page2.connect_server = lambda: calls2.append(1)   # noqa: E731
    page2._on_connect_failed("连不上 120.27.246.158（端口 11122 未开放）")
    check("端口类错误不补连", calls2 == [], str(calls2))

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项：" + "、".join(FAILED))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
