"""下载进度输出按 FinalShell 原地刷新的系统回归测试。

覆盖 docker / docker compose / wget / curl / rsync / pip / conda / apt / yum /
tqdm / huggingface / git clone / scp，以及跨 chunk、CRLF、OSC/CSI、退格、
中文、长行与海量帧。目标是「不刷屏、不丢最终帧、不空行、不乱码」。

运行：QT_QPA_PLATFORM=offscreen python tests/test_finalshell_download_output.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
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


# ---------------------------------------------------------------- 场景样本
DOCKER = (
    "Unable to find image 'ghcr.io/delabash/voicestudio:stable' locally\r\n"
    "stable: Pulling from delabash/voicestudio\r\n"
    "f8c6d8cd27fb: Pulling fs layer\r"
    "f8c6d8cd27fb: Downloading [================>                 ]  1.049MB/65.77MB\r"
    "f8c6d8cd27fb: Downloading [========================>         ] 24.31MB/65.77MB\r"
    "f8c6d8cd27fb: Download complete\r"
    "b9adceb68b4: Pulling fs layer\r"
    "b9adceb68b4: Downloading [====>                              ]  1.049MB/38.43MB\r"
    "b9adceb68b4: Download complete\r"
    "120dc7ca52bd: Downloading [===>                               ]  1.049MB/19.92MB\r"
    "120dc7ca52bd: Download complete\r"
    "Digest: sha256:8f6c2d5e\r\n"
    "Status: Downloaded newer image for ghcr.io/delabash/voicestudio:stable\r\n"
)

DOCKER_COMPOSE = (
    "[+] Pulling\r"
    "\x1b[2K\r ⠋ db Pulling\r"
    "\x1b[1A\x1b[2K\r ⠙ db Pulling\r"
    "\x1b[1A\x1b[2K\r ✔ db Pulled\r"
    "\x1b[2K\r ⠋ web Pulling\r"
    "\x1b[1A\x1b[2K\r ⠹ web Downloading [===>          ] 3.2MB/28.1MB\r"
    "\x1b[1A\x1b[2K\r ✔ web Pulled\r\n"
)

WGET = (
    "--2026-11-30 10:00:00--  http://mirror.test/pkg.tar.gz\r\n"
    "Connecting to mirror.test|10.0.0.1|:80... connected.\r\n"
    "HTTP request sent, awaiting response... 200 OK\r\n"
    "Length: 10485760 (10M) [application/x-tar]\r\n"
    "Saving to: 'pkg.tar.gz'\r\n\r\n"
    "pkg.tar.gz           0%[                    ]       0  --.-KB/s               \r"
    "pkg.tar.gz          35%[=======>             ] 3,584K  1.20MB/s    eta 6s\r"
    "pkg.tar.gz          78%[===============>     ] 7,987K  1.31MB/s    eta 2s\r"
    "pkg.tar.gz         100%[===================>]10,240K  1.40MB/s\r\n\r\n"
    "'pkg.tar.gz' saved [10485760/10485760]\r\n"
)

CURL = (
    "  % Total    % Received % Xferd  Average Speed   Time    Time     Time  Current\r\n"
    "                                 Dload  Upload   Total   Spent    Left  Speed\r\n"
    "\r  0%     0    0%     0    0%      0      0 --:--:-- --:--:-- --:--:--     0"
    "\r 42%  4194k   42%  4194k    0      0   708k      0  0:06  0:05   711k"
    "\r100% 10240k  100% 10240k    0      0  1000k      0  0:10  0:10      0 1200k\r\n"
)

RSYNC = (
    "sending incremental file list\r\n"
    "data/\r"
    "data/big.bin\r"
    "         1,048,576  10%   1.20MB/s    0:00:09\r"
    "         5,242,880  50%   1.31MB/s    0:00:04\r"
    "        10,485,760 100%   1.40MB/s    0:00:00 (xfr#1, to-chk=0/2)\r\n"
    "sent 10,501,234 bytes  received 35 bytes  1.4MB/sec\r\n"
)

PIP = (
    "Collecting torch\r\n"
    "Downloading torch-2.5.0-cp311-manylinux1_x86_64.whl (902.1 MB)\r"
    "\x1b[32m  0%\x1b[0m \x1b[32m|                              | \x1b[0m 1.0/902.1 MB 12.1 MB/s eta 1:14\r"
    "\x1b[32m 47%\x1b[0m \x1b[32m|█████████████                 | \x1b[0m 424.0/902.1 MB 18.2 MB/s eta 0:26\r"
    "\x1b[32m100%\x1b[0m \x1b[32m|██████████████████████████████| \x1b[0m 902.1/902.1 MB 22.4 MB/s\r"
    "Installing collected packages: torch\r\n"
    "Successfully installed torch-2.5.0\r\n"
)

CONDA = (
    "Collecting package metadata (current_repodata.json): done\r\n"
    "Solving environment: done\r\n"
    "╭─ progress ─────────────────────────────╮\r"
    "│ numpy-2.0  |  ███████░░░  62%  8.1MB   │\r"
    "│ scipy-1.14 |  ████░░░░░░  31%  4.2MB   │\r"
    "╰────────────────────────────────────────╯\r\n"
    "done\r\n"
)

APT = (
    "Get:1 http://mirror.test stable/main amd64 libx1 amd64 1.0 [2,048 kB]\r\n"
    "Get:2 http://mirror.test stable/main amd64 libx2 amd64 1.0 [1,024 kB]\r\n"
    " 0% [1 libx1 512 kB/2,048 kB 25%]                               \r"
    "55% [1 libx1 1,126 kB/2,048 kB 55%][2 libx2 512 kB/1,024 kB 50%]\r"
    "100% [Working]\r\n"
    "Fetched 3,072 kB in 2s (1,536 kB/s)\r\n"
)

YUM = (
    "Downloading Packages:\r"
    "(1/3): openssl-3.0-1.el9.x86_64.rpm       1.2 MB/s | 1.5 MB     00:01\r"
    "(2/3): kernel-core-5.14-1.el9.x86_64.rpm  3.1 MB/s | 12 MB      00:03\r"
    "(3/3): bash-5.1-1.el9.x86_64.rpm         989 kB/s | 2.1 MB      00:02\r"
    "Total                                      4.9 MB/s | 16 MB     00:03\r\n"
    "Complete!\r\n"
)

TQDM = (
    "Fetching 4 files:   0%|          | 0/4 [00:00<?, ?it/s]\r"
    "Fetching 4 files:  25%|██▌       | 1/4 [00:02<00:06, 2.10s/it]\r"
    "Fetching 4 files: 100%|██████████| 4/4 [00:08<00:00, 2.01s/it]\r\n"
)

HF_TWO_BARS = (
    "Fetching files:   0%|          | 0/55 [00:00<?, ?it/s]\r"
    "Downloading bytes:   0%|          | 67.1M/30.5GB [00:07<?, ?it/s]\n"
    "\x1b[A\rFetching files:  25%|██▌       | 14/55 [00:03<00:12, 3.10s/it]\x1b[B\r"
    "Downloading bytes:  10%|███       | 3.1G/30.5GB [00:32<04:12, 12.1MB/s]\x1b[A\r"
    "Fetching files: 100%|██████████| 55/55 [00:18<00:00, 3.01s/it]\x1b[B\r"
    "Downloading bytes: 100%|██████████| 30.5G/30.5GB [01:12<00:00, 45.2MB/s]\x1b[A"
)

GIT = (
    "Cloning into 'repo'...\r\n"
    "remote: Enumerating objects: 1024, done.\r\n"
    "remote: Counting objects:  24% (246/1024)\r"
    "remote: Counting objects: 100% (1024/1024), done.\r"
    "Receiving objects:  56% (574/1024), 2.31 MiB | 1.20 MiB/s\r"
    "Receiving objects: 100% (1024/1024), 4.10 MiB | 1.31 MiB/s, done.\r\n"
)

SCP = (
    "\x1b]0; uploading big.iso\x07"
    "big.iso              0%    0     0.0KB/s   --:-- ETA\r"
    "big.iso             45%  4608K   1.2MB/s   00:04 ETA\r"
    "big.iso            100% 10240K   1.4MB/s   00:00\r\n"
)

SCENARIOS = {
    "docker pull": DOCKER,
    "docker compose": DOCKER_COMPOSE,
    "wget": WGET,
    "curl": CURL,
    "rsync": RSYNC,
    "pip": PIP,
    "conda": CONDA,
    "apt": APT,
    "yum": YUM,
    "tqdm/huggingface": TQDM,
    "hf 双进度条": HF_TWO_BARS,
    "git clone": GIT,
    "scp": SCP,
}

# 原地覆盖后应当仍然可见的「终点帧 / 结果行」。中间帧按终端语义被覆盖，
# 这是 FinalShell 的行为，也不再产生几万行无效历史。
FINAL_FRAMES = {
    "docker pull": ["Unable to find image", "stable: Pulling from",
                    "Digest: sha256:8f6c2d5e", "Status: Downloaded"],
    "docker compose": ["✔ web Pulled"],
    "wget": ["pkg.tar.gz         100%[", "'pkg.tar.gz' saved"],
    "curl": ["100% 10240k"],
    "rsync": ["10,485,760 100%", "sent 10,501,234 bytes"],
    "pip": ["Installing collected packages", "Successfully installed torch-2.5.0"],
    "conda": ["╰────────────────────────────────────────╯", "done"],
    "apt": ["100% [Working]", "Fetched 3,072 kB"],
    "yum": ["Total", "Complete!"],
    "tqdm/huggingface": ["Fetching 4 files: 100%|"],
    "hf 双进度条": ["Fetching files: 100%|", "Downloading bytes: 100%|"],
    "git clone": ["remote: Enumerating objects: 1024, done.",
                  "Receiving objects: 100% (1024/1024), 4.10 MiB"],
    "scp": ["big.iso            100%"],
}

# 被覆盖的中间帧绝不能再刷出来
STALE_FRAMES = {
    "docker pull": ["1.049MB/65.77MB", "24.31MB/65.77MB"],
    "wget": ["pkg.tar.gz           0%[", "pkg.tar.gz          35%[", "pkg.tar.gz          78%["],
    "curl": [" 42%"],
    "tqdm/huggingface": ["Fetching 4 files:   0%|", "Fetching 4 files:  25%|"],
    "pip": ["1.0/902.1 MB", "424.0/902.1 MB"],
    "apt": ["0% [1 libx1", "55% [1 libx1"],
    "scp": ["45%"],
}

BAD_GLYPHS = ("\x1b", "\x00", "\x07", "\b", "\r", "\ufffd")


def rendered(raw: str) -> str:
    st = ProgressState()
    progress_ops(raw, st)
    return "\n".join(st.lines)


def new_page():
    app = QApplication.instance() or QApplication(sys.argv)
    store = ConfigStore(Path(tempfile.mkdtemp(prefix="t_fs_")) / "servers.json")
    srv = {"id": "t", "name": "t", "system": "linux", "group": "默认",
           "host": "h", "port": 22, "username": "root", "password": "",
           "remember": False, "note": ""}
    page = SessionPage(srv, store, None)
    page._renderer.listing_hint = False
    page._term_log.clear()
    page._line_open = False
    return app, page


def feed_chunks(page, raw: str, size: int = 9) -> None:
    """按 SSH 真实的字节分块 + 解码路径喂给界面，验证跨 chunk 不丢终点帧。"""
    data = raw.encode("utf-8")
    dec = StreamDecoder()
    for i in range(0, len(data), size):
        text = dec.feed(data[i:i + size])
        if text:
            page.append_output(text)
    tail = dec.flush()
    if tail:
        page.append_output(tail)


def plain(page) -> str:
    return page._term_log.full.toPlainText()


# ---------------------------------------------------------------- 1) 纯函数
print("[1] 原地刷新：只留终点帧，中间帧被覆盖")
for name, raw in SCENARIOS.items():
    text = rendered(raw)
    check(f"{name} 无控制字符残留",
          not any(g in text for g in BAD_GLYPHS), repr(text[:120]))
    missing = [frag for frag in FINAL_FRAMES[name] if frag not in text]
    check(f"{name} 终点帧齐全", not missing, repr(missing))
    stale = [frag for frag in STALE_FRAMES.get(name, []) if frag in text]
    check(f"{name} 中间帧不刷屏", not stale, repr(stale))

print("\n[2] CRLF / 空行 / 块边界 / 控制码")
edge_cases = [
    ("CRLF 只算一次换行", "a\r\nb\r\n", "a\nb\n"),
    ("连续 CRLF 保留真实空行", "A\n\nB\n", "A\n\nB\n"),
    ("块首 bracketed-paste 的空回车不造空行",
     "\x1b[?2004l\r\r\n总内存: 31G\r\n", "\n总内存: 31G\n"),
    ("OSC 标题串整串丢弃", "\x1b]0;title\rx\x07A\n", "A\n"),
    ("光标上移与擦行按终端语义处理", "\x1b[2K\rone\x1b[1A\x1b[2K\rtwo\n", "two\n"),
    ("退格只擦当前帧末字", "下载 |\b/\b-\b\\\r完成\n", "完成\n"),
    ("行尾 \\r 不制造空行", "10%\r", "10%"),
]
for label, raw, expected in edge_cases:
    got = rendered(raw)
    check(label, got == expected, repr(got))

long_line = "层 " + "x" * 600 + " 完成"
check("长行不截断", rendered(long_line) == long_line)

print("\n[3] 海量进度帧不累积历史")
st = ProgressState()
for i in range(5000):
    progress_ops(f"Downloading bytes: {i}MB, 3.3MB/s\r", st)
check("5000 帧只占一行", len(st.lines) == 1 and st.lines[0].startswith("Downloading bytes: 4999MB"),
      repr(st.lines[:3]))

print("\n[4] 双进度条用 ESC[nA/B 分行更新")
st = ProgressState()
progress_ops("Fetch: 0%\rDown: 0%\n", st)
progress_ops("\x1b[A\rFetch: 50%\x1b[B\rDown: 30%\x1b[A", st)
check("两行各自更新，不互相拼帧", st.lines[:2] == ["Fetch: 50%", "Down: 30%"],
      repr(st.lines))

# ---------------------------------------------------------------- 2) 走真实界面
print("\n[5] SessionPage 集成：分块喂入后终点帧可见、历史不丢")
app, page = new_page()
for name, raw in SCENARIOS.items():
    page._term_log.clear()
    page._line_open = False
    feed_chunks(page, raw)
    text = plain(page)
    missing = [frag for frag in FINAL_FRAMES[name] if frag not in text]
    check(f"{name} 终点帧出现在终端", not missing, repr(missing))
    check(f"{name} 终端无转义/乱码字符",
          not any(g in text for g in BAD_GLYPHS), repr(text[:200]))
    stale = [frag for frag in STALE_FRAMES.get(name, []) if frag in text]
    check(f"{name} 终端无刷屏中间帧", not stale, repr(stale))

print("\n[6] 颜色与块边界细节")
page._term_log.clear()
page._line_open = False
page.append_output("历史行\n")
page.append_output("\x1b[32m  0%\x1b[0m\r\x1b[32m100%\x1b[0m\n")
html = page._term_log.full.toHtml()
check("ANSI 颜色仍在 HTML 中", "#" in html and ("color:" in html), html[:120])
check("进度行原地覆盖，历史行保留",
      plain(page).splitlines()[:2] == ["历史行", "100%"], repr(plain(page)))

# 下载输出常以「命令 -> 空行 -> \r 进度帧」开头。Qt 的 insertHtml 会丢掉
# 开头的空 <div>，旧实现按行数记录可重写窗口，于是每刷一帧就多删一行历史，
# 表现为「从下载命令行开始，上面的输出一行一行向下消失」。
page._term_log.clear()
page._line_open = False
page.append_output("历史0\n历史1\n历史2\n历史3\n历史4\n")
page.append_cmd("wget https://example.test/big.bin")
page.append_output("\n")
for i in range(1, 9):
    page.append_output(f"big.bin  {i * 12}%[{'=' * i}]  {i * 100:,}\r")
text = plain(page)
check("空行后连续进度帧不吞历史行",
      all(f"历史{i}" in text for i in range(5)) and "$ wget https://example.test/big.bin" in text,
      repr(text))
check("空行后进度帧只留最后一帧",
      "big.bin  96%" in text and all(f"big.bin  {i * 12}%" not in text for i in range(1, 8)),
      repr(text[-200:]))

page._term_log.clear()
page._line_open = False
page.append_output("abc")             # 上块停在半行
page.append_output("\rdef\rghi\n")   # 本块两个覆盖帧
check("跨块半行不拼接、只留末帧", plain(page).splitlines() == ["ghi"],
      repr(plain(page)))

page._term_log.clear()
page._line_open = False
page.append_output("前\r后")
check("末帧保留为半行状态", page._line_open is True and plain(page) == "后",
      repr(plain(page)))

print("\n[7] grep --color 着色的 ps 输出不丢用户 / PID / 父 PID")
# GNU grep --color=always 对每个匹配词输出
#   \x1b[01;31m\x1b[Kpython\x1b[m\x1b[K
# 两个 ESC[K 曾按「擦整行」处理，把 python 之前的列整段抹掉。
PS_GREP = (
    "root        1000       1  0 8月24 ?        00:00:05 /usr/bin/"
    "\x1b[01;31m\x1b[Kpython\x1b[m\x1b[K3 /usr/bin/networkd-dispatcher --run-startup-triggers\r\n"
    "lianghua 3819269 3819269  0 8月25 pts/9    07:02:34 "
    "\x1b[01;31m\x1b[Kpython\x1b[m\x1b[K3 /xdata/users/lianghua/miniconda3/envs/qwen-72b/bin/"
    "python3 -c from multiprocessing.resource_tracker import main;(60)\r\n"
)
page._term_log.clear()
page._line_open = False
feed_chunks(page, PS_GREP, size=7)
text = plain(page)
lines = [ln for ln in text.splitlines() if ln.strip()]
check("着色行保留用户名 / PID / 父 PID", lines[0].startswith("root        1000       1"),
      repr(lines[:2]))
check("着色行保留启动时间与 CPU 列", "8月24" in lines[0] and "00:00:05" in lines[0],
      repr(lines[0]))
check("匹配词 python 没有丢失", "/usr/bin/python3" in text, repr(text[:200]))
check("第二行同样完整", "lianghua 3819269 3819269" in text, repr(text[:250]))
check("着色输出无控制字符残留", not any(g in text for g in BAD_GLYPHS), repr(text[:200]))

print("\n[8] ESC[K 参数语义")
st = ProgressState()
progress_ops("root 1234 \x1b[Kpython\x1b[m\x1b[K3 cmd\n", st)
check("ESC[K（擦到行尾）不吞掉行首", st.lines[0].startswith("root 1234 "), repr(st.lines))
st = ProgressState()
progress_ops("abcdef\x1b[1KX\n", st)
check("ESC[1K（擦行首）仍生效", st.lines[0] == "X", repr(st.lines))

print("\n[9] 超长 base64 图片行不卡死、不丢内容")
# grep 命中 JSON 里内联的 base64 图片：单行 100 万字符，按 SSH 的 8KB
# 分块到达。旧逻辑逐字符拼接 + 每块整段重写，界面要卡 90 秒以上。
page._term_log.clear()
page._line_open = False
BASE64_LINE = "iVBORw0KGgoAAAANSUhEUgAA" * 42000
BASE64_LINE = BASE64_LINE[:1_000_000]
t0 = time.monotonic()
for i in range(0, len(BASE64_LINE) + 1, 8192):
    page.append_output(BASE64_LINE[i:i + 8192])
page.append_output("\n")
elapsed = time.monotonic() - t0
check("100 万字符单行在 8 秒内处理完", elapsed < 8.0, f"{elapsed:.2f}s")
folded = page._term_log.full.toPlainText()
check("超长行内容一字不少", folded.replace("\n", "") == BASE64_LINE,
      f"got={len(folded)} want={len(BASE64_LINE)}")
check("折成多个 block 而不是单个巨型 block", page._term_log.full.blockCount() > 100,
      str(page._term_log.full.blockCount()))
check("无控制字符残留", not any(g in folded for g in BAD_GLYPHS), repr(folded[:120]))

print("\n[10] rich / uv / pip 的 Live 进度帧（\\r\\x1b[2K内容\\n）不刷屏、速率完整")
# pip / uv / rich 的进度条每帧是 \r\x1b[2K + 带 SGR 颜色的内容 + \n 结尾。
# 帧尾 \n 只是「本帧渲染完」的结束符，下一帧会再次 \r\x1b[2K 覆写同一行。
# 旧逻辑把帧尾 \n 当永久换行，每刷一帧就多留一行：blocks 持续上涨、速率被推到
# 一条条废弃行里，末行只剩进度条横条——正是「下载一会儿后速率消失」的根因。
page._term_log.clear()
page._line_open = False
page.append_output("Downloading nvidia_cublas-12.1.0.3-py3-none-manylinux_2_27_x86_64.whl (421.3 MB)\n")
page.append_cmd("uv pip install --pre vllm")
base_blocks = page._term_log.full.blockCount()
last_rate = ""
for i in range(1, 31):
    speed = f"{i * 3}.7 MB/s"
    frame = ("\r\x1b[2K  \x1b[94m" + "━" * (i % 20 + 1) + "\x1b[0m "
             f"\x1b[32m{i * 14}/421 MB\x1b[0m \x1b[31m{speed}\x1b[0m "
             "eta \x1b[36m0:00:30\x1b[0m\n")
    page.append_output(frame)
    last_rate = speed
check("30 帧后 block 数不增长（原地刷新）",
      page._term_log.full.blockCount() == base_blocks,
      f"base={base_blocks} now={page._term_log.full.blockCount()}")
check("末行保留最新速率文字",
      last_rate in page._term_log.full.toPlainText().splitlines()[-1],
      repr(page._term_log.full.toPlainText().splitlines()[-1]))
check("窗口稳定为 1 行", len(page._progress.lines) == 1, repr(page._progress.lines))

# 跨 chunk 边界：帧头与帧体被拆到两块，仍不应刷屏
page._term_log.clear()
page._line_open = False
page.append_output("Downloading numpy (18.3 MB)\n")
page.append_cmd("pip install")
base2 = page._term_log.full.blockCount()
for i in range(1, 12):
    speed = f"{i}.1 MB/s"
    head = "\r\x1b[2K  \x1b[94m" + "━" * (i % 15 + 1) + "\x1b[0m "
    tail = (f"\x1b[32m{i}/18 MB\x1b[0m \x1b[31m{speed}\x1b[0m "
            "eta \x1b[36m0:00:05\x1b[0m\n")
    page.append_output(head)
    page.append_output(tail)
check("跨块帧头/帧体不刷屏",
      page._term_log.full.blockCount() == base2,
      f"base={base2} now={page._term_log.full.blockCount()}")
check("跨块末行速率完整",
      "11.1 MB/s" in page._term_log.full.toPlainText(),
      repr(page._term_log.full.toPlainText().splitlines()[-1]))

if FAILS:
    print(f"\n有 {len(FAILS)} 项失败：{FAILS}")
    sys.exit(1)
print("\n全部通过")
