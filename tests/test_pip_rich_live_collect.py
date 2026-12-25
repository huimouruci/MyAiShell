"""端到端回归：pip 26.x（rich Live）长下载帧经 SSHSession._collect → UI 后，
进度百分比、已下载量、网速、ETA 必须实时显示且原地刷新，不刷屏、不吃历史行。"""
import io
import os
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Git Bash 里 TERM=dumb 会让 rich 关闭 \r\x1b[2K 控制码，导致生成不了真实 pip 帧
os.environ["TERM"] = "xterm"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402
from pip._vendor.rich.console import Console  # noqa: E402
from pip._vendor.rich.progress import (  # noqa: E402
    BarColumn, DownloadColumn, Progress, TextColumn, TimeRemainingColumn,
    TransferSpeedColumn,
)

from myaishell import ssh_session  # noqa: E402
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


def real_pip_frames(n=8):
    """用 pip 自带的 rich 生成与真实 pip 26.x 完全一致的进度帧字节。"""
    buf = io.StringIO()
    console = Console(file=buf, force_terminal=True, width=120, legacy_windows=False)
    prog = Progress(
        TextColumn("{task.description}"), BarColumn(), DownloadColumn(),
        TransferSpeedColumn(), TextColumn("eta"), TimeRemainingColumn(),
        console=console, refresh_per_second=5,
    )
    task = prog.add_task("    ", total=908.3 * 1024 * 1024)
    with prog:
        for i in range(1, n + 1):
            prog.update(task, advance=100 * 1024 * 1024)
            time.sleep(0.02)
            # 直接触发一次刷新，避免依赖定时器产生不确定帧数
            prog.refresh()
    return buf.getvalue()


app = QApplication.instance() or QApplication([])
store = ConfigStore()
page = SessionPage(store.servers()[0], store)
page.resize(1100, 700)
page.show()
page.append_cmd("pip install torch==2.5.1")
page.append_output(
    "Looking in indexes: https://download.pytorch.org/whl/cu124\n"
    "Collecting torch==2.5.1\n"
    "  Downloading torch-2.5.1%2Bcu124-cp310-cp310-linux_x86_64.whl (908.3 MB)\n"
)
base_blocks = page._term_log.full.blockCount()

frames = real_pip_frames()
marker = "NS_END_piprich01:"
assert "/s" in frames and "\r\x1b[2K" in frames, repr(frames[:200])
# 模拟 pty 按 40 字节分块到达，末尾带上命令结束标记
data = frames + f"\n{marker}0:root::function:/root\n"
chunks = [data[i:i + 40] for i in range(0, len(data), 40)]
it = iter(chunks)

sess = ssh_session.SSHSession.__new__(ssh_session.SSHSession)
sess._send_lock = threading.Lock()
sess._interrupt_evt = threading.Event()
sess._marker_eaten = False
sess.cwd = "/root"
sess._recv = lambda wait=0.15: next(it, "\x00")   # \x00 让空转可读，不会被当可见字符

result = []
th = threading.Thread(
    target=lambda: result.append(sess._collect(marker, None, page.append_output, "", 0, None)),
    daemon=True,
)
th.start()
th.join(10)
page._flush_chunks()

lines = page._term_log.full.toPlainText().splitlines()
last = lines[-1] if lines else ""
print("[1] 真实 pip rich 帧经 _collect 落盘")
check("_collect 正常收尾", bool(result) and result[0][1] == 0, result)
check("进度行含已下载量", "952.4 MB" in last, repr(last))
check("进度行含网速", "/s" in last, repr(last))
check("进度行含 ETA", "0:00:" in last or "-:--:--" in last, repr(last))
check("原地刷新：只新增 1 行进度", page._term_log.full.blockCount() == base_blocks + 1,
      f"base={base_blocks} now={page._term_log.full.blockCount()}")
check("历史输出完整", any("torch-2.5.1%2Bcu124" in ln for ln in lines), repr(lines[:6]))
check("无控制字符残片", "[38;5;" not in page._term_log.full.toPlainText(), repr(last))

print("\n[2] 长下载刚开始、仅收到一帧且无帧尾换行时，进度与网速也要立刻可见")
page2 = SessionPage(store.servers()[0], store)
page2.resize(1100, 700)
page2.show()
page2.append_cmd("pip install torch==2.5.1")
page2.append_output("  Downloading torch-2.5.1 (908.3 MB)\n")
base2 = page2._term_log.full.blockCount()
first_frame = (
    "\r\x1b[2K     \x1b[38;5;197m" + "━" * 24 + "\x1b[0m\x1b[38;5;237m"
    + "━" * 16 + "\x1b[0m"
    " \x1b[32m128.0/908.3 MB\x1b[0m \x1b[31m3.4 MB/s\x1b[0m eta \x1b[36m0:03:45\x1b[0m"
)
assert len(first_frame) > 128, len(first_frame)
sess2 = ssh_session.SSHSession.__new__(ssh_session.SSHSession)
sess2._send_lock = threading.Lock()
sess2._interrupt_evt = threading.Event()
sess2._marker_eaten = False
sess2.cwd = "/root"

calls = [0]


def fake_recv(wait=0.15):
    calls[0] += 1
    if calls[0] == 1:
        return first_frame
    raise ssh_session.SSHError("测试收尾")


sess2._recv = fake_recv
try:
    sess2._collect(marker, None, page2.append_output, "", 0, None)
except ssh_session.SSHError:
    pass
txt2 = page2._term_log.full.toPlainText()
check("首帧无换行也立刻显示进度", "128.0/908.3 MB" in txt2, repr(txt2[-160:]))
check("首帧无换行也立刻显示网速", "3.4 MB/s" in txt2, repr(txt2[-160:]))
check("首帧无换行也立刻显示 ETA", "0:03:45" in txt2, repr(txt2[-160:]))
check("历史行未被吞", "$ pip install torch==2.5.1" in txt2
      and "Downloading torch-2.5.1 (908.3 MB)" in txt2, repr(txt2))
check("进度落地为末行", "3.4 MB/s" in txt2.splitlines()[-1], repr(txt2.splitlines()[-1]))

if FAILS:
    print(f"\n有 {len(FAILS)} 项失败：{FAILS}")
    sys.exit(1)
print("\n全部通过")
