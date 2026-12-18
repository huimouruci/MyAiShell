"""传输中切标签：进度信号不丢失、不打断传输、不被路径切换冲掉目标目录。"""
import os
import sys
import threading
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402
from myaishell.files_panel import FilePanel  # noqa: E402

app = QApplication.instance() or QApplication([])


def make_panel():
    p = FilePanel(lambda: None)
    return p


# 1) _on_progress 必须把进度发给 _transfer_task，而不是会被覆盖的 _task
p = make_panel()
got = []
p._transfer_task = types.SimpleNamespace(
    bridge=types.SimpleNamespace(progress=types.SimpleNamespace(emit=lambda v: got.append(v)))
)
p._task = types.SimpleNamespace(  # 模拟切页新建的目录列举任务
    bridge=types.SimpleNamespace(progress=types.SimpleNamespace(emit=lambda v: got.append(("WRONG", v))))
)
p._last_emit = 0.0
p._on_progress(50, 100, 1, 2)
assert got and got[0] == (1, 2, 50, 50, 100), got
assert not any(isinstance(x, tuple) and len(x) == 2 and x[0] == "WRONG" for x in got), "进度发给了错误任务"

# 2) 传输中 follow_shell 必须直接返回，不触发远程目录切换
p = make_panel()
p._busy = True
calls = []
p._goto_remote = lambda path: calls.append(path)
p.follow_shell("/shell/cwd")
p.follow_shell("")
assert calls == [], f"传输中不应切换目录，实际调用 {calls}"

# 3) 空闲时 follow_shell 仍会把远程栏对齐到命令行目录（回归原行为）
p._busy = False
p._loaded_for = ""
p.remote_path = "/old"
p.follow_shell("/shell/cwd")
assert calls == ["/shell/cwd"], f"空闲时应切换目录，实际调用 {calls}"

# 4) 看门狗：线程已结束但 busy 没清 -> 强制复位
p = make_panel()
p._busy = True
finished = threading.Thread(target=lambda: None)
finished.start()
finished.join()
p._transfer_task = types.SimpleNamespace(_thread=finished)
statuses = []
p.status.connect(lambda m: statuses.append(m))
p._check_transfer_health()
assert p._busy is False, "线程结束后应复位忙状态"
assert any("复位" in s for s in statuses), statuses

# 5) 看门狗：线程仍在跑时不能误复位
p = make_panel()
p._busy = True
gate = threading.Event()
running = threading.Thread(target=lambda: gate.wait(2))
running.start()
p._transfer_task = types.SimpleNamespace(_thread=running)
p._check_transfer_health()
assert p._busy is True, "线程仍在运行时不能复位"
gate.set()
running.join()

print("ALL OK - 传输中切标签不打断、进度不丢失、卡死可复位")
