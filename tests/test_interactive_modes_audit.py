"""交互模式（vim / top / telnet 等）专项离线审计测试。

运行：
    .venv/Scripts/python.exe -u tests/test_interactive_modes_audit.py

设计约束：
  * 不连真实网络、不启动真实 vim / top 进程；全部用 mock channel / mock pty。
  * 设置 QT_QPA_PLATFORM=offscreen、MYSHELL_HOME 指向临时目录，纯离线可跑。
  * 每个场景独立打印 [PASS] / [FAIL]，FAIL 时给出具体断言与源码定位。

被测源码（只读）：
  myaishell/cmd_guard.py / ui_session.py / ssh_session.py / term_emulator.py
"""
from __future__ import annotations

import os
import re
import socket
import sys
import tempfile
import time

# --- 必须在导入 myaishell 之前设置，避免触碰用户真实配置 / 真实显示 -------------
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["MYSHELL_HOME"] = tempfile.mkdtemp(prefix="myshell_interactive_audit_")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import pyte  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402

from myaishell.cmd_guard import interactive_kind  # noqa: E402
from myaishell.ssh_session import (  # noqa: E402
    SSHSession,
    _ansi_safe_cut,
    _marker_result_re,
)
from myaishell.term_emulator import TermScreen  # noqa: E402
from myaishell.ui_session import SessionPage, _EMU_KINDS  # noqa: E402

MARK = "NS_END_AUDIT:"


# ================================================================== 测试辅助
class MockChannel:
    """脚本化 channel：recv 依次吐出 inbox；无数据时抛 socket.timeout（被 _recv 当超时）。

    send 记录到 self.sent；可通过 on_send 回调在收到特定命令时动态入队数据
    （用于模拟「命令发出后 vim 输出」「结束标记回显后 marker 结果返回」）。
    """

    def __init__(self, chunks=None, on_send=None):
        self.inbox = list(chunks or [])
        self.sent: list[str] = []
        self.on_send = on_send
        self.closed = False

    def settimeout(self, _t):
        pass

    def send(self, text: str):
        self.sent.append(text)
        if self.on_send is not None:
            self.on_send(text, self)

    def recv(self, _n=65536):
        if self.inbox:
            return self.inbox.pop(0).encode("utf-8")
        time.sleep(0.001)          # 避免空转打满 CPU
        raise socket.timeout()


class _FakeTransport:
    def is_active(self) -> bool:
        return True


class _FakeClient:
    def get_transport(self):
        return _FakeTransport()


def _session(ch: MockChannel, alive: bool = True) -> SSHSession:
    s = SSHSession("audit-host", 22, "audit-user", "pw")
    s.chan = ch
    if alive:
        s.client = _FakeClient()
    return s


class _Ev:
    """最小 Qt KeyEvent 替身：_term_key_sequence 只用到 key()/modifiers()/text()。"""

    def __init__(self, key, text="", mods=Qt.KeyboardModifier.NoModifier):
        self._k, self._t, self._m = key, text, mods

    def key(self):
        return self._k

    def text(self):
        return self._t

    def modifiers(self):
        return self._m


_CSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ESC1 = re.compile(r"\x1b[ -~]")


def _has_partial_ansi(prefix: str) -> bool:
    """前缀里是否残留未闭合的 ANSI（CSI / OSC / 单个 ESC）。"""
    t = _CSI.sub("", prefix)
    t = _OSC.sub("", t)
    t = _ESC1.sub("", t)
    return "\x1b" in t


def _row_text(screen, y: int) -> str:
    return "".join(screen.buffer[y][x].data for x in range(screen.columns)).rstrip()


# ================================================================== 审计用例
def t01_command_kind():
    """交互类型判定 + _EMU_KINDS 归类：全屏原地刷新型才用模拟器。"""
    expected = [
        ("vim /etc/nginx/conf.d/default.conf", "editor"),
        ("vi foo.txt", "editor"),
        ("nvim foo.txt", "editor"),
        ("nano foo.txt", "editor"),
        ("emacs foo.txt", "editor"),
        ("top", "monitor"),
        ("htop", "monitor"),
        ("btop", "monitor"),
        ("less app.log", "pager"),
        ("more app.log", "pager"),
        ("telnet 10.0.0.1", "remote"),
        ("mysql -u root", "db"),
        ("python", "repl"),
    ]
    got = {}
    for cmd, exp in expected:
        actual = interactive_kind(cmd)
        got[cmd] = actual
        assert actual == exp, f"{cmd!r}: 期望 {exp!r}，实际 {actual!r}"
    assert _EMU_KINDS == {"editor", "pager", "monitor"}, f"_EMU_KINDS={_EMU_KINDS}"
    for kind in ("editor", "pager", "monitor"):
        assert kind in _EMU_KINDS, f"全屏类型 {kind} 未纳入模拟器"
    for kind in ("db", "repl", "remote"):
        assert kind not in _EMU_KINDS, f"行式类型 {kind} 不应走模拟器"
    return (f"13 条命令类型全部正确；_EMU_KINDS={sorted(_EMU_KINDS)}；"
            "vim/top/less→模拟器，mysql/python/telnet(remote)→日志视图")


def t02_ansi_safe_cut():
    """ANSI 分片完整性：任意字节边界切分都不得切出半截序列。"""
    seqs = [
        "\x1b[?1049h", "\x1b[?25l", "\x1b[01;34m", "\x1b[1A",
        "\x1b[?1049l", "\x1b]0;my title\x07", "\x1b]0;t\x1b\\", "\x1b7",
    ]
    checked = 0
    for seq in seqs:
        buf = seq + "TAIL"
        for cut in range(len(buf) + 1):
            safe = _ansi_safe_cut(buf, cut)
            assert 0 <= safe <= len(buf), f"切点越界: buf={buf!r} cut={cut} safe={safe}"
            assert not _has_partial_ansi(buf[:safe]), (
                f"切出半截 ANSI: buf={buf!r} cut={cut} safe={safe} prefix={buf[:safe]!r}")
            checked += 1
    return f"8 类转义序列 × 全部边界，共 {checked} 个切点均未切出半截序列"


def t03_marker_result():
    """结束标记解析：容忍 marker 与退出码之间的 CSI/OSC，正确解析 code/user/cwd。"""
    pat = _marker_result_re(MARK)
    for tail in ("0:root:/root", "\x1b[?25h0:root:/root",
                 "\x1b[?25h\x1b[0K0:root:/root", "\x1b]0;title\x070:root:/root"):
        m = pat.search("noise " + MARK + tail)
        assert m is not None, f"正则未容忍插入序列: {tail!r}"
        assert m.group(1) == "0", f"退出码首字符解析错误: {tail!r}"
    s = _session(MockChannel())
    checks = [
        (MARK + "0:root:/root\n", 0, "/root", "root"),
        ("out\x1b[?25h" + MARK + "0:root:/root\n", 0, "/root", "root"),
        ("out " + MARK + "-1:alice:/home/alice\n", -1, "/home/alice", "alice"),
    ]
    for buf, code, cwd, user in checks:
        _out, got_code, got_cwd = s._cut_marker(buf, MARK, None, 0)
        assert (got_code, got_cwd, s.user) == (code, cwd, user), (
            f"解析错误: buf={buf!r} -> {(got_code, got_cwd, s.user)}")
    return "正则容忍 4 类插入序列；_cut_marker 正确解析退出码/用户/目录"


def t04_no_false_finish_on_external_cmd():
    """vim 执行外部命令：1049l 后立刻 1049h，不应误判程序退出而发 Ctrl+C + marker。"""
    ch = MockChannel([
        "\x1b[?1049h\x1b[?25lBODY-BEFORE-EXTERNAL-CMD",
        "\x1b[?1049lEXTERNAL-CMD-OUTPUT\x1b[?1049hBODY-AFTER",
    ])
    s = _session(ch, alive=False)
    s._collect_interactive(MARK, 0.3, lambda _d: None)
    ctrlc = [x for x in ch.sent if "\x03" in x]
    markers = [x for x in ch.sent if x.startswith("echo ")]
    assert not ctrlc, (
        "误发 Ctrl+C，会打断 vim 的外部命令 / 破坏会话。"
        "可疑源码：myaishell/ssh_session.py:684-688（见到任意 1049l 即 set _finish_evt，"
        "未检查其后紧跟 1049h 的重入），实际发送="
        f"{[repr(x[:40]) for x in ch.sent]}")
    assert not markers, (
        "误发结束标记，会让仍在运行的 vim 收到 echo 文本。"
        "可疑源码：myaishell/ssh_session.py:645-651 / 684-688，"
        f"实际发送={[repr(x[:40]) for x in ch.sent]}")
    return "vim 外部命令切换交替屏幕未被误判为退出"


def t05_lock_released_after_normal_quit():
    """:q 正常退出 → 真 marker 回来 → run_interactive 返回且 _lock 释放，可继续 run()。"""
    body = "vim /etc/nginx/conf.d/default.conf\n"

    def on_send(text, chan):
        if text == body:
            # 命令发出后，vim 进入全屏，随后用户 :q 退出（1049l）
            chan.inbox.append("\x1b[?1049h\x1b[?25lline1\x1b[2;1H1,1  Top")
            chan.inbox.append("\x1b[?1049l")
        elif text.startswith("echo "):
            # _send_marker 的 echo 回显后，补回真结果行
            marker = text.split('"')[1].split("$")[0]
            chan.inbox.append(marker + "0:root:/root\n")

    ch = MockChannel(on_send=on_send)
    s = _session(ch)
    s.finish_wait = 0.3
    code, _out, cwd = s.run_interactive(body.rstrip("\n"), timeout=2.0,
                                        on_chunk=lambda _d: None)
    assert code == 0, f"正常退出应返回码 0，实际 {code}"
    assert cwd == "/root", f"cwd 应为 /root，实际 {cwd!r}"
    assert s.busy is False, "退出后 busy 仍为 True（_lock 未释放）"
    assert s._lock.acquire(blocking=False), "退出后 _lock 仍被占用"
    s._lock.release()
    return "返回码 0、cwd 正确、busy=False、_lock 已释放，可继续执行后续命令"


def t06_finish_failure_is_bounded():
    """marker 一直不回：应最多重试有限次并快速 _recover，而不是干等总超时。"""
    ch = MockChannel(["\x1b[?1049hBODY", "\x1b[?1049l"])  # 之后再无 marker
    s = _session(ch, alive=False)
    s.finish_wait = 0.03
    counter = {"marker": 0, "recover": 0}
    orig = s._send_marker

    def counted_marker(m, interrupt=True):
        counter["marker"] += 1
        return orig(m, interrupt=interrupt)

    s._send_marker = counted_marker
    s._recover = lambda: (counter.__setitem__("recover", counter["recover"] + 1), True)[1]

    t0 = time.time()
    _out, _code, _cwd, timed_out = s._collect_interactive(MARK, 3.0, lambda _d: None)
    elapsed = time.time() - t0

    assert counter["marker"] <= 3, f"marker 重发超过 3 次: {counter['marker']}"
    assert timed_out is True, "marker 不回时应标记 timed_out"
    assert counter["recover"] >= 1, (
        "收尾失败应主动调用 _recover() 复位会话并放锁，实际一次都没调用。"
        "可疑源码：myaishell/ssh_session.py:696-707 —— "
        "finish_deadline 到期后仅置 finishing=False，未重新 set _finish_evt，"
        "导致「3 次重试后 _recover」分支不可达，锁一直持有到 1800s 总超时。")
    assert elapsed < 1.0, (
        f"收尾失败应在约 3*finish_wait 内复位，实际耗时 {elapsed:.2f}s（总超时 3.0s）。"
        "可疑源码：myaishell/ssh_session.py:696-707（重试未重新武装）")
    return f"重试 {counter['marker']} 次、复位 {counter['recover']} 次、耗时 {elapsed:.2f}s"


def t07_lock_released_after_timeout():
    """总超时兜底：即便收尾失败，超时后 run_interactive 也必须释放 _lock。"""
    body = "vim stuck\n"

    def on_send(text, chan):
        if text == body:
            chan.inbox.append("\x1b[?1049hBODY")
            chan.inbox.append("\x1b[?1049l")
        # 故意永不回 marker

    ch = MockChannel(on_send=on_send)
    s = _session(ch)
    s.finish_wait = 0.02
    s._recover = lambda: True
    t0 = time.time()
    s.run_interactive(body.rstrip("\n"), timeout=0.5, on_chunk=lambda _d: None)
    elapsed = time.time() - t0
    assert elapsed < 2.0, f"超时收尾耗时过长: {elapsed:.2f}s"
    assert s.busy is False, "超时后 busy 仍为 True，_lock 未释放"
    assert s._lock.acquire(blocking=False), "超时后 _lock 仍被占用"
    s._lock.release()
    return f"总超时 0.5s 后正常返回（耗时 {elapsed:.2f}s），_lock 已释放"


def t08_terminal_emulator_state():
    """终端模拟器：完整帧直喂时 in_alt 正确翻转、状态行落在最后一行。"""
    screen = TermScreen(80, 24)
    stream = pyte.Stream(screen)
    stream.feed("\x1b[?1049h\x1b[?25l\x1b[2J\x1b[H")
    assert screen.in_alt is True, "进入 1049h 后 in_alt 应为 True"
    stream.feed("first line\x1b[2;1Hsecond line"
                "\x1b[24;1H1,1            Top\x1b[1;1H")
    bottom = _row_text(screen, 23)
    assert "1,1" in bottom and "Top" in bottom, (
        f"pyte 应把状态行放到最后一行，实际最后一行为 {bottom!r}")
    stream.feed("\x1b[?25h\x1b[?1049l")
    assert screen.in_alt is False, "退出 1049l 后 in_alt 应为 False"
    return "in_alt True→False 正确；状态行位于第 24 行（buffer[23]）"


def t09_status_line_after_chunked_feed():
    """端到端：经 _collect_interactive 分片喂给模拟器后，状态行仍应出现在最后一行。"""
    # 一帧典型 vim 画面：状态行位于结尾的 24 字符内（光标定位 + 文本 + 归位）
    frame = ("\x1b[?1049h\x1b[?25l\x1b[2J\x1b[H"
             "line one\x1b[2;1Hline two\x1b[3;1Hline three"
             "\x1b[24;1H1,1            Top\x1b[1;1H")
    chunks = [frame[:20], frame[20:60], frame[60:]]
    ch = MockChannel(chunks)
    s = _session(ch, alive=False)
    segments: list[str] = []
    s._collect_interactive(MARK, 0.3, segments.append)
    joined = "".join(segments)
    screen = TermScreen(80, 24)
    pyte.Stream(screen).feed(joined)
    bottom = _row_text(screen, 23)
    assert "Top" in joined, (
        "整帧状态行被 _collect_interactive 的 24 字符尾巴吞掉，从未发给 UI。"
        "可疑源码：myaishell/ssh_session.py:665-668 —— "
        "safe = _ansi_safe_cut(buf, max(0, len(buf)-24), emitted) 固定留 24 字符，"
        "正好覆盖 vim 帧尾的 \\x1b[24;1H + 状态行文本；空闲时永不 flush，"
        "导致状态行缺失/错位、按 i 后看不到 -- INSERT --。"
        f"实际下发的尾部={joined[-40:]!r}")
    assert "Top" in bottom, (
        f"模拟器最后一行应含状态行，实际 {bottom!r}；"
        "这与用户报告的「状态行出现在屏幕中间而非底部」一致")
    return "分片后状态行仍正确落在最后一行"


def t12_insert_mode_status_render():
    """用户报告复核：按 i 后 vim 画 -- INSERT --，分片喂入应出现在模拟器状态行。"""
    frame = ("\x1b[?1049h\x1b[?25l\x1b[2J\x1b[H"
             "normal text\x1b[2;1H1,1            Top"
             "\x1b[24;1H-- INSERT --")
    ch = MockChannel([frame[:24], frame[24:]])
    s = _session(ch, alive=False)
    segments: list[str] = []
    s._collect_interactive(MARK, 0.25, segments.append)
    screen = TermScreen(80, 24)
    pyte.Stream(screen).feed("".join(segments))
    bottom = _row_text(screen, 23)
    assert "-- INSERT --" in bottom, (
        f"按 i 后状态行应显示 -- INSERT --，实际最后一行为 {bottom!r}")
    return "按 i 后的 -- INSERT -- 正确渲染在最后一行"


def t10_key_sequence_translation():
    """键盘序列翻译：i / Esc / 方向键 / Ctrl+C 必须以原始字节送达 vim。"""
    cases = [
        ("i", _Ev(Qt.Key_I, "i"), "i"),
        ("Esc", _Ev(Qt.Key_Escape), "\x1b"),
        ("Up", _Ev(Qt.Key_Up), "\x1b[A"),
        ("Down", _Ev(Qt.Key_Down), "\x1b[B"),
        ("Left", _Ev(Qt.Key_Left), "\x1b[D"),
        ("Right", _Ev(Qt.Key_Right), "\x1b[C"),
        ("Ctrl+C", _Ev(Qt.Key_C, "", Qt.KeyboardModifier.ControlModifier), "\x03"),
        ("Ctrl+D", _Ev(Qt.Key_D, "", Qt.KeyboardModifier.ControlModifier), "\x04"),
        ("Backspace", _Ev(Qt.Key_Backspace), "\x7f"),
        ("Enter", _Ev(Qt.Key_Return, "\r"), "\r"),
    ]
    for name, ev, expected in cases:
        got = SessionPage._term_key_sequence(None, ev)
        assert got == expected, f"{name}: 期望 {expected!r}，实际 {got!r}"
    return f"{len(cases)} 个按键/组合键翻译正确，vim 可收到原始按键"


def t11_term_screen_multi_mode():
    """TermScreen 健壮性：pyte 以多模式调用 set_mode 时不应抛 TypeError。"""
    screen = TermScreen(80, 24)
    try:
        pyte.Stream(screen).feed("\x1b[?1;2h")
    except TypeError as exc:
        raise AssertionError(
            "CSI 多私有模式（如 \\x1b[?1;2h）导致 TermScreen.set_mode 抛 TypeError，"
            "异常被 TerminalEmulator.feed 的 try/except 吞掉，后续同帧内容被静默丢弃。"
            "可疑源码：myaishell/term_emulator.py:68 / 73 —— "
            "def set_mode(self, modes, **kwargs) 只接收单个 modes 位置参数，"
            "而 pyte 的 Screen.set_mode 签名是 *modes；"
            f"实际异常={exc}")
    return "多模式 CSI 未导致异常"


# ================================================================== 运行器
CHECKS = [
    ("01 交互类型判定与 _EMU_KINDS 归类", t01_command_kind),
    ("02 ANSI 分片完整性（边界扫描）", t02_ansi_safe_cut),
    ("03 结束标记解析容错", t03_marker_result),
    ("04 vim 外部命令不触发误收尾", t04_no_false_finish_on_external_cmd),
    ("05 正常退出后释放锁并可继续 run()", t05_lock_released_after_normal_quit),
    ("06 收尾失败重试有上限且快速复位", t06_finish_failure_is_bounded),
    ("07 总超时后 _lock 释放", t07_lock_released_after_timeout),
    ("08 终端模拟器 in_alt 与状态行（完整帧）", t08_terminal_emulator_state),
    ("09 分片喂入后状态行定位（端到端）", t09_status_line_after_chunked_feed),
    ("10 键盘序列翻译", t10_key_sequence_translation),
    ("11 TermScreen 多模式 CSI 健壮性", t11_term_screen_multi_mode),
    ("12 按 i 后 -- INSERT -- 状态行渲染", t12_insert_mode_status_render),
]


def main() -> int:
    results = []
    print("=" * 78)
    print("交互模式（vim / top / telnet）专项离线审计")
    print("=" * 78)
    for name, fn in CHECKS:
        try:
            detail = fn()
            results.append((name, True, detail))
            print(f"[PASS] {name} :: {detail}")
        except AssertionError as exc:
            results.append((name, False, str(exc)))
            print(f"[FAIL] {name} :: {exc}")
        except Exception as exc:  # noqa: BLE001
            msg = f"未预期异常 {type(exc).__name__}: {exc}"
            results.append((name, False, msg))
            print(f"[FAIL] {name} :: {msg}")
    passed = sum(1 for _, ok, _ in results if ok)
    failed = len(results) - passed
    print("-" * 78)
    print(f"汇总：PASS {passed} / FAIL {failed} / 共 {len(results)} 项")
    for name, ok, _ in results:
        if not ok:
            print(f"  - FAILED: {name}")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    sys.exit(main())
