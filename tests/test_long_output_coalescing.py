"""长任务高频输出不得把 UI 拖死：输出先入队、定时批量落盘。

hf download / docker pull / tail -f 每秒吐出大量 \\r 进度帧。若每个 chunk 都
insertHtml + 自动滚屏一次，QTextDocument 会把主线程拖到无响应。这里验证：
500 个 chunk 只触发 1 次日志写入，进度帧原地覆盖只留末帧、不刷屏不乱码。
"""
from __future__ import annotations

import os
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
import myaishell.ui_session as ui_session  # noqa: E402
from myaishell.ui_session import CHUNK_PENDING_MAX, SessionPage  # noqa: E402

FAILS: list[str] = []


def check(name: str, ok: bool, extra: str = "") -> None:
    print(("  ok   " if ok else "  FAIL ") + name + ("" if ok else f"  {extra}"))
    if not ok:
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


class Page(SessionPage):
    def connect_server(self):
        self.session = StubSession()
        self.connected = True
        self._update_prompt()


app = QApplication.instance() or QApplication([])
app.setStyleSheet(QSS)
store = ConfigStore()
srv = store.servers()[0] if store.servers() else {
    "name": "t", "host": "h", "port": 22, "username": "root"}
page = Page(srv, store)
page.resize(1000, 600)
page.show()
page.connect_server()
app.processEvents()

# 统计真正的 QTextDocument 写入次数
writes = []
original_append = page._term_log.append
original_rewrite = page._term_log.rewrite_tail


def counted_append(html, keep=False):
    writes.append(html)
    return original_append(html, keep)


def counted_rewrite(count, html):
    writes.append(html)
    return original_rewrite(count, html)


page._term_log.append = counted_append
page._term_log.rewrite_tail = counted_rewrite

print("[1] 500 个进度帧合并成一次写入，且只留一行")
page.out.clear()
page._line_open = False
writes.clear()
for i in range(500):
    page._queue_chunk(f"Downloading bytes: {i}MB, 3.3MB/s\r")
check("入队期间没有逐帧写文档", len(writes) == 0, str(len(writes)))
check("已启动合并定时器", page._chunk_timer.isActive())
page._flush_chunks()
check("只写了一次", len(writes) == 1, str(len(writes)))
text = page.out.toPlainText()
lines = [ln for ln in text.splitlines() if ln.strip()]
check("500 帧原地覆盖只留一行", len(lines) == 1, str(len(lines)))
check("只显示末帧", lines == ["Downloading bytes: 499MB, 3.3MB/s"],
      [lines[0], lines[-1]] if lines else [])
check("没有空行 / 乱码", all("Downloading bytes" in ln for ln in lines))
check("队列已清空", not page._chunk_pending and page._chunk_pending_len == 0)

print("[2] 超过上限立即落盘，避免极端输出堆内存")
page.out.clear()
page._line_open = False
writes.clear()
page._queue_chunk("x" * (CHUNK_PENDING_MAX + 1))
check("超长批次立刻写入", len(writes) == 1 and not page._chunk_timer.isActive(),
      str(len(writes)))
# 超长单行按 FOLD_COLS 折成多个 block 以避免 Qt 排版退化；
# 去掉显示层换行后内容必须一字不少。
check("内容没有截断", "x" * (CHUNK_PENDING_MAX + 1) in
      page.out.toPlainText().replace("\n", ""))

print("[3] 命令收尾先冲刷队列，顺序不乱")
page.out.clear()
page._line_open = False
writes.clear()
page._queue_chunk("最后一批输出\r")
page._after_exec((0, "", "/root"))
text = page.out.toPlainText()
check("收尾换行写在这批之后", "最后一批输出" in text and text.index("最后一批输出") < text.rindex("\n"),
      repr(text[-80:]))

print("[4] 清屏丢弃未落盘队列")
page.out.clear()
page._queue_chunk("不该再出现")
page._clear_terminal()
page._flush_chunks()
check("清屏后旧队列不再冒出", "不该再出现" not in page.out.toPlainText())

print("[5] 后台输出积压时背压等待，Qt 队列不会无限膨胀")
orig_signal = page.chunk_out
orig_max = ui_session.CHUNK_BACKLOG_MAX
ui_session.CHUNK_BACKLOG_MAX = 10
page._chunk_backlog = 0
page._chunk_pending.clear()
page._chunk_pending_len = 0


class FakeSignal:
    def emit(self, text):
        page._queue_chunk(text)


page.chunk_out = FakeSignal()
started = threading.Event()
done = []


def emit_worker():
    page._emit_output("x" * 20)
    started.set()
    page._emit_output("y" * 5)
    done.append(True)


thread = threading.Thread(target=emit_worker, daemon=True)
thread.start()
started.wait(timeout=2)
time.sleep(0.1)
check("积压超限时后台线程等待", not done, str(done))
page._flush_chunks()
thread.join(timeout=2)
page._flush_chunks()
check("UI 消化后后台线程继续", done == [True], str(done))
check("两段输出顺序正确", "x" * 20 + "y" * 5 in page.out.toPlainText().replace("\n", ""))
check("积压计数已归零", page._chunk_backlog == 0, str(page._chunk_backlog))
page.chunk_out = orig_signal
ui_session.CHUNK_BACKLOG_MAX = orig_max

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS}")
    os._exit(1)
print("ALL PASS")
os._exit(0)
