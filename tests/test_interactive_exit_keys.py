"""用户主动结束交互时，必须按程序类型发送它认识的退出键。

根因回归（2026-12-10 截图）：
  vim 里编辑只读文件后用 :wq! 存不了，用户按 Ctrl+C / 点「结束交互」都退不出来，
  会话卡到 30 分钟超时复位，UI 退回普通命令模式但 vim 仍占着终端，彻底失控。

原因：Ctrl+C (\\x03) 对 vim 只是「取消当前操作」，不会退出程序。旧版收尾只发一个
Ctrl+C + 结束标记，标记被 vim 吞掉、反复重试直到超时。修复后按交互类型发送退出键：
  - 编辑器（vim/vi）：Esc + :q! + 回车
  - pager / monitor（less/top）：q

同时校验：程序自然退出（见到 1049l）时不发任何退出键（不污染 $?）；收尾重试的
提示文案不再误导用户「先输入 exit 退出程序」。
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
    """记住发送内容；收到 echo 结束标记时按当前状态决定是否回显。"""

    def __init__(self, echo_marker=True):
        self.inbox = []
        self.sent = []
        self.echo_marker = echo_marker

    def settimeout(self, _t):
        pass

    def send(self, text):
        self.sent.append(text)
        if text.startswith("echo ") and "NS_END_" in text and self.echo_marker:
            marker = text.split('"')[1].split("$")[0]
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


def run_interactive(s, body, feed=None, marker_echo=True):
    if feed:
        import threading
        threading.Thread(target=feed, daemon=True).start()
    s.finish_wait = 0.3
    return s.run_interactive(body, timeout=3.0, on_chunk=lambda _d: None)


def test_manual_finish_vim_sends_quit():
    """用户主动结束 vim：先 Esc :q! 让 vim 退出，再 Ctrl+C + 结束标记。"""
    print("[1] 手动结束 vim 发送 :q!")
    ch = MockChannel()
    s = _S(ch)

    def feed():
        time.sleep(0.12)
        ch.inbox.append("\x1b[?1049h\x1b[?25lVIMFRAME")
        time.sleep(0.08)
        s.finish_interactive()

    run_interactive(s, "vim runs.sh", feed)
    sent = "".join(ch.sent)
    check("发送了 Esc + :q! 强制退出", "\x1b:q!\r" in sent, ch.sent)
    check("退出键在结束标记之前", sent.find("\x1b:q!\r") < sent.find("echo "), ch.sent)
    check("仍然补发 Ctrl+C 清残留", "\x03" in sent, ch.sent)
    check("确实发了结束标记", any(x.startswith("echo ") for x in ch.sent))


def test_natural_exit_no_quit_keys():
    """vim 自己 :wq 退出（见到 1049l）：不发 :q!、也不发 Ctrl+C。"""
    print("[2] 自然退出不发送退出键")
    ch = MockChannel()
    s = _S(ch)

    def feed():
        time.sleep(0.12)
        ch.inbox.append("\x1b[?1049h\x1b[?25lBODY")
        time.sleep(0.08)
        ch.inbox.append("\x1b[?1049l")
        time.sleep(0.08)
        s.finish_interactive()

    run_interactive(s, "vim a.txt", feed)
    sent = "".join(ch.sent)
    check("自然退出不发 :q!", ":q!" not in sent, ch.sent)
    check("自然退出不发 Ctrl+C（不污染 $?）", "\x03" not in sent, ch.sent)


def test_top_manual_finish_sends_q():
    """用户主动结束 top：发送 q（top 认识 q）。"""
    print("[3] 手动结束 top 发送 q")
    ch = MockChannel()
    s = _S(ch)

    def feed():
        time.sleep(0.12)
        ch.inbox.append("\x1b[?1049h\x1b[?25lTOPFRAME")
        time.sleep(0.08)
        s.finish_interactive()

    run_interactive(s, "top", feed)
    sent = "".join(ch.sent)
    check("手动结束 top 发送 q", "q" in sent, ch.sent)


def test_retry_hint_no_exit_mislead():
    """收尾重试提示不再误导用户「先输入 exit 退出程序」。"""
    print("[4] 收尾重试提示文案")
    # 直接校验源码里不含旧的错误引导（运行时路径依赖多次超时，源码校验更稳）
    import inspect
    src = inspect.getsource(SSHSession._collect_interactive)
    check("不再提示「先输入 exit 退出程序」", "先输入 exit" not in src)
    check("改为「已重发退出键」", "已重发退出键" in src)


if __name__ == "__main__":
    test_manual_finish_vim_sends_quit()
    test_natural_exit_no_quit_keys()
    test_top_manual_finish_sends_q()
    test_retry_hint_no_exit_mislead()
    print(f"\n{OK} passed, {BAD} failed")
    sys.exit(1 if BAD else 0)
