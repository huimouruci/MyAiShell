"""闪退现场落盘与长任务输出内存上限（2026-12-09 ucrtbase abort 修复）。

崩溃本身是 C++ 层 abort，无法在进程内恢复；本测试保证两件事：
  1. faulthandler / unraisablehook / crash.log 三层现场记录能正常安装；
  2. QTextDocument 除了 block 数以外还有字符总量上限，pip install 这类
     高频输出不会把文档撑到几十 MB。
"""
import os
import sys
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import faulthandler

from PySide6.QtWidgets import QApplication, QTextEdit  # noqa: E402
from myaishell import syslog  # noqa: E402
from myaishell import app as app_entry  # noqa: E402
from myaishell.config_store import base_dir  # noqa: E402
from myaishell.log_view import CollapsibleLog  # noqa: E402

app = QApplication.instance() or QApplication([])

# --- 0) 异常钩子必须真的装得上（曾因 syslog.py 漏 import sys 抛 NameError，
#        被 main() 的 try 吞掉，导致主线程 / 后台线程异常从未落盘） ---
# 清掉幂等标记后重跑安装，确认两个钩子都被替换
syslog.install_hooks._done = False
syslog.install_hooks()
assert sys.excepthook is not sys.__excepthook__, "主线程 excepthook 未安装"
assert getattr(sys.excepthook, "__module__", "") == "myaishell.syslog", sys.excepthook
assert "install_hooks" in sys.excepthook.__qualname__, sys.excepthook
assert "_thread_hook" in threading.excepthook.__qualname__, threading.excepthook

# --- 1) 崩溃现场三层记录 ---
app_entry._install_crash_diagnostics()
crash_log = base_dir() / "log" / "crash.log"
assert crash_log.exists(), "crash.log 未创建"
assert "=== 启动" in crash_log.read_text(encoding="utf-8"), "crash.log 未写入启动标记"
assert faulthandler.is_enabled(), "faulthandler 未启用"
prev_unraisable = sys.unraisablehook
# 重复安装不能把钩子套娃（内存监控线程也只应起一份）
app_entry._install_crash_diagnostics()
assert sys.unraisablehook is prev_unraisable, "unraisablehook 被重复包装"

# --- 2) QTextDocument 字符上限 ---
w = QTextEdit()
log = CollapsibleLog(w, max_blocks=40, max_chars=4000)
# 20 块，每块 1000 字符：块数没到 40，但字符数 20k 已超上限
for i in range(20):
    log.append(f"<div>{'x' * 1000}</div>")
assert log.full.characterCount() <= 4000, (
    f"完整文档字符数未受控: {log.full.characterCount()}")

# 少量文本不能被误裁
w2 = QTextEdit()
log2 = CollapsibleLog(w2, max_blocks=40, max_chars=4000)
log2.append("<div>hello world</div>")
assert "hello world" in log2.full.toPlainText(), "小文本被误裁"

print("crash diagnostics / document memory cap: OK")
