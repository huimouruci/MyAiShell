"""自然语言输入行「命令直通」回归测试。

用户在自然语言行里输入一条可直接执行的命令时，应原样执行、不交给大模型改写；
自然语言描述仍走 AI 代理。

运行：.venv\\Scripts\\python.exe -u tests\\test_nl_direct_command.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_nlcmd_"))
os.environ["MYSHELL_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication  # noqa: E402

import myaishell.ui_session as us  # noqa: E402
from myaishell.ai_engine import looks_like_command  # noqa: E402
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.theme import QSS  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("PASS " if cond else "FAIL ") + name + (f"  {extra}" if extra and not cond else ""))
    if not cond:
        FAILS.append(name)


class StubSession:
    def __init__(self):
        self.cwd = "/root"
        self.host = "1.2.3.4"
        self.username = "root"
        self.password = "x"
        self.env_info = "Linux\nhost\nroot"
        self.executed: list[str] = []
        self.busy = False

    def run(self, cmd, timeout=60, on_chunk=None):
        self.executed.append(cmd)
        out = f"ok: {cmd}"
        if on_chunk:
            on_chunk(out + "\n")
        return 0, out, self.cwd


class FakeClient:
    """记录是否被调用（命令直通绝不能调用大模型）。"""
    def __init__(self, *a, **kw):
        self.calls = 0

    def chat(self, messages, temperature=0.2, max_tokens=1024):
        self.calls += 1
        return '{"commands": [], "done": true, "reply": "done"}'


class DemoPage(us.SessionPage):
    def connect_server(self):
        pass


app = QApplication.instance() or QApplication([])
app.setStyleSheet(QSS)
holder = {"client": FakeClient()}


def factory(*a, **kw):
    holder["client"] = FakeClient()
    return holder["client"]


# 记录 _send_natural 创建了多少次 client（命令直通应为 0）
created = {"n": 0}


def counting_factory(*a, **kw):
    created["n"] += 1
    return factory(*a, **kw)


us.QwenClient = counting_factory
store = ConfigStore(HOME / "cfg.json")
# 填一份可用的 AI 配置，让自然语言区处于 ready 状态
store.data["ai"] = {"base_url": "http://x", "api_key": "k", "model": "m", "timeout": 5}
page = DemoPage({"id": "t", "name": "测试", "host": "1.2.3.4", "port": 22,
                 "username": "root", "password": "x", "remember": True}, store)
page.session = StubSession()
page.connected = True
page.apply_ai_state()
app.processEvents()

# ---------- 1) looks_like_command 判定 ----------
for cmd in ("df -h", "ls -l /tmp", "ps -ef | grep python", "sudo systemctl status nginx",
            "docker ps", "vim runs.sh", "./deploy.sh", "uv pip install vllm",
            'grep "为什么" /var/log/a.log'):
    check(f"识别为命令: {cmd}", looks_like_command(cmd))
for nl in ("帮我看看磁盘", "查看 /var/log 下最大的文件", "安装mysql", "how to check disk",
           "/home/xuexinkeji/gpu_info.sh为什么没有显示8130端口的进程",
           "/home/xuexinkeji/gpu_info.sh 为什么没有显示8130端口的进程",
           "df -h为什么磁盘满了", "ps -ef | grep 8130为什么没有进程"):
    check(f"识别为自然语言: {nl}", not looks_like_command(nl))

# ---------- 2) 命令直通：原样执行、不调用大模型 ----------
cmd = "df -h"
page.nl_input.setText(cmd)
page._send_natural()
app.processEvents()
check("命令原样执行（一字不改）", cmd in page.session.executed, str(page.session.executed))
check("命令直通未创建大模型客户端", created["n"] == 0, str(created["n"]))
check("命令直通未调用大模型", holder["client"].calls == 0, str(holder["client"].calls))
check("命令直通不进入 AI 运行状态", page.btn_stop.text() in ("未启动", "完成", "已停止"),
      page.btn_stop.text())
chat = page.chat.toPlainText()
check("对话区标注命令直通", "识别为可直接执行的命令" in chat, chat[-200:])

# ---------- 3) 自然语言仍走 AI ----------
page2 = DemoPage({"id": "t2", "name": "测试2", "host": "1.2.3.4", "port": 22,
                  "username": "root", "password": "x", "remember": True}, store)
page2.session = StubSession()
page2.connected = True
page2.apply_ai_state()
app.processEvents()
created["n"] = 0
page2.nl_input.setText("帮我看看磁盘空间")
page2._send_natural()
app.processEvents()
check("自然语言创建大模型客户端", created["n"] == 1, str(created["n"]))
check("自然语言触发大模型", holder["client"].calls >= 1, str(holder["client"].calls))
check("自然语言未直接把整句当命令执行",
      "帮我看看磁盘空间" not in page2.session.executed, str(page2.session.executed))

# ---------- 4) 路径 + 中文说明句不得走命令直通 ----------
page3 = DemoPage({"id": "t3", "name": "测试3", "host": "1.2.3.4", "port": 22,
                  "username": "root", "password": "x", "remember": True}, store)
page3.session = StubSession()
page3.connected = True
page3.apply_ai_state()
app.processEvents()
created["n"] = 0
sentence = "/home/xuexinkeji/gpu_info.sh为什么没有显示8130端口的进程"
page3.nl_input.setText(sentence)
page3._send_natural()
app.processEvents()
check("路径+中文说明句交给 AI", created["n"] == 1 and holder["client"].calls >= 1,
      f"created={created['n']} calls={holder['client'].calls}")
check("路径+中文说明句未原样执行", sentence not in page3.session.executed,
      str(page3.session.executed))

print()
if FAILS:
    print(f"失败 {len(FAILS)} 项")
    sys.exit(1)
print("ALL PASS")
