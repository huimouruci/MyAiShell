"""回归测试：交互式命令不再把会话卡死。

背景：在命令行输入 su 之后，su 停在密码提示上占住常驻 shell，
后续输入的命令全部排队，界面上看起来就是「输入命令没反应」。

运行：python tests/test_interactive_guard.py
"""
import os
import re
import socket
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["MYSHELL_HOME"] = tempfile.mkdtemp(prefix="myshell_guard_")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.ai_engine import AgentBridge, AgentWorker  # noqa: E402
from myaishell.cmd_guard import (  # noqa: E402
    interactive_reason, password_reason, shell_entry_user,
)
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.password_input import MaskedPasswordEdit  # noqa: E402
from myaishell.ssh_session import InteractiveCommand, SSHSession  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


# ------------------------------------------------------------------ 1. 规则
print("[1] 交互式命令识别")
MUST_BLOCK = [
    "sudo su -", "passwd",
    "ssh 47.98.33.200", "top", "htop", "btop", "vi /etc/hosts", "vim /etc/hosts",
    "less /etc/passwd", "tail -f /var/log/messages", "journalctl -f",
    "ping 47.98.33.200", "mysql", "python", "bash", "watch -n1 ls",
    "crontab -e", "cd /root && vim /etc/hosts",
]
MUST_PASS = [
    "ls", "ls -l", "cd /xxdata", "pwd", "df -h", "systemctl status nginx",
    'mysql -e "select 1"', 'python -c "print(1)"', "bash /tmp/x.sh",
    "pip install requests", "cat /etc/passwd | less", "tail -n 50 /var/log/messages",
    "ping -c 4 47.98.33.200", "sudo -n systemctl restart nginx",
    "python -V", "top -b -n1", "grep -r foo /tmp", "echo hi > /tmp/a",
    "sudo -i", "sudo -s", "sudo --login", "sudo -iu deploy",
]
# 需要密码的：不再硬拦，而是走密码输入框
MUST_ASK_PASSWORD = [
    "su", "su -", "su root", "su s", "su -c 'id'", "cd /root && su",
    "sudo ls /root", "sudo systemctl restart nginx", "sudo -u root id",
    "sudo -i", "sudo -s", "sudo -iu deploy",
]
NO_PASSWORD = ["ls", "sudo -n ls", "cat /etc/sudoers", "echo sudo",
               "python -c 'print(1)'", "sudo -n systemctl restart nginx"]

missed = [c for c in MUST_BLOCK if not interactive_reason(c)]
false_pos = [(c, interactive_reason(c)) for c in MUST_PASS if interactive_reason(c)]
check(f"该拦的 {len(MUST_BLOCK)} 条全部拦下", not missed, missed)
check(f"不该拦的 {len(MUST_PASS)} 条全部放行", not false_pos, false_pos)
check("提示里带替代写法", "建议" in interactive_reason("passwd"), interactive_reason("passwd"))
no_pw = [c for c in MUST_ASK_PASSWORD if not password_reason(c)]
leak = [(c, password_reason(c)) for c in NO_PASSWORD if password_reason(c)]
check(f"需要密码的 {len(MUST_ASK_PASSWORD)} 条全部识别", not no_pw, no_pw)
check("不需要密码的不会被误判", not leak, leak)
# sudo -i / sudo -s 后面带命令时只是借登录环境跑一条命令、跑完退回原账号，
# 绝不能当成「切换 shell」——否则 run_with_password 会空等新 shell 标记到超时，
# 界面整个卡死（sudo -i 启动服务失败后输入无响应）。
ENTRY_CASES = [
    ("sudo -i", "root"),
    ("sudo -s", "root"),
    ("sudo -iu deploy", "deploy"),
    ("sudo -u deploy -i", "deploy"),
    ("su - root", "root"),
    ("sudo -i /xdata/qwen-asr-serve --port 8100", ""),
    ("sudo -s systemctl restart nginx", ""),
    ("sudo --login bash", ""),
    ("sudo -u deploy -i systemctl restart nginx", ""),
    ("su - root -c 'id'", ""),
]
bad_entry = [(c, shell_entry_user(c), want) for c, want in ENTRY_CASES
             if shell_entry_user(c) != want]
check(f"shell 切换判定 {len(ENTRY_CASES)} 条正确", not bad_entry, bad_entry)
check("sudo -i 带命令仍需密码框",
      bool(password_reason("sudo -i /xdata/qwen-asr-serve --port 8100")),
      password_reason("sudo -i /xdata/qwen-asr-serve --port 8100"))
check("su 不再被硬拦，改走密码框", interactive_reason("su") == "" and password_reason("su"),
      (interactive_reason("su"), password_reason("su")))

# ------------------------------------------------------------------ 2. 会话层
print("\n[2] 会话层兜底（不碰网络）")
sess = SSHSession("127.0.0.1", 22, "root", "x")
raised = ""
try:
    sess.run("sudo ls /root")
except InteractiveCommand as exc:
    raised = str(exc)
check("sudo 走 run() 时被拒绝（AI 不会替人输密码）", "密码" in raised, raised)
check("被拒绝时没有触碰通道", sess.chan is None)

sess2 = SSHSession("127.0.0.1", 22, "root", "x")
raised2 = ""
try:
    sess2.run("vim /etc/hosts")
except InteractiveCommand as exc:
    raised2 = str(exc)
check("编辑器仍然硬拦", "已拦截" in raised2, raised2)

# ------------------------------------------------------------------ 2b. 密码通道


class FakePty:
    """模拟常驻 shell：记住当前用户与目录，su / sudo 按规定决定要不要密码。

    这层假 pty 是为了复现线上的两个怪象：
      * 已经是 mysql 了还去 su mysql —— 白弹一次密码框，密码必然不对；
      * 一次命令里既打了「Authentication failure」，用户又真的切过去了。
    """

    def __init__(self, user="deploy", cwd="/xxdata", password="pw"):
        self.buf = []
        self.user = user
        self.cwd = cwd
        self.password = password
        self.pending = None          # "su:mysql" / "sudo:root"，等密码中
        self.typed = []              # 收到过的密码
        self.sent = []               # 收到过的所有文本
        self.last_code = 0
        self.stack = []
        self.passwordless = False
        self.fail_after_switch = False
        self.settimeout(0.2)

    def settimeout(self, _t):
        pass

    def _enter(self, target: str) -> None:
        self.stack.append((self.user, self.cwd))
        self.user = target
        self.cwd = "/root" if target == "root" else "/home/" + target

    def send(self, data):
        text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
        self.sent.append(text)
        if "\x03" in text:
            self.pending = None
            return
        m = re.search(r'NS_END_(\w+):', text)
        if m:
            code, self.last_code = self.last_code, 0
            self.buf.append(f"NS_END_{m.group(1)}:{code}:{self.user}:{self.cwd}\n".encode())
            return
        line = text.strip()
        if not line:
            return
        if self.pending:                       # 这一行是密码
            self.typed.append(line)
            kind, target = self.pending.split(":", 1)
            self.pending = None
            if line == self.password:
                self._enter(target)
                self.buf.append(b"\r\n")
                if self.fail_after_switch:
                    self.buf.append(b"su: Authentication failure\r\n")
            else:
                self.last_code = 1
                self.buf.append(b"su: Authentication failure\r\n" if kind == "su"
                                else b"Sorry, try again.\r\n")
            return
        if line == "su" or line.startswith("su "):
            target = next((p for p in line.split()[1:] if not p.startswith("-")), "root")
            if target == self.user:
                self.last_code = 0             # 已经是这个用户，su 只是再套一层 shell
            elif self.user == "root":
                self._enter(target)            # root 切人不需要密码
                self.last_code = 0
            else:
                self.pending = "su:" + target
                self.buf.append(b"Password: ")
            return
        if line == "sudo" or line.startswith("sudo "):
            parts = line.split()
            if "-n" in parts:
                if self.passwordless:
                    self.last_code = 0
                else:
                    self.last_code = 1
                    self.buf.append(b"sudo: a password is required\r\n")
                return
            target = "root"
            for i, p in enumerate(parts):
                if p.startswith("--user="):
                    target = p.split("=", 1)[1]
                elif p in ("-u", "--user") and i + 1 < len(parts):
                    target = parts[i + 1]
                elif p.startswith("-u") and len(p) > 2:
                    target = p[2:]
                elif p.startswith("-") and not p.startswith("--") and "u" in p[1:] and i + 1 < len(parts):
                    target = parts[i + 1]
            if self.user == "root" or self.passwordless:
                if target != self.user:
                    self._enter(target)
                self.last_code = 0
            else:
                self.pending = "sudo:" + target
                self.buf.append(f"[sudo] password for {self.user}: ".encode())
            return
        if line.split()[0] in ("exit", "logout"):
            if self.stack:
                self.user, self.cwd = self.stack.pop()
            self.last_code = 0
            return
        self.last_code = 0

    def recv(self, _n):
        if self.buf:
            return self.buf.pop(0)
        raise socket.timeout()


class FakeSession(SSHSession):
    def __init__(self, user="deploy", passwordless=False):
        super().__init__("127.0.0.1", 22, user, "x")
        self.chan = FakePty(user=user)
        self.chan.passwordless = passwordless
        self.client = object()
        self.user_known = True

    @property
    def alive(self):
        return True


print("\n[2b] pty 里的密码问答（伪通道，不碰网络）")

# 1) 普通账号 su 到别的用户：弹提示 → 送密码 → 切换成功
asked = []
s1 = FakeSession(user="deploy")
code, out, cwd = s1.run_with_password("su mysql", lambda q: (asked.append(q), "pw")[1], timeout=5)
check("识别到 pty 的密码提示", bool(asked) and "Password" in asked[0], asked)
check("密码确实发给了这条 pty", s1.chan.typed == ["pw"], s1.chan.typed)
check("切换成功后当前用户变成 mysql", s1.user == "mysql", s1.user)
check("切换成功返回 0", code == 0, code)
check("切换成功给出提示", "已切换到 mysql" in out, out)
check("密码没有出现在回显里", "pw" not in out, out)

# 2) 取消输入密码
s2 = FakeSession(user="deploy")
code2, out2, _c2 = s2.run_with_password("su mysql", lambda q: None, timeout=5)
check("取消时不再发送密码", s2.chan.typed == [], s2.chan.typed)
check("取消会写进输出", "已取消" in out2 and code2 == -1, out2)

# 3) 密码错：留在原用户，明确说没切成
s3 = FakeSession(user="deploy")
code3, out3, _c3 = s3.run_with_password("su mysql", lambda q: "wrong", timeout=5)
check("密码错时用户没变", s3.user == "deploy", s3.user)
check("密码错时报失败并给出退出码", code3 == 1 and "仍停留在 deploy" in out3, (code3, out3))
check("密码错时提示重新执行", "密码可能不正确" in out3, out3)

# 4) root 切用户不需要密码：不弹框，也不能空等 5 秒
asked.clear()
s4 = FakeSession(user="root")
t0 = time.time()
code4, out4, _c4 = s4.run_with_password("su mysql", lambda q: (asked.append(q), "x")[1], timeout=5)
elapsed = time.time() - t0
check("root 切 mysql 不弹密码框", not asked, asked)
check("root 切 mysql 直接成功", code4 == 0 and s4.user == "mysql", (code4, s4.user))
check("root 切 mysql 不再空等密码提示", elapsed < 3.5, round(elapsed, 2))
check("切换成功后不再报认证失败", "Authentication" not in out4, out4)

# 5) 已经是 mysql 再 su mysql：不弹框，直接说明
asked.clear()
s5 = FakeSession(user="mysql")
code5, out5, _c5 = s5.run_with_password("su mysql", lambda q: (asked.append(q), "x")[1], timeout=5)
check("已经是 mysql 时不再弹密码框", not asked, asked)
check("已经是 mysql 时给出说明", "当前已经是 mysql 用户" in out5 and code5 == 0, out5)

# 6) 服务器多打一句认证失败，但用户确实切过去了：按成功算，那句不再显示
s6 = FakeSession(user="deploy")
s6.chan.fail_after_switch = True
code6, out6, _c6 = s6.run_with_password("su mysql", lambda q: "pw", timeout=5)
check("切换成功时忽略附带的认证失败", code6 == 0, code6)
check("那句认证失败不再出现在输出里", "Authentication failure" not in out6, out6)
check("切换成功时说明已忽略", "已忽略" in out6, out6)

# 7) sudo -i 进 root login shell
asked.clear()
s7 = FakeSession(user="deploy")
code7, out7, _c7 = s7.run_with_password("sudo -i", lambda q: (asked.append(q), "pw")[1], timeout=6)
check("sudo -i 会弹密码框", bool(asked) and "password" in asked[0].lower(), asked)
check("sudo -i 密码确实送出去了", s7.chan.typed == ["pw"], s7.chan.typed)
check("sudo -i 成功进入 root", code7 == 0 and s7.user == "root", (code7, s7.user))
check("进入后提权用户是 root", s7.elevated == "root", s7.elevated)
tail = [t for t in s7.chan.sent if "PS1" in t]
check("进入新 shell 后清掉它的提示符", bool(tail) and 'export PS1=""' in tail[-1], tail)
check("提示用户怎么退回原账号", "exit" in out7, out7)

# 8) 在 root shell 里 exit，回到原用户
code8, out8, _c8 = s7.run("exit", timeout=5)
check("exit 之后回到原用户", s7.user == "deploy" and s7.elevated == "", (s7.user, s7.elevated))
check("exit 之后给出切换说明", "已切换为 deploy" in out8, out8)

# 9) 已经是 root 再 sudo -i：不弹框
asked.clear()
s9 = FakeSession(user="root")
code9, out9, _c9 = s9.run_with_password("sudo -i", lambda q: (asked.append(q), "x")[1], timeout=5)
check("已经是 root 时不再弹密码框", not asked, asked)
check("已经是 root 时给出说明", "当前已经是 root 用户" in out9, out9)

# 10) sudo -iu deploy 认目标用户
s10 = FakeSession(user="root")
code10, out10, _c10 = s10.run_with_password("sudo -iu deploy", lambda q: "pw", timeout=6)
check("sudo -iu deploy 切到 deploy", s10.user == "deploy", s10.user)
check("sudo -iu deploy 返回 0", code10 == 0, code10)

# ------------------------------------------------------------------ 3. 命令行窗口
print("\n[3] 命令行窗口给出明确提示而不是静默排队")


class StubSession:
    cwd = "/xxdata"
    host = "47.98.33.200"
    username = "xuexinkeji"
    env_info = "Linux 3.10\nnode\nuser"
    busy = False
    user = "root"
    login_user = "root"
    elevated = ""

    def __init__(self):
        self.executed = []
        self.passwords = []
        self.interactive_used = False
        self.interactive = False

    def home_dir(self):
        return "/root"

    def listdir(self, p):
        return []

    def run(self, cmd, timeout=60, on_chunk=None, idle_timeout=None):
        self.executed.append(cmd)
        return 0, "", self.cwd

    def run_with_password(self, cmd, ask_password, timeout=180.0, on_chunk=None):
        self.executed.append(cmd)
        pwd = ask_password("Password:")
        self.passwords.append(pwd)
        return (0, "root\n", self.cwd) if pwd is not None else (-1, "", self.cwd)

    def run_interactive(self, cmd, timeout=None, on_chunk=None):
        """交互透传：手动输入时不再拦截，交给会话把用户的按键送进去。"""
        self.executed.append(cmd)
        self.interactive_used = True
        return 0, "", self.cwd

    def close(self):
        pass


app = QApplication([])
app.setStyleSheet(QSS)
store = ConfigStore()
store.update_ai(base_url="http://10.0.50.130:8130/v1", api_key="k", model="qwen3.8-27b")


class Page(SessionPage):
    def connect_server(self):
        pass


def pump(pred, rounds=300):
    for _ in range(rounds):
        app.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return False


page = Page({"id": "t", "name": "t", "host": "47.98.33.200", "port": 22, "username": "root"}, store, None)
page.resize(1000, 700)
page.show()
page.session = StubSession()
page.connected = True
app.processEvents()

page.cmd_input.setText("vim /etc/hosts")
page._run_from_input()
text = page.out.toPlainText()
check("编辑器命令不再被硬拦", "[已拦截]" not in text, text[-200:])
check("编辑器命令走交互透传路径", page.session.executed == ["vim /etc/hosts"] and page.session.interactive_used,
      page.session.executed)
check("终端不再打印进入交互的提示（全屏时看不见）", "[交互模式]" not in text, text[-200:])
page._reset_interactive()       # 收掉交互态，后面还要测普通命令

page.session.executed.clear()
page.cmd_input.setText("ls -l")
page._run_from_input()
check("普通命令照常执行", page.session.executed == ["ls -l"], page.session.executed)
pump(lambda: not getattr(page, "_cmd_running", False))   # 等后台任务收尾，避免影响后面的输入

page.session.executed.clear()
page.session.busy = True
page.cmd_input.setText("pwd")
page._run_from_input()
check("上一条未返回时给出提示", "上一条命令还没返回" in page.out.toPlainText())
check("上一条未返回时不重复排队", page.session.executed == [], page.session.executed)
page.session.busy = False

# 提示符跟的是 shell 里的真实用户：su mysql 之后就必须写 mysql，而不是登录账号
page.session.user = "mysql"
page.session.cwd = "/xxdata"
page._update_prompt()
check("su mysql 后提示符写 mysql 而不是 root",
      page.prompt_label.text() == "mysql@47.98.33.200:/xxdata$", page.prompt_label.text())
check("头部连接信息标出当前真实用户", "mysql" in page.target_label.text(), page.target_label.text())

page.session.user = "root"
page.session.cwd = "/root"
page._update_prompt()
check("root 用户用 # 结尾", page.prompt_label.text() == "root@47.98.33.200:/root#",
      page.prompt_label.text())

page.session.user = "root"
page.session.cwd = "/xxdata"
page._update_prompt()
check("退回原账号后恢复原用户（root 用 #）", page.prompt_label.text() == "root@47.98.33.200:/xxdata#",
      page.prompt_label.text())

# ------------------------------------------------------------------ 3b. 密码输入
print("\n[3b] su / sudo 弹密码框，末位明文、其余打星号")


page.session.executed.clear()
page.cmd_input.setText("su")
page._run_from_input()
shown = pump(lambda: page.pwd_bar.isVisible())
check("输入 su 后弹出密码输入条", shown)
check("密码提示写清了在向谁要密码", "密码" in page.pwd_tip.text(), page.pwd_tip.text())
check("提示语里说明密码不落盘", "不落盘" in page.out.toPlainText(), page.out.toPlainText()[-200:])
check("等密码时命令输入框被禁用", not page.cmd_input.isEnabled())

edit = page.pwd_input
QTest.keyClicks(edit, "ab12")
check("所有输入一律掩码（不留末位明文）", edit.text() == "****" and "2" not in edit.text(), edit.text())
check("掩码长度与密码长度一致", len(edit.text()) == len(edit.secret()), (edit.text(), edit.secret()))
QTest.keyClick(edit, Qt.Key_Backspace)
check("退格同步改掩码", edit.text() == "***" and edit.secret() == "ab1", (edit.text(), edit.secret()))
QTest.keyClicks(edit, "9")
check("继续输入仍全部掩码", edit.text() == "****" and "9" not in edit.text(), edit.text())

QTest.keyClick(edit, Qt.Key_Return)
check("回车后密码条收起", pump(lambda: not page.pwd_bar.isVisible()))
check("密码原文送给了会话", pump(lambda: page.session.passwords == ["ab19"]), page.session.passwords)
check("真的执行了 su", page.session.executed == ["su"], page.session.executed)
check("记录里没有明文密码", "ab19" not in page.out.toPlainText(), page.out.toPlainText()[-300:])
check("结束后恢复命令行输入", pump(lambda: page.cmd_input.isEnabled()))

page.session.executed.clear()
page.session.passwords.clear()
page.cmd_input.setText("sudo systemctl restart nginx")
page._run_from_input()
pump(lambda: page.pwd_bar.isVisible())
page._cancel_password()
check("取消后不发送密码", pump(lambda: page.session.passwords == [None]), page.session.passwords)
check("取消提示写在终端里", "已取消" in page.out.toPlainText())

# ------------------------------------------------------------------ 4. AI 代理
print("\n[4] AI 代理跳过交互式命令，不中断任务")


class AiSession(StubSession):
    def run(self, cmd, timeout=60, on_chunk=None, idle_timeout=None):
        self.executed.append(cmd)
        return 0, "\x1b[01;34mxxdata\x1b[0m\r\n", self.cwd


bridge = AgentBridge()
msgs = []
bridge.message.connect(lambda r, t: msgs.append((r, t)), Qt.DirectConnection)
ai = AgentWorker(AiSession(), None, "看看目录", bridge, max_rounds=3)
state, codes = ai._run_batch(["su"])
check("全部是交互命令时批次仍算通过", state == "ok", state)
check("全部是交互命令时记 127", codes == [127], codes)
check("给出跳过原因", any(r == "warn" and "跳过" in t for r, t in msgs), msgs)
check("没有真的执行 su", "su" not in ai.session.executed, ai.session.executed)

msgs.clear()
state, codes = ai._run_batch(["vim /etc/hosts", "ls"])
check("混合批次只跑非交互那条", ai.session.executed[-1] == "ls" and state == "ok",
      (ai.session.executed, state))

result_text = " ".join(t for r, t in msgs if r == "result")
check("结果里不再夹带 ANSI 转义", "\x1b" not in result_text, repr(result_text))
check("结果用「执行成功」这种白话措辞", "执行成功" in result_text, result_text[:80])

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS}")
    sys.stdout.flush()
    os._exit(1)
print("ALL PASS")
sys.stdout.flush()
os._exit(0)
