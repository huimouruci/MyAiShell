"""交互式命令综合对照测试（测试标准参考 Xshell/xterm 官方说明）。

Xshell 光标标准：块 / 竖线 / 下划线三种样式；vim 普通模式实心块、insert 竖线。
本测试端到端跑通：
  * vim normal -> i(insert) -> ESC -> :wq 存盘退出：光标形状正确切换、退出码 0、不发 Ctrl+C；
  * top：进入全屏 -> q 退出 -> 真实退出码；
  * less：分页器退出；
  * 逐字符键（Esc/i/w/q 等）能原样透传给远端程序。
"""
import os
import socket
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.ssh_session import SSHSession  # noqa: E402
from myaishell.term_emulator import TermScreen, TermStream, TerminalEmulator  # noqa: E402

app = QApplication.instance() or QApplication([])
OK = 0
BAD = 0


def check(name, cond, detail=""):
    global OK, BAD
    if cond:
        OK += 1
        print(f"  ok   {name}")
    else:
        BAD += 1
        print(f"  FAIL {name}  {detail}")


class Chan:
    """脚本化远端：收到命令后按脚本吐帧，收到 echo marker 后回真实结果。"""

    def __init__(self, frames, exit_code=0):
        self.inbox = []
        self.sent = []
        self.frames = list(frames)
        self.marker = None
        self.exit_code = exit_code

    def settimeout(self, _t):
        pass

    def send(self, text):
        self.sent.append(text)
        if text.startswith("echo ") and "NS_END_" in text:
            self.marker = text.split('"')[1].split("$")[0]  # 已含结尾冒号
            self.inbox.append(f"{self.marker}{self.exit_code}:root:/root\n")

    def recv(self, _n=65536):
        if self.inbox:
            return self.inbox.pop(0).encode()
        time.sleep(0.003)
        raise socket.timeout()


class S(SSHSession):
    def __init__(self, ch):
        super().__init__("h", 22, "u", "p")
        self.chan = ch
        self.client = object()

    @property
    def alive(self):
        return True


def run_vim_normal_insert_wq():
    """vim：normal(块) -> i(insert,竖线) -> ESC -> :wq 退出码 0。"""
    print("[1] vim normal -> insert -> :wq 全流程")
    # 帧序列：进入全屏 + 普通模式块光标；按 i 后 -- INSERT -- + 竖线；:wq 离开交替屏幕
    frames = [
        "\x1b[?1049h\x1b[?25l\x1b[2J\x1b[H\x1b[2 q"  # enter + normal block
        "line one\r\n~line two\x1b[1;1H",
        "\x1b[?25l\x1b[6 q-- INSERT --\x1b[2;5H",       # insert bar
        "\x1b[2 q\x1b[?1049l"                             # 回到 normal 并退出
    ]
    ch = Chan(frames, exit_code=0)
    s = S(ch)
    seen_html = []

    def feed_frames():
        time.sleep(0.08)
        for f in frames[:2]:
            ch.inbox.append(f)
            time.sleep(0.08)
        # 用户按 i、输入、ESC、:wq —— 这些是发出去的按键，模拟器侧由远端帧反映
        for k in ("i", "hello", "\x1b", ":wq\r"):
            s.send_keys(k)
        ch.inbox.append(frames[2])
        time.sleep(0.05)
        s.finish_interactive()

    def on_chunk(d):
        seen_html.append(d)

    threading.Thread(target=feed_frames, daemon=True).start()
    s.finish_wait = 0.4
    code, _out, cwd = s.run_interactive("vim a.txt", timeout=3.0, on_chunk=on_chunk)
    check("vim :wq 退出码 0（非中途终止）", code == 0, code)
    check("cwd 正确", cwd == "/root", repr(cwd))
    check("自然退出未发 Ctrl+C", "\x03" not in ch.sent, ch.sent)
    check("按键 i 透传", "i" in ch.sent, ch.sent)
    check("ESC 透传", "\x1b" in ch.sent, ch.sent)
    check(":wq 透传", any(":wq" in x for x in ch.sent), ch.sent)
    check("有输出帧回传", len(seen_html) >= 1, len(seen_html))


def run_top_q():
    """top：进入全屏 -> q 退出 -> 退出码如实返回。"""
    print("[2] top q 退出")
    frames = [
        "\x1b[?1049h\x1b[?25ltop - 10:00 up 1 day\r\nTasks: 100 total\x1b[H",
        "\x1b[?1049l",
    ]
    ch = Chan(frames, exit_code=0)
    s = S(ch)

    def feed_frames():
        time.sleep(0.08)
        ch.inbox.append(frames[0])
        time.sleep(0.08)
        s.send_keys("q")
        ch.inbox.append(frames[1])

    threading.Thread(target=feed_frames, daemon=True).start()
    s.finish_wait = 0.4
    code, _out, _cwd = s.run_interactive("top", timeout=3.0, on_chunk=lambda _d: None)
    check("top q 退出码 0", code == 0, code)
    check("q 键透传", "q" in ch.sent, ch.sent)


def run_less_q():
    """less：分页器 q 退出。"""
    print("[3] less q 退出")
    ch = Chan(["\x1b[?1049h\x1b[?25lline1\r\nline2\x1b[H", "\x1b[?1049l"], exit_code=0)
    s = S(ch)

    def feed_frames():
        time.sleep(0.08)
        ch.inbox.append("\x1b[?1049h\x1b[?25lline1\r\nline2\x1b[H")
        time.sleep(0.08)
        s.send_keys("q")
        ch.inbox.append("\x1b[?1049l")

    threading.Thread(target=feed_frames, daemon=True).start()
    s.finish_wait = 0.4
    code, _out, _cwd = s.run_interactive("less a.log", timeout=3.0, on_chunk=lambda _d: None)
    check("less q 退出码 0", code == 0, code)
    check("交互后锁释放", s.busy is False)


def run_cursor_shape_switch():
    """对照 Xshell 标准：normal 块 -> insert 竖线 -> normal 块。"""
    print("[4] 光标形状对照 Xshell 标准")
    scr = TermScreen(40, 12)
    st = TermStream(scr)
    check("初始块(2)", scr.cursor_shape == 2, scr.cursor_shape)
    st.feed("\x1b[6 q")   # vim insert
    check("insert 竖线(6)", scr.cursor_shape in (5, 6), scr.cursor_shape)
    st.feed("\x1b[2 q")   # vim normal
    check("normal 块(2)", scr.cursor_shape in (0, 1, 2), scr.cursor_shape)


if __name__ == "__main__":
    run_vim_normal_insert_wq()
    run_top_q()
    run_less_q()
    run_cursor_shape_switch()
    print(f"\n{OK} passed, {BAD} failed")
    sys.exit(1 if BAD else 0)
