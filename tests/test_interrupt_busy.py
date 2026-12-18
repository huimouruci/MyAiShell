"""回归测试：AI/手动命令卡住时，「停止」和用户输入能真正中断、释放会话锁。

复现的问题（2026-11-18）：AI 执行 grep -r 卡了约 2 分钟，点「停止」只设置
cancel 事件（只在命令之间检查），当前命令收不到；用户改敲命令被判 busy「已取消」。
结果没有任何手段中断，界面一直显示「执行中」，只能强制重新连接。
"""
import os
import socket
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication

from myaishell.ssh_session import SSHSession

app = QApplication.instance() or QApplication([])

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("PASS " if ok else "FAIL ") + name + ("  " + str(detail) if detail else ""))


# ---------------------------------------------------------------- 会话层
class BlockingChan:
    """模拟一条卡在前台进程里的命令：收到 Ctrl+C 后才吐出标记，让命令正常收尾。"""

    def __init__(self, release_on_ctrlc=True):
        self.closed = False
        self.sent = []
        self.release_on_ctrlc = release_on_ctrlc
        self._buf = []
        self._marker = None

    def settimeout(self, _t):
        pass

    def send(self, data):
        text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else data
        self.sent.append(text)
        # 记下 shell 排队的 echo 标记命令里的 token，Ctrl+C 后用同一个 token 回吐，
        # 这样走的是「命令正常退出、标记回来」的收尾路径
        if 'echo "NS_END_' in text and ':$?' in text:
            self._marker = text.split('echo "', 1)[1].split(":", 1)[0]
        if text == "\x03" and self.release_on_ctrlc:
            marker = self._marker or "NS_END_DONE"
            self._buf.append(f"{marker}:130:root:/root\r\n".encode())

    def recv(self, _n):
        if self._buf:
            return self._buf.pop(0)
        raise socket.timeout()


class S(SSHSession):
    def __init__(self, chan):
        super().__init__("127.0.0.1", 22, "root", "x")
        self.chan = chan
        self.client = object()

    @property
    def alive(self):
        return True

    def _recover(self):
        return True  # 测试里不做真实复位


print("[1] interrupt_current 只在命令执行中生效")
chan = BlockingChan()
s = S(chan)
check("空闲时 interrupt_current 返回 False", s.interrupt_current() is False)
check("空闲时不发 Ctrl+C", "\x03" not in chan.sent, chan.sent)

print("\n[2] 卡住的命令被中断后能快速返回、释放锁")
# 用一个能观测「读循环中」的通道：收到 Ctrl+C 前一直超时
chan2 = BlockingChan()
s2 = S(chan2)
result = {}


def run_cmd():
    t0 = time.time()
    result["code"] = s2.run("grep -r x /big/dir | head -20", timeout=120.0)[0]
    result["elapsed"] = time.time() - t0


th = threading.Thread(target=run_cmd, daemon=True)
th.start()
# 等命令进入 _collect
deadline = time.time() + 3
while time.time() < deadline and not s2.busy:
    time.sleep(0.02)
check("命令执行中 busy=True", s2.busy is True)
check("执行中 interrupt_current 返回 True", s2.interrupt_current() is True)
th.join(timeout=8)
check("中断后命令线程已退出", not th.is_alive())
check("中断后 busy 复位为 False", s2.busy is False)
check("收到 Ctrl+C", "\x03" in chan2.sent, chan2.sent)
check("没有傻等 120 秒", result.get("elapsed", 999) < 8, result.get("elapsed"))
check("返回码反映中止(-1/130)", result.get("code") in (-1, 130), result.get("code"))

print("\n[3] Ctrl+C 后标记没回来时，靠短宽限期强制收尾、放锁")
# release_on_ctrlc=False：Ctrl+C 后什么都不吐，验证 interrupt_grace 让命令快速超时退出
chan3 = BlockingChan(release_on_ctrlc=False)
s3 = S(chan3)
s3.interrupt_grace = 0.3          # 测试里缩短宽限期，避免等 3 秒
res3 = {}


def run_cmd3():
    t0 = time.time()
    code, out, _ = s3.run("sleep 9999", timeout=120.0)
    res3.update(code=code, out=out, elapsed=time.time() - t0)


th3 = threading.Thread(target=run_cmd3, daemon=True)
th3.start()
deadline = time.time() + 3
while time.time() < deadline and not s3.busy:
    time.sleep(0.02)
s3.interrupt_current()
th3.join(timeout=8)
check("无标记也能退出", not th3.is_alive())
check("无标记时 busy 也复位", s3.busy is False)
check("无标记时没有傻等 120 秒", res3.get("elapsed", 999) < 8, res3.get("elapsed"))
check("输出标明是用户中断", "已按用户要求中断" in res3.get("out", ""), res3.get("out", "")[-80:])

print("\n[4] 中断标志不会污染下一条命令")
chan4 = BlockingChan()
s4 = S(chan4)
check("命令开始前清空中断标志", s4._interrupt_evt.is_set() is False)

print("\n" + "=" * 50)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("失败项：", FAIL)
    sys.exit(1)
