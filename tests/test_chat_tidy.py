"""回归测试：聊天区收尾不重复、目标目录提示不瞎猜、完成态按钮不再显示红色。

运行：python tests/test_chat_tidy.py
"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# 配置必须隔离，绝不能碰用户的真实 servers.json
os.environ["MYSHELL_HOME"] = tempfile.mkdtemp(prefix="myshell_tidy_")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.ai_engine import AgentBridge, AgentWorker, extract_target_dir  # noqa: E402
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


# ---------------------------------------------------------------- 1. 目标目录
print("[1] 目标目录识别：认不出就认不出，不许拿 /data 冒充")
check("纯查询目标不返回猜测目录", extract_target_dir("目前在哪个目录") == "",
      repr(extract_target_dir("目前在哪个目录")))
check("「安装到 xxdata」识别为 /xxdata", extract_target_dir("安装mysql到xxdata") == "/xxdata",
      repr(extract_target_dir("安装mysql到xxdata")))
check("目标里带绝对路径可识别", extract_target_dir("看看 /var/log 下最大的 5 个文件") == "/var/log",
      repr(extract_target_dir("看看 /var/log 下最大的 5 个文件")))
check("中文里夹的目录名可识别", extract_target_dir("把数据放到 mydata") == "/mydata",
      repr(extract_target_dir("把数据放到 mydata")))
check("软件名不当成目录", extract_target_dir("帮我装个 nginx") == "",
      repr(extract_target_dir("帮我装个 nginx")))

# ---------------------------------------------------------------- 2. 代理提示
class StubClient:
    def __init__(self, plans):
        self.plans = list(plans)

    def chat(self, messages, temperature=0.2, max_tokens=1024):
        return self.plans.pop(0) if self.plans else '{"commands":[],"done":true,"reply":"结束"}'


class StubSession:
    cwd = "/xxdata"
    host = "10.0.0.1"
    username = "root"
    env_info = "Linux 3.10\nnode1\nroot"

    def run(self, cmd, timeout=60, on_chunk=None):
        if on_chunk:
            on_chunk("/xxdata\n")
        return 0, "/xxdata", "/xxdata"


def run_agent(goal):
    plans = [
        '{"commands":["pwd"],"done":false,"reply":"先确认当前目录"}',
        '{"commands":[],"done":true,"reply":"当前所在目录是 /xxdata。"}',
    ]
    bridge = AgentBridge()
    msgs, finished = [], []
    bridge.message.connect(lambda r, t: msgs.append((r, t)), Qt.DirectConnection)
    bridge.finished.connect(lambda s: finished.append(s), Qt.DirectConnection)
    AgentWorker(StubSession(), StubClient(plans), goal, bridge, max_rounds=4).run()
    return msgs, finished


print("\n[2] 代理不再输出无根据的目录提示")
msgs, _ = run_agent("目前在哪个目录")
infos = [t for r, t in msgs if r == "info"]
check("纯查询目标不出现任何目录提示",
      not any("目标目录" in t for t in infos), infos)

msgs2, _ = run_agent("安装mysql到xxdata")
infos2 = [t for r, t in msgs2 if r == "info"]
check("目标里真的有目录时才提示", any("/xxdata" in t and "目标目录" in t for t in infos2), infos2)

# ---------------------------------------------------------------- 3. 聊天去重
app = QApplication([])
app.setStyleSheet(QSS)
store = ConfigStore()
store.update_ai(base_url="http://10.0.50.130:8130/v1", api_key="k", model="qwen3.8-27b")


class Page(SessionPage):
    def connect_server(self):
        self.session = StubSession()
        self.connected = True
        self._update_prompt()


page = Page({"id": "t", "name": "t", "host": "10.0.0.1", "port": 22, "username": "root"}, store, None)
page.nl_input.setText("目前在哪个目录")

print("\n[3] 收尾不重复打印结论")
page._chat_line("user", "目前在哪个目录")
page._on_agent_message("assistant", "当前所在目录是 /xxdata。")
page._on_agent_finished("当前所在目录是 /xxdata。")
text = page.chat.toPlainText()
check("同一句结论只出现一次", text.count("当前所在目录是 /xxdata。") == 1, text.count("当前所在目录是 /xxdata。"))

page._on_agent_message("assistant", "已经看过了。")
page._on_agent_finished("结论不同，应照常显示。")
check("结论不同仍会显示", "结论不同，应照常显示。" in page.chat.toPlainText())

before = page.chat.toPlainText()
page._on_agent_finished("")
check("空结论不产生空行", page.chat.toPlainText() == before)

# ---------------------------------------------------------------- 4. 完成态样式
print("\n[4] 完成态按钮用绿色收尾，不沿用停止的红色")
page._set_agent_controls("idle")
check("初始不挂红色", not page.btn_stop.property("danger") and not page.btn_stop.property("done"))
page._set_agent_controls("running")
check("运行中是红色「停止」",
      page.btn_stop.property("danger") is True and page.btn_stop.property("done") is False,
      (page.btn_stop.property("danger"), page.btn_stop.property("done")))
page._stop_requested = False
page._on_agent_finished("已达成")
check("完成后转绿色且不再危险",
      page.btn_stop.text() == "完成"
      and page.btn_stop.property("done") is True
      and page.btn_stop.property("danger") is False,
      (page.btn_stop.text(), page.btn_stop.property("done"), page.btn_stop.property("danger")))
check("状态灯不再重复按钮的「完成」", page.ai_state.text() == "" and not page.ai_state.isVisible(),
      repr(page.ai_state.text()))

page._set_agent_controls("running")
page._stop_requested = True
page._on_agent_finished("用户中止")
check("手动停止既不是绿色也不是红色",
      page.btn_stop.text() == "已停止"
      and not page.btn_stop.property("done")
      and not page.btn_stop.property("danger"))
check("停止后状态灯不重复「已停止」", page.ai_state.text() == "" and not page.ai_state.isVisible(),
      repr(page.ai_state.text()))

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS}")
    sys.stdout.flush()
    os._exit(1)
print("ALL PASS")
sys.stdout.flush()
os._exit(0)
