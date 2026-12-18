"""sudo -i 后 exit 收尾，以及 sudo 密码提示回显的回归测试。

运行：QT_QPA_PLATFORM=offscreen python tests/test_shell_exit_and_prompt.py
"""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from myaishell.ssh_session import SSHSession  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


class FakeSSH(SSHSession):
    """只模拟 pty 收发时序，不连真实服务器。"""

    def __init__(self, chunks: list[str], user: str = "xuexinkeji") -> None:
        super().__init__("host", 22, user, "x")
        self.user = user
        self.login_user = user
        self.user_known = True
        self.sent: list[str] = []
        self.chunks = list(chunks)

    @property
    def alive(self) -> bool:
        return True

    def _send(self, text: str) -> bool:
        self.sent.append(text)
        return True

    def _drain(self, seconds: float = 0.2) -> str:
        return ""

    def _recv(self, wait: float = 0.15) -> str | None:
        if self.chunks:
            value = self.chunks.pop(0)
            if value == "":
                time.sleep(wait)      # 模拟真实 pty 的静默等待
            return value
        for s in self.sent:
            m = re.search(r"NS_END_([0-9a-f]{10}):", s)
            if m:
                return f"NS_END_{m.group(1)}:0:{self.user}:::/home/{self.user}\n"
        return ""

    def _sudo_needs_password(self) -> bool:
        return True


print("[1] sudo -i 之后 exit：等子 shell 退出再发结束标记")
sess = FakeSSH(["注销\n"])
emitted: list[str] = []
code, out, cwd = sess.run("exit", timeout=8.0, on_chunk=emitted.append,
                         recover=False, idle_timeout=5.0)
check("exit 已发出", sess.sent and sess.sent[0] == "exit\n", repr(sess.sent[:2]))
check("结束标记在 exit 之后单独发出",
      len(sess.sent) == 2 and sess.sent[1].startswith('echo "NS_END_'), repr(sess.sent))
check("注销输出保留", "注销" in out, repr(out))
check("用户已退回登录账号", sess.user == "xuexinkeji", sess.user)
check("正常退出码 0", code == 0, str(code))
check("目录来自父 shell", cwd == "/home/xuexinkeji", cwd)

print("\n[2] sudo 密码提示只显示一次（不再重放 buf）")
sess = FakeSSH(["[sudo] xuexinkeji 的密码:"])
emitted = []
code, out, cwd = sess.run_with_password("sudo kill -9 12345", lambda _q: "pw",
                                        timeout=8.0, on_chunk=emitted.append)
shown = "".join(emitted)
check("密码提示没有在终端重放", "密码:" not in shown and "密码：" not in shown,
      repr(shown))
check("命令输出仍正常返回", code == 0 and sess.user == "xuexinkeji", f"{code} {sess.user}")
check("密码只发一次", sess.sent.count("pw\n") == 1, repr(sess.sent))
check("没有误发 Ctrl+C", "\x03" not in sess.sent, repr(sess.sent))

print("\n[3] 服务器真的二次要密码：同密码重试一次")
sess = FakeSSH(["[sudo] xuexinkeji 的密码:", "[sudo] xuexinkeji 的密码:"])
emitted = []
code, out, cwd = sess.run_with_password("sudo kill -9 12345", lambda _q: "pw",
                                        timeout=8.0, on_chunk=emitted.append)
check("同一密码只重发一次", sess.sent.count("pw\n") == 2, repr(sess.sent))
check("没有 Ctrl+C 打断", "\x03" not in sess.sent, repr(sess.sent))
check("终端不回显两次密码提示", "密码:" not in "".join(emitted), repr("".join(emitted)))
check("命令正常收尾", code == 0, str(code))

print("\n[4] PAM 认证慢：收尾命令被吃掉后补发密码与标记")
sess = FakeSSH([
    "[sudo] xuexinkeji 的密码:",
    "", "", "", "", "", "",          # 超过 0.8 秒静默：提前发出 tail
    "[sudo] xuexinkeji 的密码:",      # tail 被 sudo 当第二次输入，真的又问一次
])
emitted = []
code, out, cwd = sess.run_with_password("sudo kill -9 12345", lambda _q: "pw",
                                        timeout=8.0, on_chunk=emitted.append)
markers = [s for s in sess.sent if s.startswith("__ns_rc=") and "NS_END_" in s]
check("密码补发一次", sess.sent.count("pw\n") == 2, repr(sess.sent))
check("收尾标记补发一次", len(markers) == 2, repr(markers))
check("没有误发 Ctrl+C", "\x03" not in sess.sent, repr(sess.sent))
check("命令仍能正常收尾", code == 0, str(code))
check("终端不回显两次提示", "密码:" not in "".join(emitted), repr("".join(emitted)))

if FAILS:
    print(f"\n有 {len(FAILS)} 项失败：{FAILS}")
    sys.exit(1)
print("\n全部通过")
