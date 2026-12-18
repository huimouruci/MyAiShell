"""远程桌面全屏自检：不提供勾选框，固定全屏 + 自动处理证书 + 仍能切换显示模式。

覆盖：
  * 面板上没有「全屏」「自动处理证书警告」勾选框，打开即全屏、即自动点证书
  * 「切换全屏」按钮在未打开时禁用、打开后可用，点一下按相反模式重开
  * 切换过程中的状态灯 / 提示 / 按钮禁用，失败时的兜底文案
  * WindowsSession.reopen_rdp 的调用序列：先关旧窗口、等 TCP 断开、再按新模式拉起
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QCheckBox

from myaishell import rdp as rdp_mod
from myaishell import windows_session as ws
from myaishell.rdp_panel import RdpPanel
from myaishell.theme import QSS

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f"  {extra}"))
    if not cond:
        FAILS.append(name)


def wait_until(app: QApplication, pred, timeout: float = 5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    app.processEvents()
    return pred()


# ---------------------------------------------------------------- 面板替身
class StubSession:
    """只实现面板用到的接口，不影响真实会话。"""

    def __init__(self, running: bool = False, fail: str = ""):
        self.running = running
        self.fail = fail
        self.calls: list[tuple[bool, bool]] = []
        self.rdp_fullscreen = True
        self.root = r"\\10.0.50.31\C$"
        self.cert_note = ""

    def rdp_running(self) -> bool:
        return self.running

    def info_text(self) -> str:
        return "Windows 8.1 / Server 2012 R2"

    def open_rdp(self, fullscreen=False, ignore_cert=True):
        self.calls.append((fullscreen, ignore_cert))
        return f"已打开 10.0.50.31:3389 的远程桌面（{'全屏' if fullscreen else '窗口模式'}）"

    def reopen_rdp(self, fullscreen, ignore_cert=True):
        self.calls.append((fullscreen, ignore_cert))
        if self.fail:
            raise ws.RdpError(self.fail)
        self.rdp_fullscreen = bool(fullscreen)
        self.running = True
        return f"已打开 10.0.50.31:3389 的远程桌面（{'全屏' if fullscreen else '窗口模式'}）"

    def close_rdp(self):
        self.running = False
        return "已关闭远程桌面"


def test_panel(app: QApplication) -> None:
    print("[1] 面板没有勾选框，打开即全屏 + 自动处理证书")
    sess = StubSession(running=False)
    panel = RdpPanel({"host": "10.0.50.31", "username": "administrator"}, lambda: sess)
    boxes = panel.findChildren(QCheckBox)
    check("面板上没有任何勾选框", boxes == [], [b.text() for b in boxes])
    check("旧的「全屏」开关已移除", not hasattr(panel, "chk_full"))
    check("旧的「自动处理证书警告」开关已移除", not hasattr(panel, "chk_clip"))
    check("未打开远程桌面时「切换全屏」不可点", not panel.btn_full.isEnabled())
    check("切换按钮提示说明 Ctrl+Alt+Break", "Ctrl+Alt+Break" in panel.btn_full.toolTip(),
          panel.btn_full.toolTip())
    check("面板提示里保留原来的空状态说明", "还没有打开过远程桌面" in panel.hint.text())

    panel.open_rdp()
    check("打开远程桌面固定传全屏 + 自动处理证书", sess.calls == [(True, True)], str(sess.calls))
    check("记录里写明全屏", "全屏" in panel.hint.text(), panel.hint.text()[-60:])

    print("[2] 打开后「切换全屏」可用")
    sess.running = True
    panel.refresh_state()
    check("远程桌面已打开时按钮可用", panel.btn_full.isEnabled())
    check("已打开时「打开远程桌面」禁用", not panel.btn_open.isEnabled())
    check("已打开时「关闭远程桌面」可用", panel.btn_close.isEnabled())

    print("[3] 点一下切到窗口模式")
    sess.rdp_fullscreen = True
    sess.calls.clear()
    panel.toggle_full()
    check("切换中三个按钮都禁用",
          not panel.btn_open.isEnabled() and not panel.btn_full.isEnabled()
          and not panel.btn_close.isEnabled())
    check("切换中状态灯提示切换", "正在切换" in panel.lamp.text(), panel.lamp.text())
    check("切换中记录写明目标模式", "窗口模式" in panel.hint.text(), panel.hint.text()[-80:])
    check("按相反模式重开（全屏 → 窗口），证书仍自动处理",
          wait_until(app, lambda: sess.calls == [(False, True)]), str(sess.calls))
    check("完成后记录显示新窗口", "窗口模式" in panel.hint.text(), panel.hint.text()[-80:])
    check("切换完成后按钮恢复可用", wait_until(app, lambda: panel.btn_full.isEnabled()))
    check("忙碌标记已复位", panel._busy is False)

    print("[4] 再点一下切回全屏")
    sess.calls.clear()
    panel.toggle_full()
    check("窗口 → 全屏", wait_until(app, lambda: sess.calls[-1] == (True, True)), str(sess.calls))
    check("记录回到全屏", wait_until(app, lambda: "全屏" in panel.hint.text().split("\n")[-1]),
          panel.hint.text()[-60:])

    print("[5] 切换失败时的兜底")
    bad = StubSession(running=True, fail="旧的远程桌面窗口还没断开")
    bad.rdp_fullscreen = False
    panel2 = RdpPanel({"host": "10.0.50.31"}, lambda: bad)
    panel2.toggle_full()
    check("失败原因写进连接记录",
          wait_until(app, lambda: "切换全屏失败" in panel2.hint.text()
                     and "还没断开" in panel2.hint.text()),
          panel2.hint.text()[-80:])
    check("失败后不假装切成功", panel2._rdp_full is True)
    check("失败后按钮恢复", wait_until(app, lambda: panel2.btn_full.isEnabled()))
    check("失败后忙碌标记复位", panel2._busy is False)

    print("[6] 没有会话时不报错")
    panel3 = RdpPanel({"host": "10.0.50.31"}, lambda: None)
    panel3.toggle_full()          # 不应抛异常
    check("无会话时点切换安全返回", panel3._busy is False)


# ---------------------------------------------------------------- 会话逻辑
class FakeRdp:
    """替身：记录 launch 参数，控制 is_connected 的时序。"""

    def __init__(self, disconnect_after: int = 2, launches: list | None = None):
        self.disconnect_after = disconnect_after
        self.connected = True
        self.polls = 0
        self.launches = launches if launches is not None else []
        self.closed = 0

    def is_connected(self, host, port=3389, pids=None):
        self.polls += 1
        if self.polls > self.disconnect_after:
            self.connected = False
        return self.connected

    def launch(self, host, port=3389, fullscreen=False, width=1280, height=800):
        self.launches.append({"host": host, "port": port, "fullscreen": fullscreen})
        self.connected = True
        return None

    def close_sessions(self, pids=None, host=""):
        self.closed += 1
        return 1

    def mstsc_pids(self):
        return set()

    def rdp_sessions(self, host="", pids=None):
        return []

    def store_credential(self, host, user, password):
        return 0, ""

    def forget_credential(self, host):
        pass

    def watch_prompts(self, *a, **k):
        return ""


def test_session() -> None:
    print("[7] reopen_rdp：先关旧窗口再按新模式拉起")
    fake = FakeRdp(disconnect_after=1)
    saved = {name: getattr(rdp_mod, name) for name in
             ("is_connected", "launch", "close_sessions", "mstsc_pids", "rdp_sessions",
              "store_credential", "forget_credential", "watch_prompts")}
    try:
        for name in saved:
            setattr(rdp_mod, name, getattr(fake, name))
        sess = ws.WindowsSession("10.0.50.31", "administrator", "bk100!!!", rdp_open=False)
        check("初始状态记为窗口模式", sess.rdp_fullscreen is False)

        fake.connected = False
        msg = sess.open_rdp(fullscreen=True, ignore_cert=False)
        check("open_rdp 全屏时传 /f 分支", fake.launches[-1]["fullscreen"] is True,
              str(fake.launches))
        check("open_rdp 记录当前是全屏", sess.rdp_fullscreen is True)
        check("打开提示写明全屏", "全屏" in msg, msg)

        fake.connected = True
        fake.polls = 0
        msg = sess.reopen_rdp(False, ignore_cert=False, wait=3.0)
        check("reopen 先关了旧窗口", fake.closed >= 1, str(fake.closed))
        check("reopen 再按窗口模式拉起", fake.launches[-1]["fullscreen"] is False,
              str(fake.launches))
        check("reopen 更新模式标记", sess.rdp_fullscreen is False)
        check("reopen 提示写明窗口模式", "窗口模式" in msg, msg)
        check("两次启动都用同一目标", len({l["host"] for l in fake.launches}) == 1,
              str(fake.launches))

        print("[8] 旧窗口一直不断开时给出明确错误")
        stuck = FakeRdp(disconnect_after=999)
        for name in saved:
            setattr(rdp_mod, name, getattr(stuck, name))
        sess2 = ws.WindowsSession("10.0.50.31", "administrator", "x", rdp_open=False)
        err = ""
        try:
            sess2.reopen_rdp(True, ignore_cert=False, wait=0.6)
        except ws.RdpError as exc:
            err = str(exc)
        check("抛 RdpError 而不是静默失败", bool(err), err)
        check("错误里给出可操作建议", "稍等" in err or "再点" in err, err)
        check("没有在未断开时强行二次拉起", all(l["fullscreen"] is False for l in stuck.launches)
              or not stuck.launches, str(stuck.launches))
    finally:
        for name, fn in saved.items():
            setattr(rdp_mod, name, fn)


def test_launch_args() -> None:
    print("[9] mstsc 参数：全屏走 /f，窗口走 /w /h")
    captured: list[list[str]] = []

    class FakePopen:
        def __init__(self, args, **kwargs):
            captured.append(list(args))
            self.args = args

        def poll(self):
            return 0

    orig_popen = rdp_mod.subprocess.Popen
    orig_exists = rdp_mod.os.path.exists
    rdp_mod.subprocess.Popen = FakePopen
    rdp_mod.os.path.exists = lambda p: True
    try:
        rdp_mod.launch("10.0.50.31", 3389, fullscreen=True)
        rdp_mod.launch("10.0.50.31", 3389, fullscreen=False)
    finally:
        rdp_mod.subprocess.Popen = orig_popen
        rdp_mod.os.path.exists = orig_exists

    full, win = captured[0], captured[1]
    check("全屏带 /f", "/f" in full, str(full))
    check("全屏不带 /w /h", not any(a.startswith("/w:") for a in full), str(full))
    check("窗口模式带 /w:1280 /h:800",
          "/w:1280" in win and "/h:800" in win, str(win))
    check("窗口模式不带 /f", "/f" not in win, str(win))
    check("两种模式都带目标与端口",
          all(f"/v:10.0.50.31:3389" in a for a in (full, win)), str(captured))


def main() -> int:
    app = QApplication([])
    app.setStyleSheet(QSS)
    test_panel(app)
    test_session()
    test_launch_args()
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("全部通过（0 失败）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
