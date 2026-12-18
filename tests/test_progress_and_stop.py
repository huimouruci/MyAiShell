"""回归测试：终端进度条原地刷新（\\r）+ 停止按钮状态机。

运行：QT_QPA_PLATFORM=offscreen python tests/test_progress_and_stop.py
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import SessionPage, _idle_timeout_kw  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


class StubSession:
    cwd = "/root"
    username = "root"

    def home_dir(self):
        return "/root"

    def listdir(self, path):
        return []

    def alive(self):
        return True

    def run(self, *a, **k):
        return 0, "", self.cwd

    def close(self):
        pass


app = QApplication([])
app.setStyleSheet(QSS)
store = ConfigStore()
srv = store.servers()[0] if store.servers() else {"name": "t", "host": "h", "port": 22, "username": "root"}


class Page(SessionPage):
    def connect_server(self):
        self.session = StubSession()
        self.connected = True
        self._update_prompt()


page = Page(srv, store)
page.resize(1100, 700)
page.show()
page.connect_server()          # 直接建立桩会话，不等 80ms 定时器
app.processEvents()

print("[1] wget/curl 式进度条按 FinalShell 原地刷新（\\r，不刷屏）")
page.out.clear()
page._line_open = False
page.append_output("Connecting to 10.0.50.129:22\n")
for pct in range(0, 101, 10):
    page.append_output(f"\r下载中 {pct}%  [{'#' * (pct // 10)}{' ' * (10 - pct // 10)}]")
page.append_output("\n下载完成\n")
lines = [ln for ln in page.out.toPlainText().splitlines() if ln.strip()]
check("11 次刷新只留一行，不刷屏", len(lines) == 3, lines)
check("只显示末帧，首帧不残留",
      lines[1].startswith("下载中 100%") and "下载中 0%" not in page.out.toPlainText(),
      [lines[1], page.out.toPlainText()[:120]])
check("结果行不丢", lines[2] == "下载完成", lines)

print("[2] 进度在同一块里多次回车（一次性 chunk）")
page.out.clear()
page._line_open = False
page.append_output("开始\n")
page.append_output("  0%\r 33%\r 66%\r100%\n")
lines = [ln for ln in page.out.toPlainText().splitlines() if ln.strip()]
check("四帧原地覆盖，只留末帧", lines == ["开始", "100%"], lines)

print("[3] 带颜色的进度条")
page.out.clear()
page._line_open = False
page.append_output("\x1b[32m 10%\x1b[0m\r\x1b[32m 90%\x1b[0m\n")
plain = page.out.toPlainText().strip()
check("ANSI 颜色码不进入文本，末帧保留", plain == "90%", repr(plain))

print("[4] Windows 换行 \\r\\n 不会被当成回行")
page.out.clear()
page.append_output("a\r\nb\r\n")
lines = [ln for ln in page.out.toPlainText().splitlines() if ln.strip()]
check("\\r\\n 仍按换行处理", lines == ["a", "b"], lines)

print("[5] 停止按钮状态机")
check("初始为「未启动」且不可点", page.btn_stop.text() == "未启动" and not page.btn_stop.isEnabled(),
      (page.btn_stop.text(), page.btn_stop.isEnabled()))
page._set_agent_controls("running")
check("运行中变「停止」且可点", page.btn_stop.text() == "停止" and page.btn_stop.isEnabled(),
      (page.btn_stop.text(), page.btn_stop.isEnabled()))
check("运行中发送按钮置灰", not page.btn_send.isEnabled())
page._stop_requested = False
page._on_agent_finished("已达成目标")
check("结束后变「完成」且不可点", page.btn_stop.text() == "完成" and not page.btn_stop.isEnabled(),
      (page.btn_stop.text(), page.btn_stop.isEnabled()))
check("结束后发送按钮恢复", page.btn_send.isEnabled())

page._set_agent_controls("running")
page._stop_requested = True
page._on_agent_finished("用户中止")
check("手动停止后显示「已停止」", page.btn_stop.text() == "已停止" and not page.btn_stop.isEnabled(),
      page.btn_stop.text())

page._on_agent_failed("模型不可用")
check("失败后显示「失败」", page.btn_stop.text() == "失败" and not page.btn_stop.isEnabled(),
      page.btn_stop.text())

print("[6] 点击停止 -> 停止中")
page._stop_requested = False


class FakeAgent:
    def __init__(self):
        self.cancelled = False

    def is_alive(self):
        return True

    def cancel(self):
        self.cancelled = True


page._agent = FakeAgent()
page._set_agent_controls("running")
page._stop_agent()
check("点停止后按钮显示「停止中」且置灰",
      page.btn_stop.text() == "停止中" and not page.btn_stop.isEnabled(), page.btn_stop.text())
check("确实向代理发出了取消", page._agent.cancelled)
page._agent = None

print("[7] 关于框包含开发者信息")
import inspect  # noqa: E402

from myaishell import main_window as mw  # noqa: E402

src = inspect.getsource(mw.MainWindow.about)
check("关于框含开发者姓名", "张静思" in src)
check("关于框含邮箱", "JasonVibe@163.com" in src)

print("[8] 文件面板下载进度原地刷新")
import time as _time  # noqa: E402


class SlowSess(StubSession):
    def download(self, remote, local, progress=None):
        for i in range(1, 1001):
            if progress:
                progress(i * 2000, 2000000)
            if i % 100 == 0:
                _time.sleep(0.01)


page.session = SlowSess()
page.files._transfer([("C:/tmp/big.bin", "/root/big.bin")], upload=False)
deadline = _time.time() + 8
seen = []
bar_values = []
while _time.time() < deadline and page.files._busy:
    app.processEvents()
    seen.append(page.files.tip.text())
    bar_values.append(page.files.progress.value())
    _time.sleep(0.02)
app.processEvents()
tip = page.files.tip.text()
check("传输结束后提示恢复默认", tip == page.files.IDLE_TIP, repr(tip))
check("过程中提示一直是单行且以 下载中 开头",
      all((not t.count("\n")) and (t.startswith("下载中：") or t == page.files.IDLE_TIP) for t in seen),
      [t for t in seen if not t.startswith("下载中：")][:3])
check("过程中确实刷新过进度", bool(seen) and max(bar_values) > 50, (len(seen), max(bar_values) if bar_values else None))
check("提示里带已传/总量", any("MB" in t and "KB" in t for t in seen), seen[:2])
check("进度条最终 100%", page.files.progress.value() in (0, 100), page.files.progress.value())

print("[9] UI 不再启用无输出自动中断（常驻服务/日志场景回归）")


class OldRunSession:
    def run(self, cmd, timeout=60.0, on_chunk=None):
        return 0, "", "/root"


class KwRunSession:
    def run(self, cmd, timeout=60.0, on_chunk=None, **kwargs):
        return 0, "", "/root"


check("旧签名不加 idle_timeout", _idle_timeout_kw(OldRunSession().run) == {},
      _idle_timeout_kw(OldRunSession().run))
check("支持 idle_timeout 的会话也不传", _idle_timeout_kw(KwRunSession().run) == {},
      _idle_timeout_kw(KwRunSession().run))
check("LocalSession 同样不启用空闲中断",
      _idle_timeout_kw(__import__("myaishell.local_session", fromlist=["LocalSession"])
                       .LocalSession().run) == {})

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS}")
    os._exit(1)
print("ALL PASS")
os._exit(0)
