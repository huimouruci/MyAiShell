"""vim :wq 正常存盘退出不应被误报成「命令被中途终止」。

根因回归：_send_marker 旧版无条件先发 Ctrl+C，vim 自己退出后 shell 已回提示符，
Ctrl+C 会把 $? 污染成 130（128+SIGINT），exit_codes 翻译成「你按了 Ctrl-C /
命令被中途终止」。修复后由「程序是否自然退出」决定是否发 Ctrl+C。
"""
import socket
import sys
import time

sys.path.insert(0, ".")
from myaishell.ssh_session import SSHSession  # noqa: E402

OK = 0
BAD = 0


def check(name, cond, extra=""):
    global OK, BAD
    if cond:
        OK += 1
        print(f"  ok   {name}")
    else:
        BAD += 1
        print(f"  FAIL {name} {extra}")


class MockChannel:
    def __init__(self):
        self.inbox = []
        self.sent = []

    def settimeout(self, _t):
        pass

    def send(self, text):
        self.sent.append(text)
        if text.startswith("echo ") and "NS_END_" in text:
            marker = text.split('"')[1].split("$")[0]
            # 模拟 vim 真实退出码 0（存盘成功）
            self.inbox.append(marker + "0:root:/root\n")

    def recv(self, _n=65536):
        if self.inbox:
            return self.inbox.pop(0).encode()
        time.sleep(0.001)
        raise socket.timeout()


class _S(SSHSession):
    def __init__(self, chan):
        super().__init__("h", 22, "u", "p")
        self.chan = chan
        self.client = object()

    @property
    def alive(self):
        return True


def test_natural_exit_no_ctrlc():
    """vim :wq 自己退出（见到 1049l）→ 自然收尾，不发 Ctrl+C，退出码 0。"""
    print("[1] vim :wq 自然退出")
    ch = MockChannel()
    s = _S(ch)
    body = "vim a.txt\n"

    def feed():
        time.sleep(0.12)
        # vim 进入全屏，随后 :wq 存盘退出（离开交替屏幕）
        ch.inbox.append("\x1b[?1049h\x1b[?25lBODY")
        time.sleep(0.08)
        ch.inbox.append("\x1b[?1049l")
        time.sleep(0.08)
        # UI 层「自动收尾」也会调 finish_interactive（只置位，不额外发键）
        s.finish_interactive()

    import threading
    threading.Thread(target=feed, daemon=True).start()
    s.finish_wait = 0.4
    code, out, cwd = s.run_interactive(body.rstrip("\n"), timeout=3.0,
                                       on_chunk=lambda _d: None)
    check("返回码为 0（存盘成功）", code == 0, f"code={code}")
    check("cwd 正确", cwd == "/root", repr(cwd))
    check("未对 shell 发 Ctrl+C", "\x03" not in ch.sent,
          [x for x in ch.sent if "\x03" in x])
    check("确实发了结束标记", any(x.startswith("echo ") for x in ch.sent))


def test_manual_finish_sends_ctrlc():
    """用户手动点「结束交互」（程序仍在前台）→ 仍需 Ctrl+C 打断。"""
    print("[2] 用户手动结束交互")
    ch = MockChannel()
    s = _S(ch)
    body = "top\n"

    def feed():
        time.sleep(0.12)
        ch.inbox.append("\x1b[?1049h\x1b[?25lTOPFRAME")
        time.sleep(0.08)
        # 用户点「结束交互」，此时 top 还在前台，未发 1049l
        s.finish_interactive()

    import threading
    threading.Thread(target=feed, daemon=True).start()
    s.finish_wait = 0.4
    s.run_interactive(body.rstrip("\n"), timeout=3.0, on_chunk=lambda _d: None)
    check("手动结束仍发 Ctrl+C", "\x03" in ch.sent,
          ch.sent)
    check("自然退出标志为 False", s._inter_natural_exit is False)


if __name__ == "__main__":
    test_natural_exit_no_ctrlc()
    test_manual_finish_sends_ctrlc()
    print(f"\n{OK} passed, {BAD} failed")
    sys.exit(1 if BAD else 0)
