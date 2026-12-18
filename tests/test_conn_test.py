"""「测试连接」判定自检：Windows 主机不该再报 SSH 握手失败。

覆盖：
  * 端口 3389 / 445 → 直接按 Windows 测端口，不碰 SSH
  * 配置里记过 windows → 端口填 22 也按 Windows 测
  * 3389 不通但 445 通 / 两个都不通时的报错文案
  * Linux 主机仍真连 SSH 验证账号密码，连完关会话
  * 认证失败直接抛出，不再探测
  * 端口 22 但其实是 Windows：SSH 失败后探测翻盘
  * 对话框「测试连接」端到端：成功变绿、失败变红、不出现 SSH 握手失败
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from myaishell import conn_test as ct
from myaishell.dialogs import ServerDialog
from myaishell.theme import DANGER, OK, QSS

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f"  {extra}"))
    if not cond:
        FAILS.append(name)


def wait_until(app: QApplication, pred, timeout: float = 6.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    app.processEvents()
    return pred()


class FakeStore:
    def __init__(self, record: dict | None = None):
        self.record = record or {}
        self.asked: list[str] = []

    def host_record(self, host):
        self.asked.append(host)
        return dict(self.record)

    def groups(self):
        return ["默认"]


class FakeSsh:
    """SSHSession 替身：可控制成功 / 失败 / 认证失败。"""

    calls: list[dict] = []
    mode = "ok"
    closed = 0

    def __init__(self, host, port, user, pwd, timeout=10.0, **kwargs):
        FakeSsh.calls.append({"host": host, "port": port, "user": user, "pwd": pwd})
        self.host, self.port = host, port

    def connect(self):
        if FakeSsh.mode == "auth":
            from myaishell.ssh_session import SSHError
            raise SSHError("认证失败：密码不对")
        if FakeSsh.mode == "down":
            from myaishell.ssh_session import SSHError
            raise SSHError("SSH 握手失败：No existing session")
        return f"Linux 5.4.0-150-generic · {self.host}"

    def close(self):
        FakeSsh.closed += 1


class FakeInfo:
    def __init__(self, system="linux", rdp_open=False, rdp_port=3389):
        self.system = system
        self.rdp_open = rdp_open
        self.rdp_port = rdp_port

    def describe(self):
        return "22 关闭 · 3389 关闭 · 445 关闭"

    def port_advice(self):
        return ""


def patch(**kw):
    saved = {k: getattr(ct, k) for k in kw}
    for k, v in kw.items():
        setattr(ct, k, v)
    return saved


def restore(saved):
    for k, v in saved.items():
        setattr(ct, k, v)


def test_windows_by_port() -> None:
    print("[1] 端口 3389：按 Windows 测，不碰 SSH")
    opened: list[tuple[str, int]] = []

    def fake_tcp(host, port, timeout=1.2):
        opened.append((host, port))
        return port in (3389, 445)

    FakeSsh.calls.clear()
    saved = patch(tcp_open=fake_tcp, SSHSession=FakeSsh)
    try:
        text, system = ct.test_target("10.0.50.31", 3389, "administrator", "bk100!!!")
    finally:
        restore(saved)
    check("判定为 windows", system == "windows", system)
    check("没走 SSH", not FakeSsh.calls, str(FakeSsh.calls))
    check("测了 3389 和 445", (("10.0.50.31", 3389) in opened and ("10.0.50.31", 445) in opened),
          str(opened))
    check("文案说明端口可访问", "3389" in text and "可访问" in text, text)
    check("文案说明密码由远程桌面验证", "远程桌面窗口验证" in text, text)
    check("文案不提 SSH", "SSH" not in text, text)

    print("[2] 端口 445 也按 Windows 处理，RDP 端口回落到 3389")
    opened.clear()
    saved = patch(tcp_open=fake_tcp, SSHSession=FakeSsh)
    try:
        text, system = ct.test_target("10.0.50.31", 445, "administrator", "x")
    finally:
        restore(saved)
    check("判成 windows", system == "windows", system)
    check("测的仍是 3389", ("10.0.50.31", 3389) in opened, str(opened))


def test_windows_cached() -> None:
    print("[3] 记录里是 windows：端口填 22 也按 Windows 测")
    store = FakeStore({"system": "windows", "rdp_port": 3389})
    opened: list[int] = []

    def fake_tcp(host, port, timeout=1.2):
        opened.append(port)
        return port == 3389

    FakeSsh.calls.clear()
    saved = patch(tcp_open=fake_tcp, SSHSession=FakeSsh)
    try:
        text, system = ct.test_target("10.0.50.31", 22, "administrator", "x", store)
    finally:
        restore(saved)
    check("读到了记录", store.asked == ["10.0.50.31"], str(store.asked))
    check("判定为 windows", system == "windows", system)
    check("没去试 SSH", not FakeSsh.calls, str(FakeSsh.calls))
    check("文案说明 445 未开放的影响", "445" in text, text)


def test_windows_errors() -> None:
    print("[4] 端口全不通 / 只有 445 通时的错误文案")
    saved = patch(tcp_open=lambda h, p, timeout=1.2: p == 445, SSHSession=FakeSsh)
    try:
        err = ""
        try:
            ct.test_target("10.0.50.31", 3389, "administrator", "x")
        except ConnectionError as exc:
            err = str(exc)
    finally:
        restore(saved)
    check("只有 445 通时报错而不是假成功", bool(err), err)
    check("错误里指出可能没开远程桌面", "远程连接" in err or "没开远程桌面" in err, err)

    saved = patch(tcp_open=lambda h, p, timeout=1.2: False, SSHSession=FakeSsh)
    try:
        err2 = ""
        try:
            ct.test_target("10.0.50.31", 3389, "administrator", "x")
        except ConnectionError as exc:
            err2 = str(exc)
    finally:
        restore(saved)
    check("全不通时给出 3389/445 与防火墙", "3389" in err2 and "445" in err2, err2)


def test_linux() -> None:
    print("[5] Linux：真连 SSH 验证密码，连完关会话")
    FakeSsh.mode, FakeSsh.closed = "ok", 0
    FakeSsh.calls.clear()
    saved = patch(tcp_open=lambda h, p, timeout=1.2: True, SSHSession=FakeSsh)
    try:
        text, system = ct.test_target("10.0.50.31", 22, "root", "pwd")
    finally:
        restore(saved)
    check("判定为 linux", system == "linux", system)
    check("走了 SSH 且端口是 22", FakeSsh.calls and FakeSsh.calls[0]["port"] == 22,
          str(FakeSsh.calls))
    check("返回值里带主机与端口", "10.0.50.31:22" in text, text)
    check("测试完关掉了会话", FakeSsh.closed == 1, str(FakeSsh.closed))

    print("[6] 认证失败：直接抛出，不探测")
    FakeSsh.mode = "auth"
    probed: list[str] = []
    saved = patch(tcp_open=lambda h, p, timeout=1.2: True, SSHSession=FakeSsh,
                  probe=lambda host, port, **k: probed.append(host) or FakeInfo())
    try:
        err = ""
        try:
            ct.test_target("10.0.50.31", 22, "root", "bad")
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
    finally:
        restore(saved)
    check("密码错如实报出", "认证失败" in err, err)
    check("没有多此一举去探测", not probed, str(probed))

    print("[7] SSH 不通但探测发现是 Windows：翻盘成功")
    FakeSsh.mode = "down"
    saved = patch(
        tcp_open=lambda h, p, timeout=1.2: p == 3389,
        SSHSession=FakeSsh,
        probe=lambda host, port, **k: FakeInfo(system="windows", rdp_open=True),
    )
    try:
        text, system = ct.test_target("10.0.50.31", 22, "administrator", "x")
    finally:
        restore(saved)
    check("探测后按 windows 返回", system == "windows", system)


def test_inputs() -> None:
    print("[8] 输入兜底")
    err = ""
    try:
        ct.test_target("   ", 22, "root", "x")
    except ConnectionError as exc:
        err = str(exc)
    check("空地址给人话提示", "地址为空" in err, err)

    print("[9] 端口写成文字：当 22 处理而不是崩")
    FakeSsh.mode, FakeSsh.calls = "ok", []
    saved = patch(tcp_open=lambda h, p, timeout=1.2: True, SSHSession=FakeSsh)
    try:
        _text, system = ct.test_target("10.0.50.31", "abc", "root", "x")
    finally:
        restore(saved)
    check("非法端口退回 22", system == "linux" and FakeSsh.calls[0]["port"] == 22,
          str(FakeSsh.calls))


def test_dialog(app: QApplication) -> None:
    print("[10] 对话框「测试连接」端到端")
    saved = patch(tcp_open=lambda h, p, timeout=1.2: p in (3389, 445), SSHSession=FakeSsh)
    try:
        dlg = ServerDialog(None, {"name": "SVN", "host": "10.0.50.31", "port": 3389,
                                  "username": "administrator", "password": "bk100!!!"},
                           ["机房"], FakeStore())
        dlg._test()
        ok = wait_until(app, lambda: dlg.hint.text().startswith("连接成功"))
        check("Windows 主机测试连接成功", ok, dlg.hint.text())
        check("提示里没有 SSH 握手失败", "SSH 握手" not in dlg.hint.text(), dlg.hint.text())
        check("提示说明远程桌面端口", "3389" in dlg.hint.text(), dlg.hint.text())
        check("成功后提示是绿色", OK in dlg.hint.styleSheet(), dlg.hint.styleSheet())
        dlg.close()
    finally:
        restore(saved)

    print("[11] 对话框里密码错：报错文案原样显示")
    FakeSsh.mode = "ok"
    saved = patch(tcp_open=lambda h, p, timeout=1.2: False, SSHSession=FakeSsh)
    try:
        dlg2 = ServerDialog(None, {"name": "Linux", "host": "10.0.50.31", "port": 3389,
                                   "username": "root", "password": "x"}, ["默认"], FakeStore())
        dlg2._test()
        bad = wait_until(app, lambda: dlg2.hint.text().startswith("连接失败"))
        check("全端口不通时报失败", bad, dlg2.hint.text())
        check("失败文案可读且带端口", "3389" in dlg2.hint.text(), dlg2.hint.text())
        check("失败提示是红色", DANGER in dlg2.hint.styleSheet(), dlg2.hint.styleSheet())
        dlg2.close()
    finally:
        restore(saved)


def test_live() -> None:
    """真机：直接打真实网络，验证「测试连接」对 Windows 不再报 SSH 握手失败。"""
    host = os.environ.get("MYSHELL_WIN_HOST", "10.0.50.31")
    user = os.environ.get("MYSHELL_WIN_USER", "administrator")
    pwd = os.environ.get("MYSHELL_WIN_PASS", "bk100!!!")

    print(f"[12] 真机 {host}：端口 3389")
    text, system = ct.test_target(host, 3389, user, pwd)
    check("判成 windows", system == "windows", system)
    check("文案里没有 SSH 握手失败", "SSH 握手" not in text, text)
    check("说明远程桌面端口可访问", "3389" in text, text)
    print("      " + text)

    print(f"[13] 真机 {host}：端口故意填 22（SSH 不通 → 探测翻盘）")
    text2, system2 = ct.test_target(host, 22, user, pwd)
    check("SSH 不通也能判成 windows", system2 == "windows", system2)
    check("同样不报 SSH 握手失败", "SSH 握手" not in text2, text2)
    print("      " + text2)


def main() -> int:
    app = QApplication([])
    app.setStyleSheet(QSS)
    test_windows_by_port()
    test_windows_cached()
    test_windows_errors()
    test_linux()
    test_inputs()
    test_dialog(app)
    if "--live" in sys.argv:
        test_live()
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("全部通过（0 失败）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
