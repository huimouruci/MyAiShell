"""回归：sudo -i <命令> 不再被误判为 shell 切换，密码命令期间界面不锁死。

场景：执行 `sudo -i /path/python qwen-asr-serve ...` 启动服务，服务报错退出后，
再输入快捷命令回车无反应、执行按钮点不了、Ctrl+C 也无反应，很久才提示
「当前仍是 xx 用户」。根因有两处：

1. shell_entry_user 只看 -i 就认定切换 shell，run_with_password 空等新 shell
   标记到超时；
2. _exec_with_password 没置位 _cmd_running，密码发出后又没恢复输入框/按钮。

运行：QT_QPA_PLATFORM=offscreen python tests/test_sudo_command_ui.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.cmd_guard import shell_entry_user  # noqa: E402
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


class StubSession:
    cwd = "/home/xuexinkeji"
    username = "xuexinkeji"
    busy = False

    def __init__(self):
        self._release = threading.Event()
        self.interrupted = False

    def finish(self):
        self._release.set()

    def interrupt_current(self):
        # 真实 SSHSession 会发 \x03 并置中断标志；测试只需记录被调用过。
        self.interrupted = True
        self._release.set()
        return True

    def home_dir(self):
        return "/home/xuexinkeji"

    def listdir(self, path):
        return []

    def alive(self):
        return True

    def run(self, *a, **k):
        return 0, "", self.cwd

    def run_with_password(self, cmd, ask_password, timeout=180.0, on_chunk=None):
        # 真实会话会在这里弹密码提示、跑长命令；测试里阻塞到显式放行，
        # 以免 BackgroundTask 立刻结束把 _cmd_running 收掉，测不到执行中状态。
        self._release.wait(5)
        return 1, "", self.cwd

    def close(self):
        pass


class Page(SessionPage):
    def connect_server(self):
        self.session = StubSession()
        self.connected = True
        self._update_prompt()


app = QApplication.instance() or QApplication([])
app.setStyleSheet(QSS)
store = ConfigStore(Path(tempfile.mkdtemp(prefix="t_sudo_")) / "servers.json")
srv = {"name": "t", "host": "h", "port": 22, "username": "xuexinkeji"}
page = Page(srv, store)
page.resize(1000, 600)
page.show()
page.connect_server()
app.processEvents()

print("[1] sudo -i 带命令不算 shell 切换")
START_CMD = ("/xdata/users/Lianghua/miniconda3/envs/qwen3-asr/bin/python3.12 "
             "/xdata/users/Lianghua/miniconda3/envs/qwen3-asr/bin/qwen-asr-serve "
             "--model /Qwen3-ASR-0.6B --gpu-memory-utilization 0.2 "
             "--host 0.0.0.0 --port 8100")
check("截图里的启动命令不是 shell 入口",
      shell_entry_user(f"sudo -i {START_CMD}") == "",
      shell_entry_user(f"sudo -i {START_CMD}"))
check("纯 sudo -i 仍是 shell 入口", shell_entry_user("sudo -i") == "root")

print("[2] 密码命令执行期间界面状态")
page._pwd_pending = True
page._exec_with_password(f"sudo -i {START_CMD}")
check("密码命令置位了 _cmd_running", page._cmd_running is True, page._cmd_running)
check("按钮已切到「停止」", page.btn_run.text() == "停止", page.btn_run.text())
check("等待密码时输入框禁用", not page.cmd_input.isEnabled())

# 模拟用户提交密码：界面应立即恢复输入能力，命令仍在跑可被中断
page._on_password_prompt("[sudo] xuexinkeji 的密码：")
check("密码条已弹出", page.pwd_bar.isVisible())
page._submit_password("pw")
app.processEvents()
check("密码发出后输入框恢复可用", page.cmd_input.isEnabled())
check("密码发出后按钮恢复可点", page.btn_run.isEnabled())
check("密码发出后按钮仍是「停止」", page.btn_run.text() == "停止", page.btn_run.text())
check("命令仍在跑（可中断）", page._cmd_running is True)

print("[3] 执行中 Ctrl+C / 停止按钮能真正中断")
page._interrupt_command()
check("Ctrl+C 调用了会话中断入口", page.session.interrupted is True)

print("[4] 命令结束后收尾复位")
page.session.finish()
page._task.wait(3000) if hasattr(page._task, "wait") else None
for _ in range(30):
    app.processEvents()
    if not page._cmd_running:
        break
    import time as _time
    _time.sleep(0.02)
check("结束后 _cmd_running 复位", page._cmd_running is False)
check("结束后按钮回到「执行」", page.btn_run.text() == "执行", page.btn_run.text())
check("结束后输入框可用", page.cmd_input.isEnabled())

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS}")
    os._exit(1)
print("ALL PASS")
os._exit(0)
