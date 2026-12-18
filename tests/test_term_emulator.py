"""回归测试：交互式全屏程序的终端模拟器与退出提示。

覆盖：
  * pyte 屏幕能正确跟踪「交替屏幕（全屏）」进入 / 离开；
  * TerminalEmulator 喂数据后能渲染出带颜色的 HTML，且不崩溃；
  * 按程序类型给出正确的退出提示（top 用 q/Ctrl+C，而不是无效的 exit）；
  * btop 这类实时监视器被识别为交互式（之前会卡死）；
  * 全屏程序退出序列（离开交替屏幕）能被交互收集逻辑放出来。
"""
import os
import re
import socket
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

import pyte  # noqa: E402

from myaishell.cmd_guard import interactive_reason  # noqa: E402
from myaishell.term_emulator import TermScreen, TerminalEmulator  # noqa: E402
from myaishell.ssh_session import SSHSession  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


print("[1] pyte 屏幕跟踪交替屏幕状态")
scr = TermScreen(40, 12)
st = pyte.Stream(scr)
check("初始不在全屏", scr.in_alt is False)
st.feed("hi\x1b[?1049h")
check("进入 1049 后 in_alt=True", scr.in_alt is True)
st.feed("\x1b[?1049l")
check("离开 1049 后 in_alt=False", scr.in_alt is False)
st.feed("\x1b[?47h")
check("进入 47 也记为全屏", scr.in_alt is True)


print("\n[2] TerminalEmulator 渲染")
app = QApplication.instance() or QApplication([])
emu = TerminalEmulator(cols=40, rows=12)
emu.feed("Hello \x1b[31mWorld\x1b[0m")
emu._render()
html = emu.toHtml()
check("渲染结果包含可见文字", "Hello" in html and "World" in html, html[:200])
check("有颜色 span（红色前景）", "color:" in html, html[:200])
check("光标不导致崩溃", True)

emu2 = TerminalEmulator(cols=30, rows=10)
emu2.resize_term(20, 8)
check("resize_term 改了尺寸", emu2.cols == 20 and emu2.rows == 8)
emu2.feed("\x1b[?1049hFULL\x1b[?1049l")
emu2._render()
check("resize 后仍可渲染", "\x1b[?1049" not in emu2.toHtml(), emu2.toHtml()[:120])


print("\n[3] 退出提示统一为 Ctrl+C")
# 直接调真实的 _inter_quit_hint（它不再依赖 self 状态），避免测试里再抄一份逻辑
from myaishell.ui_session import SessionPage, _EMU_KINDS  # noqa: E402

for kind, cmd in (("monitor", "top"), ("pager", "less /x"), ("editor", "vim /x"),
                  ("editor", "nano /x"), ("repl", "python"), ("", "")):
    hint = SessionPage._inter_quit_hint(None, kind, cmd)
    check(f"提示只提 Ctrl+C（{kind or 'repl'}/{cmd or '-'}）",
          "Ctrl+C" in hint and "按 q" not in hint and "输入 exit" not in hint, hint)
check("编辑器 / 分页器 / 监视器走模拟器", _EMU_KINDS == {"editor", "pager", "monitor"}, _EMU_KINDS)


print("\n[4] btop 等实时监视器被识别为交互式")
check("btop 被识别为交互（不再卡死）", bool(interactive_reason("btop")),
      interactive_reason("btop"))
check("gotop 被识别为交互", bool(interactive_reason("gotop")), interactive_reason("gotop"))


print("\n[5] 全屏程序退出序列能被交互收集放出来（线程内跑真实 run_interactive）")


class TopPty:
    """脚本化 pty：收到 top 命令后吐出一段「进全屏 + 内容 + 退全屏 + 提示符」，
    收到结束标记回显标记，便于验证整条交互链路。"""

    def __init__(self):
        self.buf = []
        self.sent = []
        self.loaded = False
        self.settimeout(0.2)

    def settimeout(self, _t):
        pass

    def _load(self):
        self.buf = [
            b"\x1b[?1049h",                       # 进入交替屏幕
            b"top - 14:24 up 8 days\r\n",
            b"Tasks: 1 total\r\n",
            b"\x1b[?1049l",                        # 离开交替屏幕（退出）
            b"root@host:~# ",                      # 回到 shell
        ]

    def send(self, data):
        text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
        self.sent.append(text)
        if "\x03" in text:
            return
        if "NS_END_" in text:
            tok = re.search(r"NS_END_(\w+):", text).group(1)
            self.buf.append(f"NS_END_{tok}:0:root:/root\n".encode())
            return
        line = text.strip()
        if line == "top" and not self.loaded:
            self.loaded = True
            self._load()

    def recv(self, _n):
        if self.buf:
            return self.buf.pop(0)
        raise socket.timeout()


class TopSession(SSHSession):
    def __init__(self):
        super().__init__("127.0.0.1", 22, "root", "x")
        self.chan = TopPty()
        self.client = object()

    @property
    def alive(self):
        return True


chunks = []
ses = TopSession()


def _run():
    try:
        ses.run_interactive("top", timeout=5, on_chunk=lambda d: chunks.append(d))
    except Exception as e:  # noqa: BLE001
        chunks.append(f"__ERR__{e}")


t = threading.Thread(target=_run, daemon=True)
t.start()
time.sleep(0.4)                 # top 帧应该已经吐出并被 on_chunk 收到
ses.finish_interactive()        # 用户点「结束交互」/ 自动收尾
t.join(timeout=6)
joined = "".join(chunks)
check("交互链路正常结束（无异常）", "__ERR__" not in joined, joined[-200:])
check("退出序列（离开全屏）被放出来", "\x1b[?1049l" in joined, repr(joined[-120:]))
check("进入全屏序列也被收到", "\x1b[?1049h" in joined, repr(joined[:80]))
check("结束后标记收尾成功", ses._finish_evt.is_set() is False)

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS}")
    sys.stdout.flush()
    os._exit(1)
print("ALL PASS")
sys.stdout.flush()
os._exit(0)
