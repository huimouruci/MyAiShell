"""全量 syslog 与上传加固：代次隔离、停滞看门狗、被占用文件预检、异常落盘。"""
import os
import sys
import threading
import time
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402
from myaishell import syslog  # noqa: E402
from myaishell.files_panel import FilePanel  # noqa: E402

app = QApplication.instance() or QApplication([])

# --- 1) syslog 写盘、脱敏、线程安全 ---
p = syslog.syslog_path()
before = p.read_text(encoding="utf-8") if p.exists() else ""
syslog.info("test", "写入自检", "sk-abcdefgh12345678 password=123456")
after = p.read_text(encoding="utf-8")
assert "写入自检" in after, "syslog 未落盘"
assert "sk-abcdefgh12345678" not in after and "password=123456" not in after, "密钥/密码未脱敏"

# 后台线程写不丢行
errs = []
def writer():
    for i in range(20):
        syslog.debug("test", f"线程行{i}")
ts = [threading.Thread(target=writer) for _ in range(3)]
[t.start() for t in ts]
[t.join() for t in ts]
text = p.read_text(encoding="utf-8")
for i in range(20):
    assert f"线程行{i}" in text, f"线程日志 {i} 丢失"

# --- 2) 代次隔离：旧 gen 的进度 / 完成回调被丢弃 ---
panel = FilePanel(lambda: None)
panel._transfer_gen = 5
got = []
panel._transfer_task = types.SimpleNamespace(
    bridge=types.SimpleNamespace(progress=types.SimpleNamespace(emit=lambda v: got.append(v)))
)
panel._last_emit = 0.0
panel._on_progress(50, 100, 1, 1, gen=4)   # 旧代次
assert got == [], f"旧代次进度未被丢弃: {got}"
panel._on_progress(60, 100, 1, 1, gen=5)   # 当前代次
assert got and got[0][2] == 60, f"当前代次进度应送达: {got}"

# --- 3) 停滞看门狗：线程活着但长时间无进度 -> 强制复位 ---
panel = FilePanel(lambda: None)
panel._busy = True
gate = threading.Event()
alive = threading.Thread(target=lambda: gate.wait(3))
alive.start()
# 真实 BackgroundTask 有 cancel()：看门狗会先请求取消并等线程退出
panel._transfer_task = types.SimpleNamespace(
    _thread=alive, cancel=lambda: gate.set())
panel._last_progress_ts = time.time() - 999     # 很久没进度
statuses = []
panel.status.connect(lambda m: statuses.append(m))
panel._check_transfer_health()
assert panel._busy is False, "停滞应强制复位忙状态"
assert any("中断" in s or "复位" in s for s in statuses), statuses
gate.set(); alive.join()

# --- 4) 正常进行中的传输不被看门狗误复位 ---
panel = FilePanel(lambda: None)
panel._busy = True
gate2 = threading.Event()
alive2 = threading.Thread(target=lambda: gate2.wait(3))
alive2.start()
panel._transfer_task = types.SimpleNamespace(_thread=alive2)
panel._last_progress_ts = time.time()          # 刚有进度
panel._check_transfer_health()
assert panel._busy is True, "进行中的传输不应被误复位"
gate2.set(); alive2.join()

print("ALL OK - syslog 全量落盘 + 传输代次隔离 + 停滞看门狗")
