"""tqdm 多进度条（modelscope / huggingface snapshot_download）不刷屏回归测试。

场景：``fetch-text-encoder.py`` 调用 ``snapshot_download(..., max_workers=8)``，
tqdm 为 8 个分片各开一条进度条，靠 ``\\n*pos + \\r + 条形 + ESC[A*pos``
在固定的 8 行里来回重绘（与 ``tqdm.std.tqdm.moveto`` / ``display`` 完全一致）。

旧实现把每个 ``\\n`` 都当「永久新起一行」，每刷一帧就多留 8 行废弃进度，
下载几十 GB 时直接刷屏。这里验证：8 行原地刷新、最新百分比/速率可见、
历史命令行不被吞、无控制字符残留。

运行：QT_QPA_PLATFORM=offscreen python tests/test_tqdm_multibar_progress.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.progress_log import ProgressState, progress_ops  # noqa: E402
from myaishell.ssh_session import StreamDecoder  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


def tqdm_frames(nbars: int = 8, nframes: int = 10) -> str:
    """复刻 tqdm.std.tqdm.moveto + display 的真实控制字节序列。"""
    out: list[str] = []

    def display(pos: int, msg: str) -> None:
        s = ""
        if pos:
            s += "\n" * pos          # moveto(pos)
        s += "\r" + msg              # sp(msg)
        if pos:
            s += "\x1b[A" * pos      # moveto(-pos)
        out.append(s)

    def bar(i: int, n: int) -> str:
        pct = min(99, n * 5)
        filled = "#" * (pct // 10)
        return (f"model-0000{i + 1}-of-00009.safetensors: {pct:3d}%|"
                f"{filled:<10}| {n * 100}M/4.90G [00:{n:02d}<02:10:00, {300 + n * 17}kB/s]")

    for i in range(nbars):
        display(i, bar(i, 0))
    for n in range(1, nframes + 1):
        for i in range(nbars):
            display(i, bar(i, n))
    return "".join(out)


def new_page():
    app = QApplication.instance() or QApplication(sys.argv)
    store = ConfigStore(Path(tempfile.mkdtemp(prefix="t_tqdm_")) / "servers.json")
    srv = {"id": "t", "name": "t", "system": "linux", "group": "默认",
           "host": "h", "port": 22, "username": "root", "password": "",
           "remember": False, "note": ""}
    page = SessionPage(srv, store, None)
    page._renderer.listing_hint = False
    page._term_log.clear()
    return app, page


def feed_chunks(page, raw: str, size: int = 9) -> None:
    dec = StreamDecoder()
    data = raw.encode("utf-8")
    for i in range(0, len(data), size):
        text = dec.feed(data[i:i + size])
        if text:
            page.append_output(text)
    tail = dec.flush()
    if tail:
        page.append_output(tail)


RAW = tqdm_frames(8, 12)

print("[1] 纯状态机：8 条进度条 × 12 帧，固定 8 行原地刷新")
st = ProgressState()
for i in range(0, len(RAW), 17):
    progress_ops(RAW[i:i + 17], st)
lines = "\n".join(st.lines)
check("窗口恒为 8 条进度行", len(st.lines) == 8, f"lines={len(st.lines)}")
check("8 个分片各自保留最新帧",
      all(f"model-0000{i + 1}-of-00009.safetensors:  60%|" in lines for i in range(8)),
      repr(lines[:300]))
check("最新下载速率可见", "504kB/s" in lines, repr(lines[-160:]))
check("无 0% 废弃中间帧", "  0%|" not in lines, repr(lines[:300]))

print("\n[2] 长跑 200 帧不增长历史")
st2 = ProgressState()
for chunk in tqdm_frames(8, 200):
    progress_ops(chunk, st2)
check("200 帧后仍只有 8 行", len(st2.lines) == 8, f"lines={len(st2.lines)}")
check("末帧为第 200 帧", "999%" not in "\n".join(st2.lines) and "00:200" in "\n".join(st2.lines),
      repr(st2.lines[-2:]))

print("\n[3] SessionPage 集成：跨 chunk 解码、历史不丢、无刷屏")
app, page = new_page()
page.append_output("历史行0\n历史行1\n")
page.append_cmd("python fetch-text-encoder.py")
page.append_output("\n[download] 从 ModelScope 拉取 T5Gemma\n")
base = page._term_log.full.blockCount()
feed_chunks(page, RAW, size=9)
text = page._term_log.full.toPlainText()
blocks = page._term_log.full.blockCount()
check("只新增不超过 8 个进度 block（不刷屏）", 1 <= blocks - base <= 8,
      f"base={base} now={blocks}")
check("历史行与命令完整保留",
      "历史行0" in text and "历史行1" in text and "$ python fetch-text-encoder.py" in text,
      repr(text[:180]))
check("8 个分片最新帧都在终端",
      all(f"model-0000{i + 1}-of-00009.safetensors:  60%|" in text for i in range(8)),
      repr(text[-300:]))
check("无控制字符残留",
      not any(g in text for g in ("\x1b", "\r", "\x00", "\x07", "\b", "\ufffd")),
      repr(text[:200]))

if FAILS:
    print(f"\n有 {len(FAILS)} 项失败：{FAILS}")
    sys.exit(1)
print("\n全部通过")
