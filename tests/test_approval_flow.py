"""集成自检：AI 命令回显到命令行 + 确认后真正执行。

用离屏窗口跑完整的 SessionPage -> AgentWorker -> 确认框 流程，
确认框由定时器自动点「允许执行」。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QPushButton

import myaishell.ui_session as us
from myaishell.config_store import ConfigStore
from myaishell.theme import QSS

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f"  {extra}"))
    if not cond:
        FAILS.append(name)


class StubSession:
    def __init__(self):
        self.cwd = "/root"
        self.host = "10.0.50.129"
        self.username = "xuexinkeji"
        self.password = "x"
        self.env_info = "Linux 5.10\nnode129\nxuexinkeji"
        self.executed: list[str] = []

    def run(self, cmd, timeout=60, on_chunk=None):
        self.executed.append(cmd)
        out = f"removed {cmd}"
        if on_chunk:
            on_chunk(out + "\n")
        return 0, out, self.cwd


class StubClient:
    plans = [
        json.dumps({"thought": "先看磁盘", "commands": ["df -h"], "risk": "read",
                    "done": False, "reply": "先查磁盘使用率"}),
        json.dumps({"thought": "删除临时文件", "commands": ["rm -f /tmp/x.log"], "risk": "write",
                    "done": False, "reply": "需要删除 /tmp/x.log"}),
        json.dumps({"thought": "完成", "commands": [], "risk": "read", "done": True, "reply": "已删除完毕"}),
    ]

    def __init__(self, *a, **kw):
        self.i = 0

    def chat(self, messages, temperature=0.2, max_tokens=1024):
        plan = self.plans[min(self.i, len(self.plans) - 1)]
        self.i += 1
        return plan


class DemoPage(us.SessionPage):
    def connect_server(self):
        pass


def main() -> int:
    app = QApplication([])
    app.setStyleSheet(QSS)
    us.QwenClient = StubClient  # 拦截模型调用

    store = ConfigStore(Path(os.environ["TEMP"]) / "myshell_test_cfg.json")
    page = DemoPage({"id": "t1", "name": "测试机", "host": "10.0.50.129", "port": 22,
                     "username": "xuexinkeji", "remember": True}, store)
    page.session = StubSession()
    page.connected = True
    page.state_label.setText("● 已连接")

    state = {"clicked": 0, "checked": False}

    def auto_click():
        # 高危命令走红色模态弹窗；普通修改类走非模态命令预览卡片
        w = QApplication.activeModalWidget()
        if isinstance(w, QDialog):
            state["clicked"] += 1
            w.accept()
        card = getattr(page, "preview_card", None)
        if card is not None:
            state["clicked"] += 1
            btn = card.findChild(QPushButton, "cardExecute")
            if btn is not None:
                btn.click()

    def watchdog():
        if state["checked"]:
            return
        if page.btn_send.isEnabled() and page.btn_stop.text() in ("未启动", "完成", "已停止", "失败"):
            state["checked"] = True
            text = page.out.toPlainText()
            check("查询命令也回显到命令行", "$ df -h" in text, repr(text[-300:]))
            check("命令回显到命令行窗口", "rm -f /tmp/x.log" in text)
            check("命令带 $ 提示符回显", "$ rm -f /tmp/x.log" in text)
            check("命令输出已显示", "removed rm -f /tmp/x.log" in text)
            check("只读命令自动执行 + 写命令确认后执行",
                  page.session.executed == ["df -h", "rm -f /tmp/x.log"], str(page.session.executed))
            check("仅写操作弹确认框一次", state["clicked"] == 1, str(state["clicked"]))
            app.quit()

    tick = QTimer()
    tick.timeout.connect(auto_click)
    tick.start(150)
    guard = QTimer()
    guard.timeout.connect(watchdog)
    guard.start(150)
    QTimer.singleShot(20000, app.quit)

    page.nl_input.setText("把 /tmp/x.log 删了")
    page._send_natural()
    app.exec()

    if not state["checked"]:
        print("  FAIL 流程未在超时前跑完")
        FAILS.append("流程超时")
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
