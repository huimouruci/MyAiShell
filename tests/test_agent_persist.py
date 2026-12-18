"""回归自检：模型连续空转（不给命令）时，代理必须继续推进而不是中止。

场景模拟用户反馈的「安装 mysql 到 xxdata 执行到一半就停」：
  第 1 轮 模型给了探查命令；
  第 2~5 轮 模型连续返回空 commands 且 done=false（就是原版直接中止的情形）；
  第 6 轮 模型在兜底命令的输出上恢复，给出安装命令；
  第 7 轮 声明完成并附带验证输出。
期望：空转期间不结束、自动加压重试、随后启用内置兜底方案执行命令，最终正常完成。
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
        self.username = "root"
        self.password = "x"
        self.env_info = "CentOS Linux 7\nnode129\nroot"
        self.executed: list[str] = []

    def run(self, cmd, timeout=60, on_chunk=None):
        self.executed.append(cmd)
        if "os-release" in cmd or "redhat-release" in cmd:
            out = "CentOS Linux release 7.9.2009 (Core)\n/usr/bin/yum"
        elif "rpm -qa" in cmd:
            out = "mariadb-libs-5.5.68-1.el7.x86_64"
        elif "mysql" in cmd or "yum" in cmd:
            out = "Installed:\n  mysql-community-server.x86_64 8.0.36"
        else:
            out = f"ok: {cmd}"
        if on_chunk:
            on_chunk(out + "\n")
        return 0, out, self.cwd


class StubClient:
    # 2~5 轮全是空命令（原版在这里就中止了）
    plans = [
        json.dumps({"thought": "先探查系统", "commands": ["cat /etc/redhat-release; command -v yum"],
                    "risk": "read", "done": False, "reply": "先看系统版本和包管理器"}),
        json.dumps({"thought": "", "commands": [], "risk": "read", "done": False, "reply": ""}),
        json.dumps({"thought": "", "commands": [], "risk": "read", "done": False, "reply": ""}),
        json.dumps({"thought": "", "commands": [], "risk": "read", "done": False, "reply": ""}),
        json.dumps({"thought": "", "commands": [], "risk": "read", "done": False, "reply": ""}),
        json.dumps({"thought": "装 mysql", "commands": ["yum -y install mysql-community-server"],
                    "risk": "write", "done": False, "reply": "开始安装 mysql"}),
        json.dumps({"thought": "完成", "commands": [], "risk": "read", "done": True,
                    "reply": "mysql 已安装完成"}),
    ]

    def __init__(self, *a, **kw):
        self.i = 0
        self.calls = 0

    def chat(self, messages, temperature=0.2, max_tokens=1024):
        self.calls += 1
        plan = self.plans[min(self.i, len(self.plans) - 1)]
        self.i += 1
        return plan


class DemoPage(us.SessionPage):
    def connect_server(self):
        pass


def main() -> int:
    app = QApplication([])
    app.setStyleSheet(QSS)

    holder = {}

    def factory(*a, **kw):
        c = StubClient()
        holder["client"] = c
        return c

    us.QwenClient = factory

    store = ConfigStore(Path(os.environ["TEMP"]) / "myshell_test_persist.json")
    page = DemoPage({"id": "t2", "name": "测试机", "host": "10.0.50.129", "port": 22,
                     "username": "root", "remember": True}, store)
    page.session = StubSession()
    page.connected = True

    state = {"clicked": 0, "checked": False, "finished": ""}
    page._on_agent_finished_orig = page._on_agent_finished

    def spy_finished(text: str) -> None:
        state["finished"] = text
        page._on_agent_finished_orig(text)

    page._on_agent_finished = spy_finished

    def auto_click():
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
            chat = page.chat.toPlainText()
            executed = page.session.executed
            check("空转后没有中止，任务跑到自然结束",
                  "任务中止" not in chat, chat[-200:])
            check("出现「强制换思路」提示", "强制换思路" in chat, chat[-300:])
            check("模型空转 4 轮仍被要求继续", holder["client"].calls >= 6, str(holder["client"].calls))
            check("内置兜底方案被执行", any("rpm -qa" in c or "redhat-release" in c for c in executed[1:]),
                  str(executed))
            check("兜底命令回显到终端",
                  any("$ rpm -qa" in ln or "$ cat /etc/redhat-release" in ln
                      for ln in text.splitlines()), text[-400:])
            check("后续安装命令被执行", "yum -y install mysql-community-server" in executed, str(executed))
            check("写入类命令确认框弹出", state["clicked"] >= 1, str(state["clicked"]))
            check("最终以完成收尾", "完成" in state["finished"] or "已安装" in state["finished"],
                  repr(state["finished"]))
            app.quit()

    tick = QTimer()
    tick.timeout.connect(auto_click)
    tick.start(120)
    guard = QTimer()
    guard.timeout.connect(watchdog)
    guard.start(120)
    QTimer.singleShot(25000, app.quit)

    page.nl_input.setText("安装mysql到xxdata")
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
