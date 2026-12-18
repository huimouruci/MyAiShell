"""批量执行：命令行「执行」右侧的按钮，默认发给所有已打开会话，可按分组收窄。

覆盖：
1. 按钮位置在「执行」右侧，带下拉菜单；
2. 默认识别所有已连接的会话（未连接的不算）；
3. 同组目标只包含同分组、已连接的会话；
4. 命令真的发到每一台（各自回显 + 各自执行）；
5. 空命令只提示，不发请求；
6. Windows（无 SSH）会话不参与批量。

运行：.venv\\Scripts\\python.exe -u tests\\test_batch_exec.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_batch_"))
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


class Page(ui.SessionPage):
    executed: list

    def connect_server(self):
        pass

    def _log(self, *_a, **_k):
        pass

    def _exec(self, cmd, ai_context: bool = False, force: bool = False):
        self.executed.append(cmd)


def make(store, sid: str, host: str, group: str, connected: bool = True,
         kind: str = "linux") -> Page:
    page = Page({"id": sid, "name": sid, "system": "linux", "group": group,
                 "host": host, "port": 22, "username": "root",
                 "password": "x", "remember": False, "note": ""}, store, None)
    page.connected = connected
    page.kind = kind
    page.executed = []
    page._log = lambda *_a, **_k: None
    page._exec = lambda cmd, ai_context=False, force=False: page.executed.append(cmd)
    return page


def main() -> int:
    app = QApplication(sys.argv)  # noqa: F841
    store = ConfigStore(HOME / "servers.json")

    p1 = make(store, "web-01", "10.0.0.1", "生产")
    p2 = make(store, "web-02", "10.0.0.2", "生产")
    p3 = make(store, "db-01", "10.0.0.3", "测试")
    p4 = make(store, "off-01", "10.0.0.4", "生产", connected=False)
    p5 = make(store, "win-01", "10.0.0.5", "生产", kind="windows")
    pages = [p1, p2, p3, p4, p5]
    for page in pages:
        page.batch_source = lambda all_pages=pages: all_pages

    print("[1] 按钮在「执行」右侧且可下拉")
    check("按钮文案是「批量执行」", p1.btn_batch.text() == "批量执行", p1.btn_batch.text())
    check("带下拉菜单", p1.btn_batch.menu() is not None)
    check("弹模式是「主按钮 + 箭头」", p1.btn_batch.popupMode() == ui.QToolButton.MenuButtonPopup)

    print("[1b] 「停止」挪到「收起输出 / AI 全屏」左侧")
    row = p1._ai_top_row
    idx_stop = row.indexOf(p1.btn_stop)
    idx_collapse = row.indexOf(p1.btn_ai_collapse)
    idx_focus = row.indexOf(p1.btn_ai_focus)
    check("停止键在收起输出左边", 0 <= idx_stop < idx_collapse, str((idx_stop, idx_collapse)))
    check("停止键在 AI 全屏左边", idx_stop < idx_focus, str((idx_stop, idx_focus)))
    check("输入行里不再有停止键", p1.nl_input.parent() is not None
          and p1.btn_stop.parent() is p1.btn_send.parent())
    crow = p1._cmd_row
    check("批量执行在「执行」右侧",
          crow.indexOf(p1.btn_batch) == crow.indexOf(p1.btn_run) + 1,
          str((crow.indexOf(p1.btn_run), crow.indexOf(p1.btn_batch))))

    print("[2] 默认目标是所有已连接的会话")
    targets = p1._batch_pages()
    names = [p.server["id"] for p in targets]
    check("未连接的排除", "off-01" not in names, str(names))
    check("Windows 会话排除", "win-01" not in names, str(names))
    check("三台 Linux 在线会话都在", set(names) == {"web-01", "web-02", "db-01"}, str(names))

    print("[3] 下拉里按「全部 / 同组」列出数量")
    p1._fill_batch_menu()
    items = [a.text() for a in p1.btn_batch.menu().actions() if a.text()]
    check("有「所有已打开的会话（3 台）」",
          any("所有已打开的会话" in t and "3" in t for t in items), str(items))
    check("有「同组「生产」（2 台）」",
          any("同组「生产」" in t and "2" in t for t in items), str(items))

    print("[4] 命令发到每一台")
    p1.cmd_input.setText("uptime")
    sent = p1.run_batch(p1._batch_pages())
    check("返回发出台数 3", sent == 3, str(sent))
    check("每台都执行了一次", all(p.executed == ["uptime"] for p in (p1, p2, p3)),
          str([p.executed for p in (p1, p2, p3)]))
    check("输入框已清空", p1.cmd_input.text() == "")
    check("未连接的那台没收到", p4.executed == [], str(p4.executed))

    print("[5] 只发同组")
    for page in (p1, p2, p3):
        page.executed.clear()
    p1.cmd_input.setText("df -h")
    same = [p for p in p1._batch_pages()
            if (p.server.get("group") or "默认") == "生产"]
    sent = p1.run_batch(same)
    check("同组发出 2 台", sent == 2, str(sent))
    check("同组两台执行", p1.executed == ["df -h"] and p2.executed == ["df -h"],
          str((p1.executed, p2.executed)))
    check("异组那台没执行", p3.executed == [], str(p3.executed))

    print("[6] 空命令只提示")
    msgs: list[str] = []
    p1.message.connect(msgs.append)
    p1.cmd_input.clear()
    sent = p1.run_batch(p1._batch_pages())
    check("返回 0 台", sent == 0, str(sent))
    check("给出提示", any("批量执行" in m for m in msgs), str(msgs))

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：" + "、".join(FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
