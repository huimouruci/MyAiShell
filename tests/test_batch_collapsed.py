"""批量执行：目标页若处于「收起输出」状态，结果也必须可见（不能只显示命令）。

覆盖真实 _exec 路径（不走 mock），用假会话在后台线程把输出吐回来。
运行：.venv\\Scripts\\python.exe -u tests\\test_batch_collapsed.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_bcol_"))
os.environ["MYSHELL_HOME"] = str(HOME)
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication

from myaishell import ui_session as ui
from myaishell.config_store import ConfigStore

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


class FakeSession:
    def __init__(self, host):
        self.host = host
        self.username = "root"
        self.busy = False
        self.cwd = "/root"

    def run(self, cmd, timeout=60.0, on_chunk=None, recover=True, idle_timeout=None):
        self.busy = True
        out = f"OUT-{self.host}\n"
        if on_chunk:
            on_chunk(out)
        self.busy = False
        return (0, out, self.cwd)

    def close(self):
        pass


def make(store, sid, host):
    page = ui.SessionPage({"id": sid, "name": sid, "system": "linux", "group": "默认",
                           "host": host, "port": 22, "username": "root",
                           "password": "x", "remember": False, "note": ""}, store, None)
    page.connected = True
    page.kind = "linux"
    page.session = FakeSession(host)
    page._log = lambda *_a, **_k: None
    return page


def main() -> int:
    app = QApplication(sys.argv)
    store = ConfigStore(HOME / "servers.json")
    p1 = make(store, "s1", "10.0.0.1")
    p2 = make(store, "s2", "10.0.0.2")
    p2._term_log.set_collapsed(True)          # 第二台先收起输出
    pages = [p1, p2]
    for p in pages:
        p.batch_source = lambda all_pages=pages: all_pages

    p1.cmd_input.setText("echo hi")
    sent = p1.run_batch(p1._batch_pages())
    check("发出 2 台", sent == 2, str(sent))

    # 等后台线程把 chunk_out 信号派发到主线程
    deadline = time.time() + 5
    while time.time() < deadline:
        app.processEvents()
        time.sleep(0.02)

    print("[目标页（原收起态）结果是否可见]")
    widget_text = p2.out.toPlainText()        # 控件当前显示的文档（收起时只显示 brief）
    check("目标页被批量自动展开", p2._term_log.collapsed is False, str(p2._term_log.collapsed))
    check("目标页按钮文案回到「收起输出」",
          p2.btn_term_collapse.text() == "收起输出", p2.btn_term_collapse.text())
    check("目标页控件可见文本含命令", "$ echo hi" in widget_text, repr(widget_text[-80:]))
    check("目标页控件可见文本含结果", "OUT-10.0.0.2" in widget_text, repr(widget_text[-80:]))

    print("[第一台（未收起）结果也可见]")
    check("第一台控件含结果", "OUT-10.0.0.1" in p1.out.toPlainText())

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：" + "、".join(FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
