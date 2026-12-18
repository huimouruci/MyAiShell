"""离线自检：不依赖真实服务器，验证解析、风险分级与 AI 代理循环。

运行： .venv\\Scripts\\python.exe tests\\selftest.py
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from myaishell.ai_engine import AgentBridge, AgentWorker, classify, extract_json, is_dangerous, is_read_only
from myaishell import theme
from myaishell.ansi import AnsiRenderer, strip_ansi
from myaishell.config_store import ConfigStore
from myaishell.ssh_session import SSHSession

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {extra}")
        FAILS.append(name)


# --------------------------------------------------------------------- 风险分级
def test_classify() -> None:
    print("[1] 命令风险分级")
    readonly = [
        "df -h",
        "ls -al /var/log",
        "cat /etc/os-release",
        "ps -ef | grep java",
        "systemctl status nginx",
        "journalctl -u nginx -n 100 --no-pager",
        "du -sh /* 2>/dev/null",
        "free -m && uptime",
        "docker ps -a",
        "curl -s http://127.0.0.1:8080/health",
        "tail -n 200 /var/log/messages",
        "grep -rn 'error' /var/log/nginx/",
        "cd /opt && ls",
        "find / -name '*.log' -size +100M 2>/dev/null | head",
        "netstat -tunlp",
        "yum list installed | grep java",
    ]
    write = [
        "rm -rf /data/tmp",
        "mkdir -p /opt/app/logs",
        "mv /etc/hosts /etc/hosts.bak",
        "echo 'x' > /tmp/a.txt",
        "echo 'x' >> /etc/profile",
        "sed -i 's/a/b/' /etc/nginx/nginx.conf",
        "systemctl restart nginx",
        "chmod 755 /opt/start.sh",
        "tar -xzf app.tar.gz",
        "cp -r /a /b",
        "rm -rf /",
        "dd if=/dev/zero of=/dev/sda",
        "kill -9 1234",
        "apt-get install -y htop",
        "cat /etc/passwd > /tmp/p.txt",
    ]
    for c in readonly:
        check(f"只读: {c}", is_read_only(c))
    for c in write:
        need, why = classify(c)
        check(f"需确认: {c} -> {why}", need)


def test_json() -> None:
    print("[2] 模型输出 JSON 解析")
    samples = [
        ('{"commands":["df -h"],"done":false}', ["df -h"]),
        ('```json\n{"commands": ["ls /"], "done": false}\n```', ["ls /"]),
        ('好的，我的思路如下：\n{"thought":"看磁盘","commands":["df -h","free -m"],"risk":"read","done":false,"reply":"执行"}',
         ["df -h", "free -m"]),
        ('{"thought":"含括号的字符串 } 测试","commands":[],"done":true,"reply":"已完成"}', []),
    ]
    for text, expect in samples:
        plan = extract_json(text)
        check(f"解析 commands={plan.get('commands')}", plan.get("commands") == expect)
    check("非法输出返回空", extract_json("我不知道") == {})


# --------------------------------------------------------------------- SSH 协议
class FakeChan:
    """按客户端发送的 marker 动态回放输出，用于验证 SSHSession.run 的解析逻辑。"""

    def __init__(self, outputs: list[str]):
        self.outputs = list(outputs)
        self.buf: list[bytes] = []
        self.closed = False
        self.token = ""
        self.user = "root"

    def send(self, data) -> None:
        text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
        m = re.search(r'echo "NS_END_(\w+):', text)
        if m:
            self.token = m.group(1)
            out = self.outputs.pop(0) if self.outputs else ""
            payload = out + f'NS_END_{self.token}:0:{self.user}:/root/work\n'
            # 分两片返回，验证跨包拼接；切点必须落在输出里，否则标记会被劈开、
            # 后半截残留到下一次命令的输出前面
            if out:
                half = max(1, len(out) // 2)
                self.buf += [payload[:half].encode(), payload[half:].encode()]
            else:
                self.buf.append(payload.encode())

    def settimeout(self, _seconds) -> None:
        pass

    def recv(self, _n) -> bytes:
        if self.buf:
            return self.buf.pop(0)
        raise socket.timeout()


class FakeSession(SSHSession):
    def __init__(self, outputs):
        super().__init__("127.0.0.1", 22, "root", "x")
        self.chan = FakeChan(outputs)
        self.client = object()

    @property
    def alive(self) -> bool:
        return True

    def _drain(self, seconds: float = 0.2) -> str:
        return ""


def test_shell_parse() -> None:
    print("[3] 命令输出解析（持久 shell + marker）")
    sess = FakeSession(["total 12\ndrwxr-xr-x 2 root root 4096 a\n", "", "hello\nworld\n"])
    code, out, cwd = sess.run("ls -l")
    check(f"退出码 {code}", code == 0)
    check(f"输出切片正确 {out!r}", out == "total 12\ndrwxr-xr-x 2 root root 4096 a")
    check(f"目录更新 {cwd}", cwd == "/root/work" and sess.cwd == "/root/work")
    code2, out2, _ = sess.run("cd /tmp")
    check("空输出不报错", code2 == 0 and out2 == "")
    code3, out3, _ = sess.run("printf 'hello\\nworld\\n'")
    check(f"多行输出 {out3!r}", out3 == "hello\nworld")


# --------------------------------------------------------------------- AI 代理
class StubClient:
    def __init__(self, plans: list[str]):
        self.plans = list(plans)
        self.calls = 0

    def chat(self, messages, temperature=0.2, max_tokens=1024):
        self.calls += 1
        return self.plans.pop(0) if self.plans else '{"commands":[],"done":true,"reply":"结束"}'


class StubSession:
    def __init__(self):
        self.executed = []
        self.cwd = "/root"
        self.host = "10.0.0.1"
        self.username = "root"
        self.env_info = "Linux 5.10\nnode1\nroot"

    def run(self, cmd, timeout=60, on_chunk=None):
        self.executed.append(cmd)
        if on_chunk:
            on_chunk(f"[out of {cmd}]\n")
        return 0, f"ok:{cmd}", "/root"


def test_agent() -> None:
    print("[4] AI 代理循环（只读自动执行 / 写操作需确认）")
    app = QApplication.instance() or QApplication([])
    session = StubSession()
    plans = [
        json.dumps({"thought": "先看磁盘", "commands": ["df -h"], "risk": "read", "done": False, "reply": "查磁盘"}),
        json.dumps({"thought": "清理日志", "commands": ["rm -f /var/log/app.log"], "risk": "write", "done": False,
                    "reply": "删除旧日志"}),
        json.dumps({"thought": "完成了", "commands": [], "risk": "read", "done": True, "reply": "已清理完成"}),
    ]
    bridge = AgentBridge()
    approvals, finished, msgs = [], [], []
    bridge.need_approval.connect(lambda cmds, reason: (approvals.append(cmds), worker.approve(True)), Qt.DirectConnection)
    bridge.finished.connect(lambda s: finished.append(s), Qt.DirectConnection)
    bridge.message.connect(lambda r, t: msgs.append((r, t)), Qt.DirectConnection)

    worker = AgentWorker(session, StubClient(plans), "清理磁盘日志", bridge, max_rounds=5)
    worker.run()

    check(f"只读命令直接执行 {session.executed}", session.executed[0] == "df -h")
    check("写命令经过确认", approvals == [["rm -f /var/log/app.log"]])
    check(f"写命令确认后执行 {session.executed}", session.executed == ["df -h", "rm -f /var/log/app.log"])
    check(f"最终说明 {finished}", finished and "已清理完成" in finished[0])

    # 拒绝写命令时应中止
    session2 = StubSession()
    plans2 = [json.dumps({"commands": ["mkdir /data/new"], "done": False, "reply": "建目录"})]
    bridge2 = AgentBridge()
    denied = []
    bridge2.need_approval.connect(lambda cmds, reason: (denied.append(cmds), worker2.approve(False)), Qt.DirectConnection)
    worker2 = AgentWorker(session2, StubClient(plans2), "建个目录", bridge2)
    worker2.run()
    check("拒绝后不执行", session2.executed == [] and denied == [["mkdir /data/new"]])


# --------------------------------------------------------------------- 其它
def test_ansi() -> None:
    print("[5] ANSI 着色渲染")
    r = AnsiRenderer()
    html = r.html("\x1b[32mOK\x1b[0m plain \x1b[1;31merr\x1b[0m")
    check("绿色 span", f"color:{theme.ansi_fg()[32]}" in html)
    check("红色加粗", theme.ansi_fg()[31] in html and "font-weight:600" in html)
    check("纯文本保留", "plain" in html and "<br/>" not in html)
    check("strip 干净", strip_ansi("\x1b[1;31mx\x1b[0m\r\n") == "x\n")


def test_config() -> None:
    print("[6] 配置读写")
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "servers.json"
        store = ConfigStore(p)
        rec = store.upsert({"name": "测试机", "group": "机房", "host": "10.0.0.9", "port": 22,
                            "username": "root", "password": "", "remember": True})
        store.save_password(rec["id"], "p@ss", True)
        store2 = ConfigStore(p)
        got = store2.get(rec["id"])
        check("落盘后可读", got and got["host"] == "10.0.0.9")
        check("记住密码", got and got["password"] == "p@ss")
        # 模拟手动编辑文件
        data = json.loads(p.read_text(encoding="utf-8"))
        data["servers"][0]["host"] = "10.0.0.99"
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.utime(p, (0, 0))
        changed = store2.reload_if_changed()
        check("外部修改自动重载", changed and store2.get(rec["id"])["host"] == "10.0.0.99")


def main() -> int:
    test_classify()
    test_json()
    test_shell_parse()
    test_agent()
    test_ansi()
    test_config()
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：" + ", ".join(FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
