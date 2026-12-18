"""第二次 sudo -i（sudo timestamp 缓存免密）应快速返回，不空等探测与提示窗口。

运行：QT_QPA_PLATFORM=offscreen python tests/test_sudo_reentry_latency.py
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


class ReentrySSH(SSHSession):
    """模拟「第一次 sudo -i 成功 → exit → 第二次 sudo -i 免密」。

    - ``sudo -n true`` 探测故意慢（2 秒），模拟 PAM/LDAP 卡住的服务器；
    - 第二次 sudo -i 不再提示密码，root shell 约 0.25 秒后就绪；
    - 收尾标记由 root shell 回传。
    """

    def __init__(self) -> None:
        super().__init__("host", 22, "xuexinkeji", "x")
        self.user = "xuexinkeji"
        self.login_user = "xuexinkeji"
        self.user_known = True
        self.sent: list[str] = []
        self.probe_calls = 0
        self.t0 = time.time()
        self.shell_ready_at = 0.0
        self._root = False

    @property
    def alive(self) -> bool:
        return True

    def _send(self, text: str) -> bool:
        self.sent.append(text)
        if text.startswith("sudo -i"):
            self.shell_ready_at = time.time() + 0.25
        return True

    def _drain(self, seconds: float = 0.2) -> str:
        time.sleep(min(seconds, 0.05))
        return ""

    def _recv(self, wait: float = 0.15) -> str | None:
        now = time.time()
        tail = "\n".join(self.sent)
        if not self.shell_ready_at or now < self.shell_ready_at:
            time.sleep(wait)
            return ""
        # root shell 已就绪：只认带 root 用户名的结束标记
        marks = re.findall(r"NS_END_([0-9a-f]{10}):", tail)
        if marks:
            token = marks[-1]
            if not self._root:
                self._root = True
                self.user = "root"
                self.user_known = True
            return (f'echo "NS_END_{token}:$__ns_rc:root::: /root"\n'
                    f'NS_END_{token}:0:root:::/root\n')
        # 新 shell 刚起来时先吐一句提示符，之后安静
        if "root@host" not in tail:
            self.sent.append("root@host:~# ")
            return "root@host:~# "
        time.sleep(wait)
        return ""

    def run(self, cmd: str, timeout: float = 60.0, on_chunk=None,
            recover: bool = True, idle_timeout: float | None = None):
        if cmd.strip() == "sudo -n true":
            self.probe_calls += 1
            time.sleep(2.0)          # 慢探测：正是旧代码卡 10 秒的来源
            return 0, "", self.cwd
        return super().run(cmd, timeout, on_chunk, recover, idle_timeout)


print("[1] 第二次 sudo -i：免密缓存命中，跳过慢探测")
sess = ReentrySSH()
# 先标记「刚验证过 sudo 密码」，等价于第一次 sudo -i 成功后的状态
sess.mark_sudo_ok()
started = time.time()
code, out, cwd = sess.run_with_password("sudo -i", lambda _q: "pw", timeout=20.0)
elapsed = time.time() - started

check("命令成功返回", code == 0, f"{code} {out!r}")
check("已切到 root", sess.user == "root", sess.user)
check("没有跑 sudo -n true 慢探测", sess.probe_calls == 0, str(sess.probe_calls))
check("没有弹出密码框（正文不含密码提示）", "密码:" not in out and "密码：" not in out, repr(out))
check("返回耗时 < 2 秒（旧实现约 3.5 秒以上）", elapsed < 2.0, f"{elapsed:.2f}s")
check("只发一次 sudo -i", sum(s.startswith("sudo -i") for s in sess.sent) == 1,
      repr([s for s in sess.sent if s.startswith("sudo -i")]))

print("\n[2] 缓存过期时仍会探测，但慢探测不应拖到 8 秒")
sess = ReentrySSH()
sess.forget_sudo_ok()
started = time.time()
code, out, cwd = sess.run_with_password("sudo -i", lambda _q: "pw", timeout=20.0)
elapsed = time.time() - started
check("探测只跑一次", sess.probe_calls == 1, str(sess.probe_calls))
check("缓存过期仍可完成切换", code == 0 and sess.user == "root", f"{code} {sess.user}")
check("探测有上限保护，耗时 < 6 秒", elapsed < 6.0, f"{elapsed:.2f}s")

if FAILS:
    print(f"\n有 {len(FAILS)} 项失败：{FAILS}")
    sys.exit(1)
print("\nALL_SUDO_REENTRY_TESTS_PASSED")
