"""单个服务器会话页：命令行终端 + 自然语言 AI 代理 + 文件管理。"""
from __future__ import annotations

import threading
import time
from html import escape

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QFontMetrics, QKeySequence, QShortcut, QTextCursor, QTextDocument
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTextBrowser,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QApplication,
    QWidget,
)

from .ai_engine import AgentBridge, AgentWorker, QwenClient, is_dangerous, looks_like_command
from .ansi import AnsiRenderer, html_ws
from .cmd_guard import (
    interactive_kind,
    interactive_reason,
    kind_label,
    password_program,
    password_reason,
)
from .completer import complete as complete_word, replacement as completion_replacement, word_at
from .exit_codes import brief as exit_brief, hint as exit_hint, label as exit_label
from . import oplog, theme
from .file_colors import is_listing_command
from .progress_log import ProgressState, finalshell_text, progress_ops
from .term_emulator import TerminalEmulator


def _cr_collapse(body: str) -> str:
    """兼容旧调用点：把含 \\r 的输出转成可展示的多行文本。

    按 FinalShell 语义原地覆盖，只保留当前可见的那几行；细节见 progress_log。
    """
    return finalshell_text(body)[0]
from .files_panel import FilePanel
from .log_view import CollapsibleLog
from .password_input import MaskedPasswordEdit
from .probe import NON_SSH_PORTS, RDP_PORT, SMB_PORT, probe, read_ssh_banner
from .rdp_panel import RdpPanel
from .ssh_session import SSHError, SSHSession
from .theme import ACCENT, DANGER, MUTED, OK, WARN
from .windows_session import WindowsSession
from .worker import BackgroundTask

AI_LOCK_TIP = "大模型自然语言指令需在AI里配置大模型方可使用"
AI_LOCK_SUB = "菜单「工具 → AI 大模型设置」填写接口地址与模型名称后保存即可"
NL_PLACEHOLDER = "例如：帮我看看 /var/log 下最大的 5 个文件，并告诉我哪个在快速增长"
CMD_PLACEHOLDER = "在此输入命令，回车执行（双击Ctrl切换终端，Alt+↑历史，Tab路径/命令，Esc关闭查找）"
INTER_PLACEHOLDER = "交互模式：终端 / 输入框都逐键实时送达；Ctrl+C 退出，Esc 发给程序"
# 双击 Ctrl 切换焦点的时间窗（秒）：两次 Ctrl 间隔小于它即视为「双击」
CTRL_DOUBLE_WINDOW = 0.4
# 命令执行**不设超时**：不按总时长、也不按「连续多少秒无输出」自动中断。
# tail -f、常驻服务、长时间下载可以永久等待，只有用户点「停止」/「结束交互」
# 发中断信号才结束连接；绝不因程序自己到点而被掐断、连带停掉后台服务。
CMD_TOTAL_TIMEOUT = None
CMD_IDLE_TIMEOUT = None
# 长任务（hf download / docker pull / tail -f）每秒会吐出几十~几百个 \r 进度帧。
# 若每个 chunk 都 insertHtml + 自动滚屏一次，QTextDocument 的布局会把主线程拖死，
# 表现为「还在下载但界面无响应」。这里把 UI 侧写入合并成定时器批量落盘：
# 40ms 一次（25 帧/秒，肉眼仍连续），单批最多攒 200KB，防止极端输出堆内存。
CHUNK_FLUSH_MS = 40
CHUNK_PENDING_MAX = 200_000
# 后台线程 -> UI 的 Qt 信号队列必须有背压：uv pip / hf download 这类长任务会
# 持续吐进度帧，UI 正在排版时信号对象会堆积在 Qt 事件队列里；不设上限最终
# 会让 _collect 的 buf += chunk 抛 MemoryError。
CHUNK_BACKLOG_MAX = 2 * 1024 * 1024
# 走终端模拟器（原地刷新）的交互类型：全屏 / 会擦写画面的程序
_EMU_KINDS = {"editor", "pager", "monitor"}
WIN_NO_SHELL = "这台 Windows 主机没有 SSH 服务，命令行不可用；请用上面的「远程桌面」页操作。"
# 已确认某端口上没有 SSH 后，多久再复查一次（秒）：平时不重复等，装完 OpenSSH 也能自动发现
SSH_ABSENT_TTL = 3600


def _idle_timeout_kw(run_fn) -> dict:
    """UI 不再传入 ``idle_timeout``，即不启用「无输出自动中断」判定。

    常驻服务、编译、下载、tail -f 都可能出现长时间静默；自动判定会把前台命令
    Ctrl+C 掉，连带杀掉用户正在看的服务。保留这个函数只为兼容旧调用点，绝不再
    给会话附加空闲超时。
    """
    return {}


def open_connection(host: str, port: int, user: str, pwd: str, store=None, kind: str = "",
                    legacy_sha1: bool = False, key_path: str = "", key_passphrase: str = ""):
    """建连：默认按「端口 + 上次记录」直接连，只有失败才探测。

    判定顺序（越靠前越快，命中即走）：
      0. 新建服务器时选过类型（``kind``）—— 用户说了算，直接按它连；
      1. 配置里记过这台机器是什么系统 —— 直接用记录的方式连，不探测；
      2. 没记录，但「端口」填的是 3389 / 445 —— 那就是 Windows 的端口，按 Windows 连；
      3. 其它端口 —— 当作 Linux 的 SSH 端口直接连；
      4. 第 2/3 步连不上（端口其实是 Windows 机器上关着的 22，或 SSH 又不在 22）
         —— 这时才花 1~2 秒探测一次，失败原因如实抛出。

    连上之后把系统类型写回配置，下次省掉判定。返回值 ``(session, 连接信息,
    HostInfo|None)``；本次走的是哪条路记在 ``session.host_note`` 里给界面显示。
    """
    started = time.time()
    host = str(host or "").strip()
    if not host:
        raise ConnectionError("连接地址为空：请先在服务器设置里填写 IP 或域名。")
    kind = str(kind or "").strip().lower()
    if kind not in ("linux", "windows", "local"):
        kind = ""
    try:
        port_in = int(port or 0)
    except (TypeError, ValueError):
        port_in = 0
    if not 1 <= port_in <= 65535:
        # Windows 类型没填端口：远程桌面默认 3389；Linux 仍按 22
        port_in = RDP_PORT if kind == "windows" else 22

    # 本机命令行：不走网络，直接建一个本地会话
    if kind == "local":
        from .local_session import LocalSession
        sess = LocalSession()
        info = sess.connect()
        sess.host_note = "本机命令行（本地执行，非远程连接）"
        sess.host_source = "local"
        sess.connect_seconds = 0.0
        return sess, info, None
    record = {}
    if store is not None:
        try:
            record = store.host_record(host)
        except Exception:
            record = {}
    cached = kind or str(record.get("system") or "")
    # 缓存和端口打架时以端口为准（用户可能刚把端口改成 3389 连远程桌面）；
    # 但用户在新建时明确选过类型的话，不拿端口去覆盖它。
    if not kind and cached == "linux" and port_in in NON_SSH_PORTS:
        cached = ""

    def _finish(sess, info: str, hostinfo, note: str, ssh_absent=None):
        sess.host_note = note
        if getattr(sess, "using_legacy_sha1", False):
            sess.host_note += "（本次使用 SHA-1 弱算法，仅用于旧设备）"
        sess.host_source = "cache" if cached else ("port" if hostinfo is None else "probe")
        sess.connect_seconds = time.time() - started
        if store is not None:
            try:
                store.remember_host_system(host, getattr(sess, "system", "linux"),
                                          port=port_in, rdp_port=getattr(sess, "rdp_port", 3389),
                                          ssh_absent_port=ssh_absent)
            except Exception:
                pass
        return sess, info, hostinfo

    def _windows(note: str, rdp_port: int = RDP_PORT, ssh_absent=None):
        sess = WindowsSession(host, user, pwd, rdp_port=rdp_port, rdp_open=True)
        return _finish(sess, sess.connect(), None, note, ssh_absent)

    # ---- 1. 有记录：直接用
    if cached == "windows":
        # 例外：这台机器后来装了 OpenSSH Server。只在「没查过这个端口（或很久没查）」
        # 且端口不是 3389/445 时读一次 banner（最多 0.5 秒）；查过没有就记下来，
        # 一小时内不再重复等。
        known_absent = int(record.get("ssh_absent_port") or 0)
        known_at = float(record.get("ssh_absent_at") or 0)
        recently_checked = (known_absent == port_in
                            and time.time() - known_at < SSH_ABSENT_TTL)
        if port_in not in NON_SSH_PORTS and not recently_checked:
            if _ssh_alive(host, port_in):
                sess = SSHSession(host, port_in, user, pwd, timeout=10, legacy_sha1=legacy_sha1,
                           key_path=key_path, key_passphrase=key_passphrase)
                try:
                    return _finish(
                        sess, sess.connect(), None,
                        f"端口 {port_in} 上有 SSH 服务（这台 Windows 装了 OpenSSH），按 SSH 连接，命令行可用")
                except Exception as exc:
                    if _auth_failed(exc):
                        raise
                    # SSH 在但连不上（服务没起好等）→ 退回远程桌面，别把人挡在门外
            else:
                known_absent = port_in
        return _windows("按服务器类型直接连接（Windows）",
                        int(record.get("rdp_port") or RDP_PORT), known_absent)
    if cached == "linux":
        sess = SSHSession(host, port_in, user, pwd, timeout=10, legacy_sha1=legacy_sha1,
                           key_path=key_path, key_passphrase=key_passphrase)
        try:
            return _finish(sess, sess.connect(), None, f"按服务器类型直接连接（Linux · 端口 {port_in}）")
        except Exception as exc:
            if _auth_failed(exc):
                raise
            # 记录过时了（例如对方后来关了 SSH）：清掉记录，退回探测
            try:
                store.forget_host_system(host)
            except Exception:
                pass
            return _open_by_probe(host, port_in, user, pwd, store, _finish, exc)

    # ---- 2/3. 没记录：先按端口猜，猜错再探测
    if port_in in NON_SSH_PORTS:
        return _windows(f"按端口 {port_in} 判定为 Windows（远程桌面端口），已记住",
                        port_in if port_in != SMB_PORT else RDP_PORT)
    sess = SSHSession(host, port_in, user, pwd, timeout=10, legacy_sha1=legacy_sha1,
                           key_path=key_path, key_passphrase=key_passphrase)
    try:
        return _finish(sess, sess.connect(), None, f"按端口 {port_in} 直接按 Linux 连接，已记住")
    except Exception as exc:
        if _auth_failed(exc):
            raise
        return _open_by_probe(host, port_in, user, pwd, store, _finish, exc)


def _auth_failed(exc: Exception) -> bool:
    """密码错就别再探测了 —— 探测也解决不了，还会拖慢报错。"""
    return _auth_failed_text(str(exc)) or "Authentication" in type(exc).__name__


def _auth_failed_text(msg: str) -> bool:
    """错误文案是不是「服务器把密码拒了」。"""
    text = str(msg or "")
    return "认证失败" in text or "Authentication failed" in text


def _ssh_alive(host: str, port: int) -> bool:
    """端口上有没有 SSH 服务：只读一次 banner，超时 0.5 秒。"""
    try:
        return bool(read_ssh_banner(host, port, 0.5))
    except Exception:
        return False


def _open_by_probe(host, port_in, user, pwd, store, finish, first_exc):
    """快路径没连上：探测一次，能判成 Windows 就走远程桌面，否则抛原始错误。"""
    info = probe(host, port_in)
    if info.system == "windows":
        sess = WindowsSession(host, user, pwd, rdp_port=info.rdp_port, rdp_open=info.rdp_open)
        return finish(sess, sess.connect(), info,
                      f"端口 {port_in} 上没有 SSH，探测到 {info.rdp_port} 开放，改用远程桌面",
                      port_in)
    raise ConnectionError(
        f"连不上 {host}（{info.describe()}）。{first_exc}"
        + (f"\n{info.port_advice()}" if info.port_advice() else "")
    ) from first_exc


class UpwardComboBox(QComboBox):
    """下拉列表一律在控件**上方**展开。

    自然语言输入行贴着窗口底边，默认向下弹会被窗口边缘裁掉；
    更麻烦的是展开的列表正好压在鼠标指针上，松手瞬间就选中了另一项。
    这里把弹出层整体抬到控件顶边之上，既不遮挡输入行，也不会误选。
    """

    def showPopup(self) -> None:  # noqa: N802
        super().showPopup()
        view = self.view()
        container = view.window() if view is not None else None
        if container is None or container is self:
            return
        height = container.height()
        if height <= 0:
            height = view.sizeHint().height()
        anchor = self.mapToGlobal(QPoint(0, 0))
        top = anchor.y() - height
        scr = self.screen()
        if scr is not None:
            top = max(scr.availableGeometry().top() + 2, top)
        container.move(anchor.x(), top)
        container.raise_()


class SessionPage(QWidget):
    title_changed = Signal(str, str)   # page_key, title
    closed = Signal(str)
    message = Signal(str)
    chunk_out = Signal(str)            # 后台线程 -> 界面线程的输出流（普通命令 / 日志）
    chunk_term = Signal(str)           # 后台线程 -> 界面线程的交互输出流（喂给终端模拟器）
    password_prompt = Signal(str)      # 后台线程请求弹密码框
    state_changed = Signal(str)        # 连接状态变化：connecting / online / offline

    def __init__(self, server: dict, store, parent=None):
        super().__init__(parent)
        self.server = dict(server)
        self.store = store
        self.key = self.server.get("id") or self.server.get("host")
        self.session: SSHSession | WindowsSession | None = None
        # 「复制标签」用：连上后自动 cd 到源会话所在目录（空串表示不切换）。
        # 必须是经过 shell 转义的整条 cd 命令，避免路径含空格/引号时出错。
        self._startup_cmd: str = ""
        # 临时会话（复制标签）：不把凭据/最近会话写回配置文件。
        self.ephemeral: bool = False
        self.connected = False
        self.connecting = False
        self._current_goal = ""      # 最近一条自然语言目标，命令预览卡片用来写「我理解你要…」
        self.kind = "unknown"        # linux / windows，连上后由探测结果决定
        self.hostinfo = None
        self.rdp_panel: RdpPanel | None = None
        self._renderer = AnsiRenderer()
        self._progress = ProgressState()  # \r 进度帧的行尾窗口（跨 chunk 原地刷新）
        self._chunk_pending: list[str] = []
        self._chunk_pending_len = 0
        # 尚未被 UI 落盘的后台输出字节数；超过阈值时后台线程等待，避免 Qt 队列吃光内存
        self._chunk_backlog = 0
        self._chunk_backlog_cond = threading.Condition()
        self._term_pending: list[str] = []
        self._term_pending_len = 0
        self._term_backlog = 0
        self._term_backlog_cond = threading.Condition()
        self._task = None
        self._cmd_running = False     # 普通命令是否在跑（停止按钮 / Ctrl+C 中断用）
        self._agent: AgentWorker | None = None
        self._agent_bridge: AgentBridge | None = None
        self._history: list[str] = []
        self._hist_idx = -1
        self._last_ctrl_at = 0.0      # 双击 Ctrl 计时（time.monotonic）
        self._find_bar_open = False
        self._stop_requested = False
        self._tab_busy = False
        self._tab_started = 0.0
        self._tab_task = None
        self._last_candidates: tuple[str, int] | None = None
        self._ai_ready = True
        self._agent_ui_state = "idle"
        self._last_assistant = ""   # 最近一条 AI 结论，用于避免收尾时重复打印
        self._pending_commands: list[str] = []
        self._pending_reason = ""
        # 确认框「本次会话非高危命令全部允许执行」的会话级状态；高危命令不受影响。
        self._auto_approve_non_dangerous = False
        self._pwd_event = threading.Event()
        self._pwd_answer: str | None = None
        self._pwd_pending = False
        self._pwd_cmd = ""
        self._used_pwd = ""        # 最近一次连接实际用的密码
        self._auth_retried = False  # 认证失败后是否已按新配置重试过（防死循环）
        self._interactive_mode = False   # 交互透传：输入框内容直接送给远端程序（vi / mysql / python）
        self._inter_kind = ""            # 交互类型的中文说法，用于提示条文案
        self._inter_use_emu = False      # 本次交互是否走终端模拟器（全屏/原地刷新型）
        self._inter_was_alt = False      # 全屏程序是否进入过交替屏幕（退出后据此自动收尾）
        self._inter_auto_fin = False     # 是否已触发过自动收尾，避免重复
        self._inter_exit_guard = False   # top/less 这类程序：拦 exit/logout 防误登出
        self._inter_raw_line = ""        # 交互原始按键攒成的当前行，用于拦 exit 误登出
        self._term_raw = ""              # 模拟器收到的原始流，行式回看用
        self._inter_size = (-1, -1)      # 当前模拟器尺寸（随窗口变化）
        self._chunk_timer = QTimer(self)
        self._chunk_timer.setSingleShot(True)
        self._chunk_timer.setInterval(CHUNK_FLUSH_MS)
        self._chunk_timer.timeout.connect(self._flush_chunks)
        self._term_timer = QTimer(self)
        self._term_timer.setSingleShot(True)
        self._term_timer.setInterval(CHUNK_FLUSH_MS)
        self._term_timer.timeout.connect(self._flush_term_chunks)
        # 后台线程发来的输出先攒队列，主线程定时合并写入，避免长任务刷屏时卡死。
        self.chunk_out.connect(self._queue_chunk)
        self.chunk_term.connect(self._queue_term_chunk)
        self.password_prompt.connect(self._on_password_prompt)

        # 后台探活：连接真实状态与 UI 不一致时纠正（例如用户在常驻 shell 顶层敲了
        # exit / logout 把会话登出，UI 却还停在「已连接」）。
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(2500)
        self._watchdog.timeout.connect(self._check_alive)
        self._watchdog.start()

        self._build_ui()
        # 新建时就选了「Windows 服务器」的，界面直接就是远程桌面页：
        # 不要先给一个 Linux 命令行页再切过去（那样会闪一下用不上的终端）。
        self._declared_kind = str(self.server.get("system") or "").strip().lower()
        if self._declared_kind == "windows":
            self._setup_windows_ui(None, "", preview=True)
        # 页面建好后自动连一次；调用方（如「复制标签」）也可能立刻手动连，
        # 用可取消的定时器 + connect_server 里的状态守卫，保证同一页面只连一次。
        self._auto_connect_timer = QTimer(self)
        self._auto_connect_timer.setSingleShot(True)
        self._auto_connect_timer.timeout.connect(self.connect_server)
        self._auto_connect_timer.start(80)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        # 服务器名称已经写在标签页标题上，这里不再重复一遍，只留目标地址和状态
        target = f"{self.server.get('username')}@{self.server.get('host')}:{self.server.get('port')}"
        self.target_label = QLabel(target)
        self.target_label.setStyleSheet(f"color:{MUTED};")
        self.state_label = QLabel("● 未连接")
        self.state_label.setStyleSheet(f"color:{WARN};")

        self.btn_reconnect = QPushButton("重新连接")
        self.btn_reconnect.setProperty("link", True)
        self.btn_reconnect.clicked.connect(self.reconnect)
        self.btn_clear = QPushButton("清屏")
        self.btn_clear.setProperty("link", True)
        self.btn_clear.clicked.connect(self._clear_terminal)

        self.btn_term_focus = QPushButton("终端全屏")
        self.btn_term_focus.setProperty("link", True)
        self.btn_term_focus.setToolTip("只显示命令行区域，铺满整个会话（快捷键 Ctrl+Shift+T）")
        self.btn_term_focus.clicked.connect(lambda: self.toggle_focus("term"))

        self.btn_term_collapse = QPushButton("收起输出")
        self.btn_term_collapse.setProperty("link", True)
        self.btn_term_collapse.setToolTip(
            "只留执行过的命令，隐藏全部输出；再点一次「展开输出」恢复"
        )
        self.btn_term_collapse.clicked.connect(self._toggle_term_output)
        # 地址 / 状态 / 操作按钮不再单独占一行，统一挂到「命令行 | 文件」标签栏右侧
        # （见下方 setCornerWidget），顶部只留一行标签栏，省掉一整行高度。

        # ---------------- 终端 ----------------
        self.out = QTextEdit()
        self.out.setObjectName("terminal")
        self.out.setReadOnly(True)
        self.out.setUndoRedoEnabled(False)
        self.out.setLineWrapMode(QTextEdit.NoWrap)
        self.out.setAcceptRichText(True)
        self.out.setFont(QFont("Consolas", 10))
        self._term_log = CollapsibleLog(self.out)
        # 交互式全屏程序（top/vim/less…）用真正的终端模拟器原地刷新；平时隐藏，
        # 和日志视图 out 共用同一个布局位，靠 QStackedWidget 切换。
        self.term_emu = TerminalEmulator()
        self.term_stack = QStackedWidget()
        self.term_stack.setObjectName("termStack")
        self.term_stack.addWidget(self.out)
        self.term_stack.addWidget(self.term_emu)
        self.term_stack.setCurrentWidget(self.out)
        # 交互模式下让键盘直接落到终端显示区（支持 vim 编辑 / 方向键 / Esc），
        # 按键由事件过滤器翻译成 VT100 序列透传给远端，而不是等回车才发整行。
        self.term_emu.setFocusPolicy(Qt.ClickFocus)
        self.out.setFocusPolicy(Qt.ClickFocus)
        self.term_emu.installEventFilter(self)
        self.out.installEventFilter(self)
        # QTextEdit 是 QAbstractScrollArea：真实点击文本区后，键盘事件往往投递给
        # 内部 viewport，而不是 QTextEdit 本身。只在外层装过滤器会让「用户点进 vim
        # 再按 i」完全收不到按键。两个 viewport 都必须接进同一条原始输入通道。
        self.term_emu.viewport().installEventFilter(self)
        self.out.viewport().installEventFilter(self)

        self.prompt_label = QLabel("$")
        self.prompt_label.setObjectName("promptLabel")
        self.cmd_input = QLineEdit()
        self.cmd_input.setObjectName("commandInput")
        self.cmd_input.setPlaceholderText(CMD_PLACEHOLDER)
        self.cmd_input.returnPressed.connect(self._run_from_input)
        self.cmd_input.installEventFilter(self)

        self.btn_run = QPushButton("执行")
        self.btn_run.setProperty("accent", True)
        self.btn_run.setFixedWidth(72)
        self.btn_run.clicked.connect(self._on_run_button)

        # 批量执行：主区域点一下发给「所有已打开的会话」，右侧箭头可改成只发同组
        self.batch_source = None      # 由主窗口注入：返回所有会话页
        self.btn_batch = QToolButton()
        self.btn_batch.setObjectName("batchButton")
        self.btn_batch.setText("批量执行")
        self.btn_batch.setFixedWidth(96)
        self.btn_batch.setPopupMode(QToolButton.MenuButtonPopup)
        self.btn_batch.setToolTip(
            "把输入框里的命令同时发给多个会话。默认发给所有已打开的会话；"
            "点右侧箭头可只发给同一分组的会话")
        self._batch_menu = QMenu(self.btn_batch)
        self._batch_menu.aboutToShow.connect(self._fill_batch_menu)
        self.btn_batch.setMenu(self._batch_menu)
        self.btn_batch.clicked.connect(self._run_batch_default)

        cmd_row = QHBoxLayout()
        cmd_row.setContentsMargins(0, 0, 0, 0)
        cmd_row.setSpacing(6)
        cmd_row.addWidget(self.prompt_label)
        cmd_row.addWidget(self.cmd_input, 1)
        cmd_row.addWidget(self.btn_run)
        cmd_row.addWidget(self.btn_batch)
        self._cmd_row = cmd_row          # 布局自检用（批量按钮必须在「执行」右侧）

        # 工具行（历史/选项/快捷/上传/下载/查找/字号/回底）已按需求移除。
        # 保留 history_menu 供 Alt+↑ 弹层使用；查找仍走 Ctrl+F，字号走 Ctrl+= / Ctrl+-。
        self.history_menu = QMenu(self)
        self.history_menu.setObjectName("historyMenu")
        self.history_menu.aboutToShow.connect(self._fill_history_menu)

        def _tool(text: str, tip: str, slot) -> QToolButton:
            b = QToolButton()
            b.setObjectName("cmdTool")
            b.setText(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            return b

        # 查找条（平时隐藏，Ctrl+F 打开）
        self.find_input = QLineEdit()
        self.find_input.setObjectName("findInput")
        self.find_input.setPlaceholderText("在终端输出中查找，回车下一个（Esc 关闭）")
        self.find_input.returnPressed.connect(lambda: self._find_text(True))
        self.find_input.installEventFilter(self)
        self.btn_find_prev = _tool("上一个", "上一个匹配（Shift+回车）", lambda: self._find_text(False))
        self.btn_find_next = _tool("下一个", "下一个匹配（回车）", lambda: self._find_text(True))
        self.btn_find_close = _tool("关闭", "关闭查找条（Esc）", self._toggle_find)
        find_row = QHBoxLayout()
        find_row.setContentsMargins(2, 0, 2, 0)
        find_row.setSpacing(4)
        find_row.addWidget(self.find_input, 1)
        find_row.addWidget(self.btn_find_prev)
        find_row.addWidget(self.btn_find_next)
        find_row.addWidget(self.btn_find_close)
        self.find_bar = QWidget()
        self.find_bar.setObjectName("findBar")
        self.find_bar.setLayout(find_row)
        self.find_bar.setVisible(False)

        # 把输入框和工具行打包成一个整体命令栏，视觉上贴着终端
        command_bar = QWidget()
        command_bar.setObjectName("commandBar")
        cb_layout = QVBoxLayout(command_bar)
        cb_layout.setContentsMargins(0, 0, 0, 0)
        cb_layout.setSpacing(2)
        cb_layout.addLayout(cmd_row)
        self._command_bar = command_bar

        # ---------------- 密码输入条（su / sudo 用，平时隐藏） ----------------
        self.pwd_tip = QLabel("需要密码")
        self.pwd_tip.setStyleSheet(f"color:{WARN};")
        self.pwd_tip.setMinimumWidth(90)
        self.pwd_input = MaskedPasswordEdit()
        self.pwd_input.setObjectName("commandInput")     # 复用等宽字体样式
        self.pwd_input.submitted.connect(self._submit_password)
        self.pwd_input.cancelled.connect(self._cancel_password)
        self.btn_pwd_send = QPushButton("发送")
        self.btn_pwd_send.setProperty("accent", True)
        self.btn_pwd_send.setFixedWidth(62)
        self.btn_pwd_send.clicked.connect(lambda: self._submit_password(self.pwd_input.secret()))
        self.btn_pwd_cancel = QPushButton("取消")
        self.btn_pwd_cancel.setFixedWidth(62)
        self.btn_pwd_cancel.clicked.connect(self._cancel_password)

        pwd_row = QHBoxLayout()
        pwd_row.setContentsMargins(0, 0, 0, 0)
        pwd_row.setSpacing(6)
        pwd_row.addWidget(self.pwd_tip)
        pwd_row.addWidget(self.pwd_input, 1)
        pwd_row.addWidget(self.btn_pwd_send)
        pwd_row.addWidget(self.btn_pwd_cancel)

        self.pwd_bar = QWidget()
        self.pwd_bar.setObjectName("pwdBar")
        self.pwd_bar.setLayout(pwd_row)
        self.pwd_bar.setVisible(False)

        # ---------------- 交互模式提示条（vi / mysql / python 等，平时隐藏） ----------------
        self.inter_tip = QLabel("交互模式：直接输入，回车发给远端程序")
        self.inter_tip.setStyleSheet(f"color:{ACCENT};")
        self.btn_inter_break = QPushButton("中断")
        self.btn_inter_break.setFixedWidth(62)
        self.btn_inter_break.setToolTip(
            "把 Ctrl+C 发给远端程序本身（vim 里取消当前命令、不退出 vim）；"
            "要退出交互回到命令行请直接按 Ctrl+C 或点右边的「结束交互」")
        self.btn_inter_break.clicked.connect(self._interrupt_interactive)
        self.btn_inter_finish = QPushButton("结束交互")
        self.btn_inter_finish.setProperty("accent", True)
        self.btn_inter_finish.setToolTip("退出交互程序并回到命令行（快捷键 Ctrl+C）")
        self.btn_inter_finish.clicked.connect(self._finish_interactive)

        inter_row = QHBoxLayout()
        inter_row.setContentsMargins(0, 0, 0, 0)
        inter_row.setSpacing(6)
        inter_row.addWidget(self.inter_tip, 1)
        inter_row.addWidget(self.btn_inter_break)
        inter_row.addWidget(self.btn_inter_finish)

        self.inter_bar = QWidget()
        self.inter_bar.setObjectName("interBar")
        self.inter_bar.setLayout(inter_row)
        self.inter_bar.setVisible(False)

        # ---------------- AI 面板 ----------------
        ai_head = QLabel("自然语言指令（AI 大模型自动转命令并执行）")
        ai_head.setStyleSheet(f"color:{ACCENT}; font-weight:600;")
        # 顶部状态文字：只在按钮说不出话时才占用位置（见 _set_ai_state）
        self.ai_state = QLabel("")
        self.ai_state.setStyleSheet(f"color:{MUTED};")
        self.ai_state.setVisible(False)

        self.btn_ai_focus = QPushButton("AI 全屏")
        self.btn_ai_focus.setProperty("link", True)
        self.btn_ai_focus.setToolTip("只显示自然语言区域，铺满整个会话（快捷键 Ctrl+Shift+M）")
        self.btn_ai_focus.clicked.connect(lambda: self.toggle_focus("ai"))

        self.ai_model_combo = UpwardComboBox()
        self.ai_model_combo.setMinimumWidth(110)
        self.ai_model_combo.setMaximumWidth(170)
        self.ai_model_combo.setToolTip("选择本会话使用的大模型；在「工具 → AI 大模型设置」里增删改")
        self.ai_model_combo.currentIndexChanged.connect(self._on_ai_profile_changed)

        self.btn_ai_collapse = QPushButton("收起输出")
        self.btn_ai_collapse.setProperty("link", True)
        self.btn_ai_collapse.setToolTip("只留我发过的指令，隐藏 AI 回复与执行结果；再点一次恢复")
        self.btn_ai_collapse.clicked.connect(self._toggle_chat_output)

        # 「停止」兼作 AI 状态灯：放在「收起输出 / AI 全屏」左侧，
        # 与输入行里的「发送给 AI」分开，运行时不会挤动输入框。
        self.btn_stop = QPushButton("未启动")
        self.btn_stop.setFixedWidth(76)
        self.btn_stop.setEnabled(False)
        self.btn_stop.setToolTip("AI 任务未启动。发送自然语言指令后此按钮变为「停止」，可中断执行。")
        self.btn_stop.clicked.connect(self._stop_agent)

        ai_top = QHBoxLayout()
        ai_top.setContentsMargins(0, 0, 0, 0)
        ai_top.setSpacing(8)
        ai_top.addWidget(ai_head)
        ai_top.addStretch(1)
        ai_top.addWidget(self.ai_state)
        ai_top.addWidget(self.btn_stop)
        ai_top.addWidget(self.btn_ai_collapse)
        ai_top.addWidget(self.btn_ai_focus)
        self._ai_top_row = ai_top        # 布局自检用（停止键在收起/全屏左侧）

        self.chat = QTextBrowser()
        self.chat.setObjectName("chat")
        self.chat.setOpenExternalLinks(False)
        self.chat.setFont(QFont("Microsoft YaHei UI", 9))
        self._chat_log = CollapsibleLog(self.chat)
        # Ctrl+滚轮调自然语言区字号：QTextBrowser 是 QAbstractScrollArea，
        # 滚轮事件投递给内部 viewport，外层和 viewport 都要接进事件过滤器。
        self.chat.installEventFilter(self)
        self.chat.viewport().installEventFilter(self)

        # 未配置大模型时顶替聊天区的灰色提示页
        self.ai_blocked = QWidget()
        self.ai_blocked.setObjectName("aiBlocked")
        blocked_layout = QVBoxLayout(self.ai_blocked)
        blocked_layout.setContentsMargins(16, 16, 16, 16)
        blocked_layout.setSpacing(6)
        blocked_layout.addStretch(1)
        self.ai_lock_label = QLabel(AI_LOCK_TIP)
        self.ai_lock_label.setAlignment(Qt.AlignCenter)
        self.ai_lock_label.setWordWrap(True)
        self.ai_lock_label.setStyleSheet(f"color:{MUTED}; background:transparent; font-size:13px;")
        self.ai_lock_sub = QLabel(AI_LOCK_SUB)
        self.ai_lock_sub.setAlignment(Qt.AlignCenter)
        self.ai_lock_sub.setWordWrap(True)
        self.ai_lock_sub.setStyleSheet("color:#6b7480; background:transparent;")
        blocked_layout.addWidget(self.ai_lock_label)
        blocked_layout.addWidget(self.ai_lock_sub)
        blocked_layout.addStretch(1)

        self.chat_stack = QStackedWidget()
        self.chat_stack.addWidget(self.chat)
        self.chat_stack.addWidget(self.ai_blocked)

        self.nl_input = QLineEdit()
        self.nl_input.setObjectName("commandInput")
        self.nl_input.setPlaceholderText(NL_PLACEHOLDER)
        self.nl_input.returnPressed.connect(self._send_natural)
        self.nl_input.installEventFilter(self)
        self.nl_input.setFont(QFont("Microsoft YaHei UI", 9))

        self.btn_send = QPushButton("发送给 AI")
        self.btn_send.setProperty("accent", True)
        self.btn_send.setFixedWidth(96)
        self.btn_send.clicked.connect(self._send_natural)

        nl_row = QHBoxLayout()
        nl_row.setContentsMargins(0, 0, 0, 0)
        nl_row.setSpacing(6)
        nl_row.addWidget(self.nl_input, 1)
        nl_row.addWidget(self.ai_model_combo)   # 模型下拉贴在「发送给 AI」左边
        nl_row.addWidget(self.btn_send)

        # 命令确认已改回模态弹窗（见 _on_need_approval），此处不再挂预览卡片
        ai_box = QWidget()
        ai_layout = QVBoxLayout(ai_box)
        ai_layout.setContentsMargins(0, 4, 0, 0)
        ai_layout.setSpacing(6)
        ai_layout.addLayout(ai_top)
        ai_layout.addWidget(self.chat_stack, 1)
        ai_layout.addLayout(nl_row)

        term_box = QWidget()
        term_layout = QVBoxLayout(term_box)
        term_layout.setContentsMargins(8, 2, 8, 6)
        term_layout.setSpacing(6)

        # 终端输出 + 命令输入 打包成一个可拖动的上栏
        term_view = QWidget()
        tv_layout = QVBoxLayout(term_view)
        tv_layout.setContentsMargins(0, 0, 0, 0)
        tv_layout.setSpacing(6)
        tv_layout.addWidget(self.term_stack, 1)
        tv_layout.addWidget(self.find_bar)
        tv_layout.addWidget(self._command_bar)
        tv_layout.addWidget(self.pwd_bar)
        tv_layout.addWidget(self.inter_bar)

        ai_box.setMinimumHeight(120)

        self.split = QSplitter(Qt.Vertical)
        self.split.setObjectName("vsplit")
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(9)
        self.split.addWidget(term_view)
        self.split.addWidget(ai_box)
        self.split.setStretchFactor(0, 3)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([470, 300])
        self.split.handle(1).setToolTip("上下拖动可调节命令行 / 自然语言区域的高度")

        term_layout.addWidget(self.split, 1)

        self._term_view = term_view
        self._ai_box = ai_box
        self._focus = ""
        self._split_sizes = [470, 300]
        self._sidebar_was_open = False   # 进全屏前左侧列表是否展开，用于还原时恢复原状

        self.files = FilePanel(lambda: self.session if self.connected else None)
        self.files.status.connect(self.message)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("pageTabs")
        self._term_box = term_box
        self.tabs.addTab(term_box, "命令行")
        self.tabs.addTab(self.files, "文件")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # 标签栏右侧的角控件：和目标地址、连接状态、操作按钮同一行，垂直居中
        corner = QWidget()
        corner.setObjectName("sessionCorner")
        corner.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        c_lay = QHBoxLayout(corner)
        c_lay.setContentsMargins(8, 0, 8, 0)
        c_lay.setSpacing(8)
        c_lay.addWidget(self.target_label)
        c_lay.addWidget(self.state_label)
        c_lay.addWidget(self.btn_term_collapse)
        c_lay.addWidget(self.btn_term_focus)
        c_lay.addWidget(self.btn_clear)
        c_lay.addWidget(self.btn_reconnect)
        self.tabs.setCornerWidget(corner, Qt.TopRightCorner)
        # 角控件按内容自然高度（按钮 30px）参与布局，不要额外撑高标签栏；
        # 标签栏高度由 QSS 的 pageTabs 规则控制在 28px 左右。
        self._corner = corner

        layout = QVBoxLayout(self)
        # 顶部只留 2px：主标签栏和「命令行 / 文件」标签之间一条细缝即可，
        # 不能留出能再塞一排字的高度。
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.tabs, 1)

        # 全局快捷键：Ctrl+F 查找；End 回到底部（焦点在终端时由事件过滤器转发，这里兜住其它情况）
        self.short_find = QShortcut(QKeySequence("Ctrl+F"), self)
        self.short_find.setContext(Qt.WindowShortcut)
        self.short_find.activated.connect(self._toggle_find)
        # 工具行移除后，字号用 Ctrl+= / Ctrl+- 调整（命令行区）；
        # 两个区域也支持 Ctrl+滚轮：命令行区调终端字号，自然语言区调对话字号。
        self._term_font_px = 12
        self._chat_font_px = 9
        for seq, delta in (("Ctrl+=", 1), ("Ctrl+-", -1)):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(lambda _d=delta: self._set_terminal_font(self._term_font_px + _d))

        self.refresh_ai_profiles()
        self.apply_ai_state()

    # ------------------------------------------------ FinalShell 风格命令栏工具
    def _fill_history_menu(self) -> None:
        """历史弹层：最近执行过的命令，去重、倒序，点一下填回输入框。"""
        self.history_menu.clear()
        seen: set[str] = set()
        items: list[str] = []
        for c in reversed(getattr(self, "_history", [])):
            c = str(c)
            if c in seen:
                continue
            seen.add(c)
            items.append(c)
            if len(items) >= 40:
                break
        if not items:
            act = self.history_menu.addAction("（暂无历史命令）")
            act.setEnabled(False)
            return
        for c in items:
            label = c if len(c) <= 90 else c[:87] + "…"
            self.history_menu.addAction(label, lambda cmd=c: self._use_history_command(cmd))

    def _use_history_command(self, cmd: str) -> None:
        self.cmd_input.setText(cmd)
        self.cmd_input.setFocus()
        self.cmd_input.setCursorPosition(len(cmd))
        self._hist_idx = len(self._history)

    def _clear_terminal(self) -> None:
        # 清屏要丢弃还没落盘的队列，否则旧任务的下一段输出会在清屏后又冒出来
        self._chunk_timer.stop()
        self._chunk_pending.clear()
        self._chunk_pending_len = 0
        with self._chunk_backlog_cond:
            self._chunk_backlog = 0
            self._chunk_backlog_cond.notify_all()
        self._term_timer.stop()
        self._term_pending.clear()
        self._term_pending_len = 0
        with self._term_backlog_cond:
            self._term_backlog = 0
            self._term_backlog_cond.notify_all()
        self._term_log.clear()
        self._line_open = False
        try:
            self.term_emu.reset()
        except Exception:  # noqa: BLE001
            pass

    def _schedule_clipboard_clear(self, text: str) -> None:
        """复制终端输出到系统剪贴板后，按配置延时清空，减少敏感回显残留。"""
        try:
            seconds = int((self.store.data.get("ui") or {}).get("clipboard_clear_seconds", 30))
        except Exception:
            seconds = 30
        if seconds <= 0:
            return
        QTimer.singleShot(seconds * 1000, lambda: self._clear_clipboard_if_same(text))

    @staticmethod
    def _clear_clipboard_if_same(text: str) -> None:
        try:
            cb = QApplication.clipboard()
            if cb.text() == text:
                cb.setText("")
        except Exception:
            pass

    def _copy_terminal(self) -> None:
        try:
            text = self.term_stack.currentWidget().toPlainText()
            QApplication.clipboard().setText(text)
            self._schedule_clipboard_clear(text)
            self.message.emit("终端输出已复制到剪贴板（默认 30 秒后自动清空）")
        except Exception as exc:  # noqa: BLE001
            self.message.emit(f"复制失败：{exc}")

    def _scroll_term_bottom(self) -> None:
        w = self.term_stack.currentWidget()
        if isinstance(w, QTextEdit):
            w.moveCursor(QTextCursor.End)
            w.ensureCursorVisible()

    def _set_terminal_font(self, px: int) -> None:
        """调整命令行区字体大小：日志视图 / 命令输入 / 交互模拟器。

        自然语言指令输入框随对话区字号走（见 ``_set_chat_font``），不再跟着
        终端字号变，这样两个区域可以用 Ctrl+滚轮各自独立调整。
        """
        px = max(9, min(28, int(px)))
        self._term_font_px = px
        f = QFont("Consolas", px)
        self.out.setFont(f)
        self.cmd_input.setFont(f)
        try:
            self.term_emu.setFont(f)
        except Exception:  # noqa: BLE001
            pass
        self.message.emit(f"命令行字号已设为 {px}px")

    def _set_chat_font(self, px: int) -> None:
        """调整自然语言区字体大小：对话显示 / 指令输入框。"""
        px = max(9, min(28, int(px)))
        self._chat_font_px = px
        f = QFont("Microsoft YaHei UI", px)
        self.chat.setFont(f)
        self.nl_input.setFont(f)
        self.message.emit(f"自然语言字号已设为 {px}px")

    def _font_wheel_delta(self, event) -> int:
        """把滚轮位移折算成字号步长：向上放大、向下缩小，每格 1px。

        angleDelta().y() 通常为 ±120 的整数倍；触控板可能给出更小的值，
        只要方向明确就按一格算，避免一次滚好几号。返回 0 表示方向不明确。
        """
        try:
            dy = event.angleDelta().y()
        except Exception:  # noqa: BLE001
            return 0
        if dy > 0:
            return 1
        if dy < 0:
            return -1
        return 0

    @staticmethod
    def _display_font_pt(widget) -> int | None:
        """读取控件当前显示字号（pt）。

        主题 QSS 用 ``font-size: 13px`` 设初始字号，此时 ``pointSize()`` 是 -1、
        只有 ``pixelSize()`` 有值。首次滚轮若直接用内部默认值会导致反向跳变
        （例如首次下滚反而变大），因此按当前实际像素字号折算成 pt 作为基准。
        """
        f = widget.font()
        if f.pointSize() > 0:
            return f.pointSize()
        px = f.pixelSize()
        if px <= 0:
            return None
        try:
            dpi = QApplication.primaryScreen().logicalDpiY()
        except Exception:  # noqa: BLE001
            dpi = 96
        if not dpi or dpi < 1:
            dpi = 96
        return max(1, int(round(px * 72.0 / dpi)))

    def _handle_font_wheel(self, obj, event) -> bool:
        """Ctrl+滚轮：按鼠标所在区域调整对应字号；未按住 Ctrl 时放行滚动。

        命令行区：终端输出 / 交互模拟器 / 命令输入框；自然语言区：对话显示 /
        指令输入框。两个区域的字号彼此独立。返回 True 表示事件已消费。
        首次滚轮以控件当前显示字号为基准，避免与主题初始 px 字号间跳变。
        """
        if not (event.modifiers() & Qt.ControlModifier):
            return False
        term_targets = (
            self.out, self.out.viewport(),
            self.term_emu, self.term_emu.viewport(),
            self.cmd_input,
        )
        chat_targets = (self.chat, self.chat.viewport(), self.nl_input)
        if obj not in term_targets and obj not in chat_targets:
            return False
        step = self._font_wheel_delta(event)
        if step == 0:
            return True
        if obj in term_targets:
            base = self._display_font_pt(self.out) or self._term_font_px
            self._set_terminal_font(base + step)
        else:
            base = self._display_font_pt(self.chat) or self._chat_font_px
            self._set_chat_font(base + step)
        return True

    def _tool_upload(self) -> None:
        self.tabs.setCurrentWidget(self.files)
        self.files.upload_selected()

    def _tool_download(self) -> None:
        self.tabs.setCurrentWidget(self.files)
        self.files.download_selected()

    # ------------------------------------------------------------ 终端查找
    def _toggle_find(self) -> None:
        self._find_bar_open = not self._find_bar_open
        self.find_bar.setVisible(self._find_bar_open)
        if self._find_bar_open:
            self.find_input.setFocus()
            self.find_input.selectAll()
        else:
            self.cmd_input.setFocus()

    def _find_text(self, forward: bool) -> None:
        text = self.find_input.text()
        if not text:
            return
        w = self.term_stack.currentWidget()
        if not isinstance(w, QTextEdit):
            return
        flags = QTextDocument.FindFlags(0)
        if not forward:
            flags |= QTextDocument.FindFlag.FindBackward
        if not w.find(text, flags):
            # 到头了就从头/尾再找一次
            cur = w.textCursor()
            cur.movePosition(QTextCursor.Start if forward else QTextCursor.End)
            w.setTextCursor(cur)
            w.find(text, flags)

    def _close_find(self) -> None:
        if self._find_bar_open:
            self._toggle_find()

    # ---------------------------------------------------------- 收起输出 / 模型
    def _toggle_term_output(self) -> None:
        on = self._term_log.toggle()
        self.btn_term_collapse.setText("展开输出" if on else "收起输出")
        self.message.emit("已收起命令行输出，只显示执行过的命令" if on else "已展开命令行输出")

    def _toggle_chat_output(self) -> None:
        on = self._chat_log.toggle()
        self.btn_ai_collapse.setText("展开输出" if on else "收起输出")
        self.message.emit("已收起 AI 输出，只显示发过的指令" if on else "已展开 AI 输出")

    def refresh_ai_profiles(self) -> None:
        """从配置重建下拉；外部改了 servers.json 也会走到这里。"""
        combo = self.ai_model_combo
        profiles = self.store.ai_profiles() if hasattr(self.store, "ai_profiles") else []
        active = self.store.active_ai_id() if hasattr(self.store, "active_ai_id") else ""
        combo.blockSignals(True)
        combo.clear()
        for item in profiles:
            combo.addItem(str(item.get("name") or item.get("model") or "未命名"), item.get("id"))
        idx = combo.findData(active)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        if not profiles:
            combo.addItem("未配置模型", "")
        combo.blockSignals(False)
        combo.setEnabled(len(profiles) > 0)

    def _on_ai_profile_changed(self, index: int) -> None:
        if index < 0 or not hasattr(self.store, "set_active_ai"):
            return
        pid = self.ai_model_combo.itemData(index)
        if not pid:
            return
        rec = self.store.set_active_ai(pid)
        if rec is None:
            return
        self.apply_ai_state()
        label = f"{rec.get('name')}（{rec.get('model')}）"
        # 这里不再弹提示：输入行就在窗口底边，弹窗会挡住「发送给 AI」和输入框。
        # 模型名本身就显示在下拉框和 AI 区标题上，已经足够。
        self._log("AI", "切换模型", label)

    def _log(self, category: str, action: str, detail: str = "", result: str = "") -> None:
        """按主机 IP 记一条操作日志，并同步到全量 syslog；日志失败绝不影响会话。"""
        host = str(self.server.get("host") or "unknown")
        try:
            oplog.write(host, category, action, detail, result)
        except Exception:
            pass
        try:
            from . import syslog
            syslog.info("session", f"{category}/{action}", f"host={host} {detail} {result}".strip())
        except Exception:
            pass

    # -------------------------------------------------------------- AI 可用性
    def ai_configured(self) -> bool:
        """接口地址和模型名称都填了才算配好；缺任意一项自然语言区不可用。"""
        ai = getattr(self.store, "ai", None) or {}
        return bool(str(ai.get("base_url") or "").strip()) and bool(str(ai.get("model") or "").strip())

    def _set_ai_state(self, text: str, color: str = MUTED) -> None:
        """顶部状态文字只在按钮说不出话时才显示。

        「完成 / 已停止 / 失败 / 停止中」这些停止按钮上已经有了，状态栏再写
        一遍就是重复噪音；「运行中…」「第 2 轮 · 正在执行 …」这类过程信息才留。
        """
        text = str(text or "")
        if not text or text in (self.btn_stop.text(), "已完成", "已停止",
                               "完成", "失败", "停止中"):
            self.ai_state.clear()
            self.ai_state.setVisible(False)
            return
        self.ai_state.setText(text)
        self.ai_state.setStyleSheet(f"color:{color};")
        self.ai_state.setVisible(True)

    def apply_ai_state(self) -> None:
        """按 AI 配置切换自然语言区：未配置时整块置灰并给出提示。"""
        ready = self.ai_configured()
        self._ai_ready = ready
        self.chat_stack.setCurrentWidget(self.chat if ready else self.ai_blocked)
        self.nl_input.setEnabled(ready)
        if ready:
            self.nl_input.setPlaceholderText(NL_PLACEHOLDER)
            if self.ai_state.text() == "未配置":
                self._set_ai_state("")
        else:
            self.nl_input.clear()
            self.nl_input.setPlaceholderText("大模型未配置，暂不可用")
            self._set_ai_state("未配置")
        self.btn_stop.setProperty("dim", not ready)
        self.btn_stop.style().unpolish(self.btn_stop)
        self.btn_stop.style().polish(self.btn_stop)
        self._set_agent_controls(self._agent_ui_state)

    # ------------------------------------------------------------------ 布局
    def _shell_cwd(self) -> str:
        """命令行当前所在目录（未连接时为空串）。"""
        if not (self.connected and self.session):
            return ""
        return str(getattr(self.session, "cwd", "") or "")

    def _on_tab_changed(self, index: int) -> None:
        """切到「文件」页时，远程栏默认定位到命令行当前所在文件夹。"""
        if self.tabs.widget(index) is self.files:
            self._sync_files_to_cwd()

    def resizeEvent(self, event) -> None:  # noqa: N802
        """左侧导航能拖到半屏，右侧变窄时按宽度收掉次要信息，别把标签挤没。

        实测「地址 + 状态 + 四个按钮」这套角控件约 442px，两个标签约 184px，
        右侧窄于 660px 就会互相压住。逐级收：先收地址，再收「收起输出」。
        """
        super().resizeEvent(event)
        w = event.size().width()
        if hasattr(self, "target_label"):
            self.target_label.setVisible(w >= 660)
        if hasattr(self, "btn_term_collapse") and self.kind != "windows":
            self.btn_term_collapse.setVisible(w >= 520)
        # 交互中的全屏程序要跟着窗口一起改尺寸，否则画面错位
        self._resize_interactive_term()

    def _sync_files_to_cwd(self) -> None:
        """把「文件」页的远程栏对齐到命令行当前目录（连接成功时也走这里）。"""
        self.files.follow_shell(self._shell_cwd())

    def _main_split(self):
        """拿到主窗口的左侧/右侧分隔器（收藏起来方便全屏时一并收起左侧列表）。"""
        win = self.window()
        split = getattr(win, "split", None)
        if split is not None and hasattr(split, "collapse_sidebar"):
            return split
        return None

    def _collapse_sidebar_for_focus(self) -> None:
        """全屏时收起左侧列表，把宽度全让给会话区域。"""
        split = self._main_split()
        if split is None:
            return
        self._sidebar_was_open = not split.collapsed
        if self._sidebar_was_open:
            split.collapse_sidebar()

    def _restore_sidebar_after_focus(self) -> None:
        """还原布局时把左侧列表恢复成进全屏前的样子（本来就收起的就保持收起）。"""
        split = self._main_split()
        if split is not None and self._sidebar_was_open:
            split.expand_sidebar()
        self._sidebar_was_open = False

    def toggle_focus(self, which: str) -> None:
        """区域全屏：which 取 'term' 命令行 / 'ai' 自然语言 / 其它 表示还原。"""
        if self._focus == which:
            which = ""
        entering = bool(which) and not self._focus
        if entering:
            self._split_sizes = list(self.split.sizes())
            self._collapse_sidebar_for_focus()
        self._focus = which
        self._term_view.setVisible(which != "ai")
        self._ai_box.setVisible(which != "term")
        if which == "term":
            self.split.setSizes([1, 0])
        elif which == "ai":
            self.split.setSizes([0, 1])
        else:
            self.split.setSizes(self._split_sizes or [470, 300])
            self._restore_sidebar_after_focus()
        self.btn_term_focus.setText("还原布局" if which == "term" else "终端全屏")
        self.btn_ai_focus.setText("还原布局" if which == "ai" else "AI 全屏")

    def _toggle_terminal_focus(self) -> None:
        """双击 Ctrl：终端显示区 <-> 命令输入框之间来回切焦点。"""
        if self.cmd_input.hasFocus():
            w = self.term_emu if (self._interactive_mode and self._inter_use_emu) else self.out
            w.setFocus()
        else:
            self.cmd_input.setFocus()

    # ------------------------------------------------------------------ 输出
    @property
    def _line_open(self) -> bool:
        """兼容旧调用点：进度行尾窗口是否停在未换行的半行。"""
        return self._progress.line_open

    @_line_open.setter
    def _line_open(self, value) -> None:
        self._progress.reset()

    def append_html(self, html: str, keep: bool = False) -> None:
        """``keep=True`` 的片段在「收起输出」时仍然保留（命令 / 用户指令）。"""
        # 非进度输出会改变日志末尾的 block 布局，行尾窗口必须作废重建。
        self._progress.reset()
        self._term_log.append(html, keep)

    def _emit_output(self, text: str) -> None:
        """后台线程的输出入口：Qt 信号队列有上限，满了就等 UI 消化。

        ``chunk_out`` 是 queued signal，UI 排版慢时未处理的 Python 字符串会堆在
        Qt 事件队列里，不归 ``_chunk_pending`` 管。uv / hf 这类长时间高频输出
        能把进程内存吃光，表现为 ``_collect`` 的 ``buf += chunk`` 抛 MemoryError。
        这里在投递前记账、超阈值阻塞，直到 UI 的 ``_flush_chunks`` 回报已落盘。
        """
        if not text:
            return
        with self._chunk_backlog_cond:
            while self._chunk_backlog >= CHUNK_BACKLOG_MAX:
                self._chunk_backlog_cond.wait(timeout=0.05)
            self._chunk_backlog += len(text)
        self.chunk_out.emit(text)

    def _queue_chunk(self, text: str) -> None:
        """普通命令输出入队，等待主线程批量落盘（槽在 UI 线程执行）。"""
        if not text:
            return
        self._chunk_pending.append(text)
        self._chunk_pending_len += len(text)
        if self._chunk_pending_len >= CHUNK_PENDING_MAX:
            self._flush_chunks()
        elif not self._chunk_timer.isActive():
            self._chunk_timer.start()

    def _flush_chunks(self) -> None:
        """把攒下的输出一次性交给 append_output，大幅减少 insertHtml 次数。"""
        self._chunk_timer.stop()
        if not self._chunk_pending:
            return
        text = "".join(self._chunk_pending)
        self._chunk_pending.clear()
        self._chunk_pending_len = 0
        try:
            self.append_output(text)
        finally:
            # 这段已经离开 Qt 队列，释放后台线程的等待名额
            with self._chunk_backlog_cond:
                self._chunk_backlog = max(0, self._chunk_backlog - len(text))
                self._chunk_backlog_cond.notify_all()

    def _emit_term_output(self, text: str) -> None:
        """交互输出也做背压：top / tail -f 长时间高频刷新同样会撑爆 Qt 队列。"""
        if not text:
            return
        with self._term_backlog_cond:
            while self._term_backlog >= CHUNK_BACKLOG_MAX:
                self._term_backlog_cond.wait(timeout=0.05)
            self._term_backlog += len(text)
        self.chunk_term.emit(text)

    def _queue_term_chunk(self, text: str) -> None:
        """交互输出同样批量落盘：tail -f 之类持续输出也会拖死界面。"""
        if not text:
            return
        self._term_pending.append(text)
        self._term_pending_len += len(text)
        if self._term_pending_len >= CHUNK_PENDING_MAX:
            self._flush_term_chunks()
        elif not self._term_timer.isActive():
            self._term_timer.start()

    def _flush_term_chunks(self) -> None:
        self._term_timer.stop()
        if not self._term_pending:
            return
        text = "".join(self._term_pending)
        self._term_pending.clear()
        self._term_pending_len = 0
        try:
            self._feed_term(text)
        finally:
            with self._term_backlog_cond:
                self._term_backlog = max(0, self._term_backlog - len(text))
                self._term_backlog_cond.notify_all()

    def append_output(self, text: str) -> None:
        """写入终端输出（``\\r`` 进度条按 FinalShell 语义原地刷新，不刷屏）。

        docker pull / ``hf download`` / wget / curl / rsync / pip / apt 的进度条靠
        ``\\r`` 反复重绘同一行。这里维护一小段行尾窗口，每块输出最多重写窗口一次：
        用户看到的是持续更新的那一行，而不是几万行「Downloading bytes: ...」。

        * ``\\r\\n`` 只算一次换行，行首 bracketed-paste 的收尾回车不造空行；
        * ``ESC[2K`` / ``ESC[K`` / ``ESC[nA`` 按终端语义擦行与移行；OSC 串丢弃；
        * SGR 颜色保留，``\\b`` 只擦当前帧最后一个字符，不让 spinner 留下乱码；
        * 跨 chunk 的窗口由 ``_progress`` 维护，下一块的 ``\\r`` 会覆盖上一帧。
        """
        if not text:
            return
        if self._term_log.full.isEmpty():
            self._progress.reset()
        for kind, count, payload in progress_ops(text, self._progress):
            html = self._renderer.html(payload)
            if kind == "append":
                # 纯追加只落新增片段：一行几百 KB 的 base64 图片数据
                # 不再每来一个 chunk 就整段重写、重新布局。
                self._term_log.append(html)
            else:
                self._term_log.rewrite_tail(count, html)

    def rewrite_last_line(self, html: str) -> None:
        """清空当前最后一行，再把 html 写回去（标题栏式原地刷新）。"""
        self._term_log.rewrite_last_line(html)

    def append_line(self, text: str, color: str = "", prefix: str = "") -> None:
        body = html_ws(text)
        tone = color or theme.current()["TERM_FG"]
        self.append_html(f'<span style="color:{tone};">{escape(prefix)}{body}</span><br/>')

    def append_info(self, text: str) -> None:
        self.append_line(f"[{text}]", MUTED)

    def append_cmd(self, text: str) -> None:
        # 列目录命令的输出要给文件名补色（无 ANSI 时才生效）
        self._renderer.listing_hint = is_listing_command(text)
        self.append_html(f'<span style="color:{ACCENT};font-weight:600">$ {escape(text)}</span><br/>',
                         keep=True)
        self._log("命令", "执行", text)

    # ------------------------------------------------------------------ 连接
    def apply_server(self, srv: dict | None) -> bool:
        """把配置里的最新记录合并进这个页面，返回是否有变化。

        页面在构造时复制了一份 server 快照。用户随后在「编辑服务器」里改了
        密码或端口，如果不把新值同步进来，双击已经打开的标签页会拿着旧密码
        重连——于是出现「测试连接成功、双击登录失败」：测试验的是对话框里刚
        输入的新密码，登录用的却是页面里的旧快照。
        """
        if not isinstance(srv, dict) or not srv:
            return False
        changed = False
        for key in ("name", "group", "host", "port", "username", "system",
                    "remember", "note"):
            if key in srv and srv.get(key) != self.server.get(key):
                self.server[key] = srv.get(key)
                changed = True
        pwd = srv.get("password")
        if pwd:
            if pwd != self.server.get("password"):
                self.server["password"] = pwd
                changed = True
        elif srv.get("remember") is False and self.server.get("password"):
            # 明确取消「记住密码」：页面里残留的那份也不要再用
            self.server["password"] = ""
            changed = True
        if srv.get("id"):
            self.server["id"] = srv["id"]
        if changed:
            self._update_prompt()
        return changed

    def _sync_server_from_store(self) -> None:
        """连接前再读一次配置，别用可能已经过期的快照。"""
        sid = self.server.get("id")
        if not sid or self.store is None:
            return
        try:
            latest = self.store.get(sid)
        except Exception:  # noqa: BLE001
            latest = None
        if latest:
            self.apply_server(latest)

    def _cancel_connect(self, why: str) -> None:
        """首次登录要补用户名/密码时用户点了取消。"""
        self.connecting = False
        self.state_label.setText("● 已取消")
        self.state_label.setStyleSheet(f"color:{WARN};")
        self.append_info(f"{why}，连接已取消")
        self.message.emit(f"{why}，连接已取消")

    def connect_server(self) -> None:
        # 已经在连 / 已经连上就什么都不做：页面构造时会挂一个 80ms 的自动连接，
        # 「复制标签」又会在建页后立刻手动连一次；两路都放行就会对同一页面建两条
        # SSH 会话，表现为终端里「准备连接」「连接成功」各打印两遍，旧会话还会泄漏。
        timer = getattr(self, "_auto_connect_timer", None)
        if timer is not None:
            timer.stop()
        if self.connecting or self.connected:
            return
        self._sync_server_from_store()
        host = self.server.get("host", "")
        kind = str(self.server.get("system") or "").lower()
        if kind not in ("linux", "windows", "local"):
            kind = ""
        port = int(self.server.get("port") or 0)
        if port <= 0:
            # Windows 类型不填端口时自动用远程桌面默认端口；本机不需要端口
            port = 3389 if kind == "windows" else (0 if kind == "local" else 22)

        # 本机命令行：用当前登录用户，不需要密码，也不弹提问框
        if kind == "local":
            import getpass
            user = str(self.server.get("username") or "").strip() or getpass.getuser()
            self.server["username"] = user
            pwd = ""
            self.server["password"] = ""
        else:
            # 用户名和密码都可以在新建时留空：第一次登录问一次，连上后写回配置
            user = str(self.server.get("username") or "").strip()
            if not user:
                default_user = "Administrator" if kind == "windows" else "root"
                text, ok = QInputDialog.getText(
                    self, "输入用户名",
                    f"{host} 的登录用户名（连上后会记住，下次不用再输）：",
                    text=default_user,
                )
                if not ok:
                    self._cancel_connect("未输入用户名")
                    return
                user = (text or "").strip()
                if not user:
                    self._cancel_connect("用户名为空")
                    return
                self.server["username"] = user

            pwd = self.server.get("password") or ""
            if not pwd:
                text, ok = QInputDialog.getText(
                    self, "输入密码", f"{user}@{host} 的密码（连上后会记住）：",
                    QLineEdit.Password,
                )
                if not ok:
                    self._cancel_connect("未输入密码")
                    return
                pwd = text
                self.server["password"] = pwd

        self.connecting = True
        self.state_label.setText("● 连接中…")
        self.state_label.setStyleSheet(f"color:{WARN};")
        self.state_changed.emit("connecting")
        self.append_info(f"准备连接 {user}@{host}:{port} …")
        if self.kind == "windows":
            # 命令行页已被远程桌面页替换，进度写到聊天区才看得见
            self._chat_line("info", f"正在连接 {user}@{host}:{port} …")
        self._log("连接", "开始", f"{user}@{host}:{port}")
        self._used_pwd = pwd          # 记住这次用的密码，认证失败时好比对配置
        legacy = bool(self.server.get("legacy_sha1")) if isinstance(self.server, dict) else False
        keypath = str(self.server.get("key_path") or "") if isinstance(self.server, dict) else ""
        keypass = str(self.server.get("key_passphrase") or "") if isinstance(self.server, dict) else ""
        task = BackgroundTask(open_connection, host, port, user, pwd, self.store, kind,
                              legacy, keypath, keypass)
        self._task = task
        task.done.connect(self._on_connected)
        task.failed.connect(self._on_connect_failed)
        task.start()

    def _on_connected(self, payload) -> None:
        sess, info, hostinfo = payload
        self.session = sess
        self.hostinfo = hostinfo
        self.kind = "windows" if getattr(sess, "system", "linux") == "windows" else "linux"
        self.connected = True
        self.connecting = False
        self._auth_retried = False
        self.state_changed.emit("online")
        self._log("连接", "成功", f"系统={self.kind}", str(info or "")[:200])
        self.server["password"] = getattr(sess, "password", "")
        self.state_label.setText("● 已连接")
        self.state_label.setStyleSheet(f"color:{OK};")
        if self.kind == "windows":
            self._setup_windows_ui(hostinfo, info)
            self._chat_line(
                "info",
                f"已连接 {self.server.get('username')}@{self.server.get('host')}"
                f"（远程桌面端口 {getattr(sess, 'rdp_port', 3389)}）")
        else:
            self._restore_linux_tabs()
            self.append_info("连接成功")
            # 「[判定] 按服务器类型直接连接（Linux · 端口 22）（用时 1.6s）」这类
            # 内部判定过程不再占用聊天区，只写进按 IP 的操作日志。
            note = getattr(sess, "host_note", "")
            secs = getattr(sess, "connect_seconds", 0.0)
            if note:
                self._log("连接", "判定", f"{note}（用时 {secs:.1f}s）")
            # 不再把 uname/hostname/whoami/pwd 这类诊断信息打印到命令行（系统、主机名、
            # 当前用户已在顶部状态栏和提示符里展示，多余且刷屏）。
        # 记住这次用的账号密码：新建时留空的，第一次登录填完就保存下来
        remember = bool(self.server.get("remember", True))
        sid = self.server.get("id")
        if (sid and sid != "local" and not self.ephemeral
                and self.store is not None):
            try:
                self.store.save_credentials(
                    sid, self.server.get("username", ""),
                    getattr(sess, "password", ""), remember)
            except Exception:  # noqa: BLE001
                pass
        self._update_prompt()
        if self.kind == "linux":
            self.cmd_input.setFocus()
        self.message.emit(f"{self.server.get('name')} 已连接")
        self._sync_files_to_cwd()
        # 复制标签：连上后自动切到源会话所在目录。用 _exec 走正常命令通道，
        # 结束标记会带回真实的 cwd，提示符与文件栏随之更新；只执行一次。
        startup = self._startup_cmd
        self._startup_cmd = ""
        if startup and self.kind == "linux":
            QTimer.singleShot(0, lambda cmd=startup: self._exec(cmd))

    def _setup_windows_ui(self, hostinfo, info: str, preview: bool = False) -> None:
        """Windows 主机：把「命令行」页换成「远程桌面」页，并说明为什么。

        ``preview=True`` 表示「打开会话时就知道类型是 Windows」：还没连接、也没
        判定结果，只把界面切成远程桌面，避免先露出一个用不上的 Linux 命令行页。
        """
        self.kind = "windows"
        if preview:
            self._chat_line("info", "Windows 服务器：直接进入远程桌面，正在确认连接…")
            self.state_label.setText("● 连接中…")
        else:
            note = getattr(self.session, "host_note", "")
            if hostinfo is not None:
                basis = hostinfo.summary()
            else:
                basis = note or "按端口判定"
            secs = getattr(self.session, "connect_seconds", 0.0)
            self.append_line(f"[Windows 主机] {basis}（用时 {secs:.1f}s）", ACCENT)
            self.append_line(
                "[模式] 这台机器没有可用的 SSH 服务，已切换为「远程桌面 + 共享文件」模式："
                "远程桌面用来操作，文件页用管理员共享（C$ / D$）实现上传下载与拖拽。", MUTED)
            if info:
                self.append_line(f"[环境] {info}", MUTED)
            if hostinfo is not None and hostinfo.port_advice():
                self.append_line(f"[端口] {hostinfo.port_advice()}", WARN)
            file_error = getattr(self.session, "file_error", "")
            if file_error:
                self.append_line(f"[文件共享不可用] {file_error}", WARN)
                self.append_line("　└ 远程桌面仍然可用；文件页会在连上共享后才工作。", MUTED)
            self.append_html("<br/>")
            self.append_line("命令行输入框在这台机器上用不了，请使用上方标签页操作。", MUTED)
            self.append_html("<br/>")
        # 终端专用按钮在这里没有意义
        self.btn_term_focus.setVisible(False)
        self.btn_term_collapse.setVisible(False)
        self.btn_clear.setText("清空日志")
        idx = self.tabs.indexOf(self._term_box)
        if idx >= 0:
            self.tabs.removeTab(idx)
        if self.rdp_panel is None:
            self.rdp_panel = RdpPanel(self.server, lambda: self.session if self.connected else None)
            self.rdp_panel.status.connect(self.message)
        if self.tabs.indexOf(self.rdp_panel) < 0:
            self.tabs.insertTab(0, self.rdp_panel, "远程桌面")
        self.tabs.setCurrentIndex(0)
        self.rdp_panel.refresh_info()
        self._update_prompt()
        if not preview:
            QTimer.singleShot(4000, self._nudge_rdp)

    def _restore_linux_tabs(self) -> None:
        """从 Windows 模式切回普通模式（重新连接另一台 Linux 机器时）。"""
        self.btn_term_focus.setVisible(True)
        self.btn_term_collapse.setVisible(True)
        self.btn_clear.setText("清屏")
        if self.rdp_panel is not None:
            idx = self.tabs.indexOf(self.rdp_panel)
            if idx >= 0:
                self.tabs.removeTab(idx)
        if self.tabs.indexOf(self._term_box) < 0:
            self.tabs.insertTab(0, self._term_box, "命令行")
        self.tabs.setCurrentIndex(0)

    def _nudge_rdp(self) -> None:
        """连上 Windows 后不硬拉窗口，只在状态区提示一下，避免抢焦点。"""
        if self.connected and self.kind == "windows" and self.rdp_panel is not None:
            self.append_info("点「打开远程桌面」即可登录；文件可直接拖进「文件」页上传。")

    def _on_connect_failed(self, msg: str) -> None:
        self.connected = False
        self.connecting = False
        # 认证失败时先怀疑自己拿的是旧密码：配置里已经换成新的了，就用新的
        # 自动补连一次。这样「编辑里改了密码点保存 → 双击」不必手动重开标签。
        if not self._auth_retried and _auth_failed_text(msg):
            latest = None
            sid = self.server.get("id")
            if sid and self.store is not None:
                try:
                    latest = self.store.get(sid)
                except Exception:  # noqa: BLE001
                    latest = None
            new_pwd = (latest or {}).get("password") or ""
            if new_pwd and new_pwd != self._used_pwd:
                self._auth_retried = True
                self.append_info("配置里的密码已更新，按新密码重试一次…")
                self.connect_server()
                return
        self.state_changed.emit("offline")
        self.state_label.setText("● 连接失败")
        self.state_label.setStyleSheet(f"color:{DANGER};")
        self.append_line("连接失败：" + msg, DANGER)
        if _auth_failed_text(msg):
            self.append_line(
                "　└ 密码是登录时从本地配置读取的，与「测试连接」输入框的内容无关。"
                "若刚在编辑框里改过密码，请点「保存」后再连接；"
                "右键这条连接 → 编辑，也能直接改密码。", MUTED)
        if self.kind == "windows":
            # 命令行页已经换掉了，失败原因也要让用户在聊天区看得到
            self._chat_line("warn", "连接失败：" + msg)
        self.message.emit("连接失败：" + msg)
        self._log("连接", "失败", msg[:300])

    def reconnect(self) -> None:
        self.disconnect(silent=True)
        self._chat_log.clear()
        self._log("连接", "重新连接")
        self.connect_server()

    def disconnect(self, silent: bool = False) -> None:
        if self._agent:
            self._agent.cancel()
        self._pwd_answer = None
        self._pwd_event.set()          # 放掉可能在等密码的后台线程
        if self.session:
            self.session.close()
        self.session = None
        self.connected = False
        self.connecting = False
        self.state_changed.emit("offline")
        self._reset_interactive()
        self.state_label.setText("● 未连接")
        self.state_label.setStyleSheet(f"color:{WARN};")
        if not silent:
            self.append_info("已断开连接")
        self._log("连接", "断开", "silent" if silent else "用户操作")

    def _check_alive(self) -> None:
        """后台探活：UI 显示已连接但真实的 SSH 通道已不在时，把状态纠正过来。

        典型触发：用户在常驻 shell 顶层敲了 ``exit`` / ``logout`` 导致 shell 退出、
        通道被服务器关闭，但界面还停在「已连接」——这会误导后续操作。
        """
        if not self.connected or self.connecting:
            return
        sess = self.session
        if not isinstance(sess, SSHSession):
            return
        try:
            alive = sess.alive
        except Exception:        # noqa: BLE001 - 任何异常都按已断开处理
            alive = False
        if not alive:
            self._on_connection_lost()

    def _on_connection_lost(self) -> None:
        """真实连接已断（远端关闭通道 / 常驻 shell 退出），但 UI 仍显示已连接时纠正。"""
        if not self.connected:
            return
        self.connected = False
        self.connecting = False
        self._reset_interactive()
        self.state_changed.emit("offline")
        self.state_label.setText("⚠ 连接已断开")
        self.state_label.setStyleSheet(f"color:{WARN};")
        self._update_prompt()
        self.append_line(
            "连接已断开：远端 shell 已退出或服务器关闭了通道。点击右上「重新连接」即可恢复。",
            DANGER)
        self.append_html("<br/>")
        self._log("连接", "断开", "远端通道已关闭（UI 探活发现）")

    # ------------------------------------------------------------------ 命令
    def _update_prompt(self) -> None:
        if self.kind == "windows":
            host = self.server.get("host", "")
            user = self.server.get("username", "")
            text = f"{user}@{host}"
            computer = getattr(self.session, "computer", "") if self.session else ""
            if computer and computer != host:
                text += f"（{computer}）"
            self.target_label.setText(text + " · Windows")
            return
        cwd = self.session.cwd if self.session else "~"
        if cwd and len(cwd) > 34:
            parts = cwd.split("/")
            cwd = ".../" + "/".join(parts[-2:]) if len(parts) > 2 else cwd
        login_user = self.server.get("username", "")
        # 以 shell 里的真实用户为准：su mysql 之后这里就应该是 mysql，而不是登录账号
        user = (getattr(self.session, "user", "") if self.session else "") or login_user
        host = self.server.get("host", "")
        mark = "#" if user == "root" else "$"
        text = f"{user}@{host}:{cwd}{mark}"
        # conda 环境按每条命令带回的真实状态显示，和 FinalShell 一样放在提示符最前面。
        # ssh_session 只在「当前 shell 真的初始化了 conda」时才写入 conda_env，
        # 所以 su 到没跑 conda init 的 root 后这里会自动消失，不需要额外判断用户。
        env = (getattr(self.session, "conda_env", "") if self.session else "") or ""
        if env.strip():
            text = f"({env.strip()}) {text}"
        self.prompt_label.setText(text)

        target = f"{login_user}@{host}:{self.server.get('port')}"
        if user and user != login_user:
            target += f" → {user}"
        self.target_label.setText(target)

    def _guard_shell_exit(self, text: str) -> bool:
        """拦截在常驻 shell 顶层直接敲 ``exit`` / ``logout``。

        整条命令恰好就是 ``exit`` 或 ``logout`` 时（不含管道、参数、复合命令），弹确认框：
        登出会直接断开 SSH，多数时候用户其实是想退出 top / vim 这类交互程序。
        处于提权 / 子 shell（``elevated`` 为真）时放行——那时 exit 是退回原账号的正确方式。

        返回 True 表示已拦截（本次输入作废），False 表示放行。
        """
        t = text.strip()
        if t not in ("exit", "logout"):
            return False
        sess = self.session
        if sess is None or getattr(sess, "elevated", ""):
            return False
        ans = QMessageBox.question(
            self, "确认断开连接",
            "在常驻 shell 顶层执行 exit / logout 会直接登出并断开 SSH 连接"
            "（丢失当前目录、环境变量与提权状态）。\n\n"
            "如果是想退出 vim / top 这类交互程序，请勿在这里输入 exit（会被程序当成文本）：\n"
            "  • vim / vi：按 Ctrl+C 或点「结束交互」会代发 Esc :q! 强制退出；"
            "要保存后退出请在 vim 里输入 :wq 回车\n"
            "  • top / less / more：按 q，或按 Ctrl+C / 点「结束交互」\n"
            "  • 其它交互程序：按 Ctrl+C 结束交互后即可回到命令行\n\n"
            "如果确实要断开 SSH 连接，请点「是」。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return ans != QMessageBox.StandardButton.Yes

    def _on_run_button(self) -> None:
        """「执行 / 停止」按钮：命令执行中永远是中断，不受输入框残留文字影响。"""
        if getattr(self, "_cmd_running", False) and not self._interactive_mode:
            self._interrupt_command()
            return
        self._run_from_input()

    def _send_line_to_running(self, text: str) -> None:
        """把输入框的一行回答送进正在执行的前台程序（如 conda 的 Proceed ([y]/n)?）。

        真实 SSH 终端里，命令跑着时敲 y 回车是回答程序提示，不是中断；这里对齐该语义。
        中断仍由「停止」按钮、Ctrl+C 或空回车触发。
        """
        sess = self.session
        fn = getattr(sess, "send_to_running", None) if sess else None
        if callable(fn):
            try:
                if bool(fn(text)):
                    return
            except Exception as exc:  # noqa: BLE001
                self.append_line("发送失败：" + str(exc), DANGER)
                return
        # 不支持向运行中命令送输入的会话（旧会话 / 测试桩）：保持原来的中断行为
        self._interrupt_command()

    def _run_from_input(self) -> None:
        # 命令执行期间：输入框有内容时把它作为回答送进前台程序，而不是中断；
        # 空回车 / Ctrl+C / 点「停止」才中断当前命令。
        if getattr(self, "_cmd_running", False) and not self._interactive_mode:
            raw = self.cmd_input.text()
            if raw.strip():
                self.cmd_input.clear()
                self._send_line_to_running(raw)
                return
            self._interrupt_command()
            return
        text = self.cmd_input.text().strip()
        self.cmd_input.clear()
        if not text:
            if self._interactive_mode:
                # 交互程序里空行也是有效按键（回车），照常透传
                self._send_interactive_line("")
            else:
                # 普通命令行空回车：像真实 shell 一样在上方终端另起一行提示符，
                # 不再「按了没反应」。不入历史、不落操作日志。
                self.append_html(
                    f'<span style="color:{ACCENT};font-weight:600">$ </span><br/>',
                    keep=True)
            return
        self._history.append(text)
        self._hist_idx = len(self._history)
        if self._interactive_mode:
            self._send_interactive_line(text)
            return
        self._dispatch_command(text)

    def _dispatch_command(self, text: str) -> None:
        """把一条已取好的命令按「手动输入」方式原样执行。

        命令行输入框和自然语言输入框里的命令直通共用这条链路：危险确认、交互
        识别、密码处理、普通执行都在这里，保证两条入口行为一致、命令一字不改。
        """
        if self.kind == "windows":
            self.append_cmd(text)
            self.append_line(WIN_NO_SHELL, WARN)
            self.append_html("<br/>")
            return
        if not self.connected or not self.session:
            self.append_line("尚未连接服务器，请先等待连接成功或点击重新连接。", WARN)
            return
        # 顶层常驻 shell 里敲 exit / logout 会直接登出并断开 SSH，几乎都不是本意；
        # 想退出 top / vim 这类交互程序应在对应程序里用 q / :q 等，不是在这里输 exit。
        if self._guard_shell_exit(text):
            return
        self.append_cmd(text)
        kind = interactive_kind(text)
        if kind == "flood":
            # 纯输出洪水没有任何交互价值，接进来只会把界面刷死
            self.append_line(f"[已拦截] {interactive_reason(text)}", WARN)
            self.append_html("<br/>")
            return
        if kind:
            self._exec_interactive(text, kind)
            return
        if password_reason(text):
            self._exec_with_password(text)
            return
        self._exec(text)

    # ------------------------------------------------------------------ 批量
    def _batch_pages(self) -> list:
        """能参与批量的会话：已打开且已连接的（排除只有远程桌面的 Windows 主机）。"""
        pages: list = []
        source = getattr(self, "batch_source", None)
        if callable(source):
            try:
                pages = [p for p in source() if isinstance(p, SessionPage)]
            except Exception:  # noqa: BLE001
                pages = []
        if self not in pages:
            pages.insert(0, self)
        return [p for p in pages if getattr(p, "connected", False) and p.kind != "windows"]

    def _fill_batch_menu(self) -> None:
        """下拉里的目标按「全部已打开 / 同组」两类，数量随会话变化。"""
        menu = self._batch_menu
        menu.clear()
        pages = self._batch_pages()
        group = str(self.server.get("group") or "默认")
        same = [p for p in pages if str(p.server.get("group") or "默认") == group]
        act_all = menu.addAction(f"所有已打开的会话（{len(pages)} 台）")
        act_all.triggered.connect(lambda: self.run_batch(pages))
        act_group = menu.addAction(f"同组「{group}」（{len(same)} 台）")
        act_group.triggered.connect(lambda: self.run_batch(same))
        act_group.setEnabled(bool(same))
        if len(pages) <= 1:
            menu.addSeparator()
            item = menu.addAction("目前只有这一个已连接的会话")
            item.setEnabled(False)

    def _run_batch_default(self) -> None:
        self.run_batch(self._batch_pages())

    def run_batch(self, targets, cmd: str | None = None) -> int:
        """把命令发到多台会话，返回实际发出的台数。"""
        cmd = (self.cmd_input.text() if cmd is None else str(cmd or "")).strip()
        if not cmd:
            self.message.emit("批量执行：先在输入框里写好要执行的命令")
            return 0
        if self._interactive_mode:
            self.message.emit("当前在交互模式，先「结束交互」再批量执行")
            return 0
        pages = [p for p in targets
                 if getattr(p, "connected", False) and getattr(p, "kind", "") != "windows"]
        if not pages and self.connected and self.kind != "windows":
            pages = [self]
        if not pages:
            self.message.emit("批量执行：没有已连接的会话")
            return 0
        if is_dangerous(cmd):
            ret = QMessageBox.question(
                self, "批量执行高危命令",
                f"这条命令会在 {len(pages)} 台服务器上执行：\n\n{cmd}\n\n确定继续？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ret != QMessageBox.Yes:
                return 0
        self.cmd_input.clear()
        self._history.append(cmd)
        self._hist_idx = len(self._history)
        sent = 0
        for page in pages:
            try:
                # 批量是显式动作：目标页即便处于「收起输出」也要把结果露出来，
                # 否则用户会看到「只显示了命令、没有结果」（结果被收起态挡住）。
                if getattr(page, "_term_log", None) is not None:
                    page._term_log.set_collapsed(False)
                    btn = getattr(page, "btn_term_collapse", None)
                    if btn is not None:
                        btn.setText("收起输出")
                page.append_cmd(cmd)
                page._log("批量", "执行", cmd)
                page._exec(cmd, force=True)
                sent += 1
            except Exception as exc:  # noqa: BLE001
                page.append_line(f"[批量] 未能执行：{exc}", WARN)
        if sent > 1:
            self.message.emit(f"已把命令发到 {sent} 个会话")
        return sent

    def _interrupt_busy_for_user(self) -> bool:
        """会话被占用时，中断当前命令并把控制权交还给用户。

        返回 True 表示确实发出了中断、调用方可以继续执行新命令；False 表示没法中断
        （例如测试里的假会话没有中断能力），调用方应保持原来的「本次输入已取消」。

        两件事缺一不可：
          1. 取消正在运行的 AI 任务——否则它会在当前命令返回后继续发下一条，重新抢占会话；
          2. 给 pty 发 Ctrl+C 并置中断标志——``cancel()`` 只在命令之间检查，
             正阻塞在 ``_collect`` 里的那条命令收不到，必须真的打断它才能释放 ``_lock``。
        """
        interrupted = False
        if self._agent and self._agent.is_alive():
            self._agent.cancel()
            self._stop_requested = True
            self._set_agent_controls("stopping")
            interrupted = True
        sess = self.session
        fn = getattr(sess, "interrupt_current", None) if sess else None
        if callable(fn):
            try:
                if fn():
                    interrupted = True
            except Exception:
                pass
        return interrupted

    def _exec(self, cmd: str, ai_context: bool = False, force: bool = False) -> None:
        sess = self.session
        if not sess:
            return
        if getattr(sess, "busy", False) and not force:
            if self._interrupt_busy_for_user():
                self.append_line("上一条命令还没返回，已中断并让其退出，正在执行本次命令。", WARN)
            else:
                self.append_line("上一条命令还没返回，本次输入已取消。若卡在交互式命令，"
                                 "请点右上「重新连接」。", WARN)
                return
        task = BackgroundTask(sess.run, cmd, CMD_TOTAL_TIMEOUT, self._emit_output,
                              **_idle_timeout_kw(sess.run))
        self._task = task
        task.done.connect(self._after_exec)
        task.failed.connect(self._on_task_failed)
        self._set_cmd_running(True)
        task.start()

    def _set_cmd_running(self, running: bool) -> None:
        """普通命令执行期间把「执行」变成可点的红色「停止」，给出中断入口。

        交互模式有独立的「中断」按钮，AI 有自己的「停止」，都不要被这里改动；只有
        底部这条命令栏在跑普通命令时才切换。批量 / AI 代理发起的命令最终也走 _exec，
        但那些页面同样受益——长命令跑到一半都能就地打断。
        """
        self._cmd_running = bool(running)
        if self._interactive_mode:
            return
        if running:
            self.btn_run.setText("停止")
            self.btn_run.setToolTip(
                "命令正在执行。在输入框输入回答（如 y）后回车可继续程序提示；"
                "点击此按钮、Ctrl+C 或空回车中断。")
            self.cmd_input.setPlaceholderText(
                "程序等待输入时可直接回答（如 y），回车发送；点「停止」或 Ctrl+C 中断")
        else:
            self.btn_run.setText("执行")
            self.btn_run.setToolTip("执行输入框里的命令，回车也可以")
            self.cmd_input.setPlaceholderText(CMD_PLACEHOLDER)

    def _interrupt_command(self) -> None:
        """中断当前普通命令（停止按钮 / Ctrl+C 共用）。"""
        sess = self.session
        fn = getattr(sess, "interrupt_current", None) if sess else None
        ok = False
        if callable(fn):
            try:
                ok = bool(fn())
            except Exception:
                ok = False
        if ok:
            self.append_line("[已发送 Ctrl+C，正在中断当前命令…]", WARN)
        else:
            self.append_line("[当前没有正在执行的命令]", MUTED)

    def _after_exec(self, result) -> None:
        code, out, _cwd = result
        # 命令已结束：先把队列里最后几帧落盘，再写收尾换行，保证顺序正确。
        self._flush_chunks()
        if getattr(self, "_cmd_running", False):
            self._set_cmd_running(False)
        self._log("命令", "结果", f"exit={code}", "成功" if code in (0, -1) else exit_label(code))
        self._reset_pwd_bar()
        self._reset_interactive()
        self.append_output("\n")
        # 中断 / 空闲超时时，SSH 层在输出尾部写了说明；把它显示出来，
        # 不能再让 -1 被当成「成功」静默略过——用户才会以为进度卡死了。
        if code == -1 and out:
            tail = out.strip().splitlines()[-1] if out.strip() else ""
            if tail.startswith("[") and ("中断" in tail or "超时" in tail):
                self.append_line(tail, WARN)
        if code not in (0, -1):
            # 客户端已经给出明确回执（有输出）时，输出本身就是最权威的说明，
            # 不再用退出码去猜「用法或参数有误」之类原因——否则像 ls 找不到文件
            # 这种会被误读成用户命令写错了。带数字的退出码仍写进日志供排查。
            # 只有一行输出都没有时，退出码才是唯一线索，才给白话结论 + 常见原因。
            has_receipt = bool(out and out.strip())
            if not has_receipt:
                self.append_line(f"[{exit_brief(code)}]", WARN)
                why = exit_hint(code)
                if why:
                    self.append_line(f"　└ {why}", MUTED)
        self.append_html("<br/>")
        self._update_prompt()

    # -------------------------------------------------------------- 交互透传
    def _exec_interactive(self, cmd: str, kind: str) -> None:
        """把需要人机交互的命令接进「交互模式」，不再一刀切拦掉。"""
        sess = self.session
        if not sess:
            return
        if getattr(sess, "busy", False):
            if not self._interrupt_busy_for_user():
                self.append_line("上一条命令还没返回。若卡在交互程序里，请点「结束交互」。", WARN)
                self.append_html("<br/>")
                return
            self.append_line("已中断上一条命令，正在进入本次交互程序。", WARN)
        # 全屏 / 原地刷新型（top/vim/less…）走终端模拟器；其余行式交互走原日志
        self._inter_use_emu = kind in _EMU_KINDS
        self._enter_interactive_ui(kind_label(kind), kind, cmd)
        # 交互命令不设超时：tail -f / 常驻监视可永久跟随，只有用户点「结束交互」
        # 或按 Ctrl+C 才收尾，绝不因 30 分钟到点被自动复位。
        task = BackgroundTask(sess.run_interactive, cmd, None, self._emit_term_output)
        self._task = task
        task.done.connect(self._after_exec)
        task.failed.connect(self._on_task_failed)
        task.start()

    def _on_task_failed(self, msg: str) -> None:
        self._flush_chunks()
        try:
            from . import syslog
            syslog.error("session", "命令任务失败", msg)
        except Exception:
            pass
        if getattr(self, "_cmd_running", False):
            self._set_cmd_running(False)
        self._reset_pwd_bar()
        self._reset_interactive()
        self.append_line("执行失败：" + msg, DANGER)
        # 命令失败的根因是连接已断开时，把 UI 状态也翻成「已断开」，而不是停在「已连接」
        if "连接已断开" in msg or "连接已被服务器关闭" in msg:
            self._on_connection_lost()

    def _enter_interactive_ui(self, kind_text: str, kind: str = "", cmd: str = "") -> None:
        self._interactive_mode = True
        self._inter_was_alt = False
        self._inter_auto_fin = False
        # 退出方式统一为 Ctrl+C（与「结束交互」按钮同效）：q、exit 等按键一律作为
        # 普通按键送给程序处理，不再由界面代为退出，避免不同程序表现不一致。
        # 只有 top/less 这类「回车不是输入」的程序才拦 exit/logout：程序若已退出、
        # 顶层 shell 接管，这一行会直接登出断连。vim / mysql / python 里 Enter 是
        # 正常输入，不能拦，否则编辑内容会被破坏。
        self._inter_exit_guard = kind in ("monitor", "pager")
        self._inter_raw_line = ""
        self._term_raw = ""
        self.pwd_bar.setVisible(False)
        self._inter_kind = kind_text
        quit_hint = self._inter_quit_hint(kind, cmd)
        self.inter_tip.setText(
            f"交互模式（{kind_text}）：终端和下方输入框都能直接键入，Esc/方向键/退格/文字"
            f"逐键即时送达（像真实 SSH 终端）；{quit_hint}")
        self.btn_inter_finish.setEnabled(True)
        self.inter_bar.setVisible(True)
        self.btn_run.setText("发送")
        self.cmd_input.clear()
        self.cmd_input.setPlaceholderText(INTER_PLACEHOLDER)
        if self._inter_use_emu:
            # 切到终端模拟器：重置并让远端 pty 尺寸与视图一致，原地刷新才不会错位
            self.term_emu.reset()
            cols, rows = self._term_size()
            if cols < 40:
                cols, rows = 120, 38
            self._inter_size = (cols, rows)
            self.term_emu.resize_term(cols, rows)
            sess = self.session
            if sess is not None:
                try:
                    sess.resize_term(cols, rows)
                except Exception:
                    pass
            self.term_stack.setCurrentWidget(self.term_emu)
        else:
            self.term_stack.setCurrentWidget(self.out)
        # 不再往终端打印进入交互的说明：全屏程序会立刻盖住它，只有退出后才露出来，
        # 那时再看纯属多余。实时提示只放在界面底部的提示条里。
        # 焦点落到终端显示区，进入交互即可直接键入（vim 编辑 / 翻页等无需先点输入框）
        (self.term_emu if self._inter_use_emu else self.out).setFocus()

    # -------------------------------------------------------------- 模拟器辅助
    def _inter_quit_hint(self, kind: str, cmd: str) -> str:
        """按程序类型给出正确的退出说明。

        编辑器（vim / vi）里 Ctrl+C 只取消当前操作、不会退出程序，必须明说「结束交互」
        会代发 :q! 强制退出；否则用户按了 Ctrl+C 没反应、又去输 exit（被 vim 当文本），
        就是截图里那种彻底卡死的现场。
        """
        if kind == "editor":
            return ("按 Ctrl+C 或点「结束交互」强制退出 vim（自动发 Esc :q!，放弃未保存修改）；"
                    "要自己存盘退出请在 vim 里输入 :wq 回车")
        if kind in ("pager", "monitor"):
            return "按 Ctrl+C 或点「结束交互」退出（自动发 q），退出后回到命令行"
        return "按 Ctrl+C 退出（等同「结束交互」，退出后自动回到命令行）"

    def _feed_term(self, data: str) -> None:
        """交互输出统一入口：行式交互走原日志（保留完整回看），全屏交互喂给模拟器。"""
        if not self._inter_use_emu:
            self.append_output(data)
            return
        self._term_raw += data
        self.term_emu.feed(data)
        # 全屏程序离开交替屏幕 = 已经退出，自动收尾回到命令行（不必再点按钮）
        if self.term_emu.in_alt:
            self._inter_was_alt = True
        elif self._inter_was_alt and not self._inter_auto_fin:
            self._inter_auto_fin = True
            QTimer.singleShot(600, self._auto_finish_interactive)
        # 兜底：直接看这一帧里有没有「离开交替屏幕」序列（top/vim/less 退出标志）。
        # 即便 in_alt 状态跟踪有偏差，也能可靠触发自动收尾，避免 UI 卡在交互模式。
        if (self._inter_was_alt and not self._inter_auto_fin
                and ("\x1b[?1049l" in data or "\x1b[?1047l" in data
                     or "\x1b[?47l" in data)):
            self._inter_auto_fin = True
            QTimer.singleShot(600, self._auto_finish_interactive)

    def _auto_finish_interactive(self) -> None:
        if self._interactive_mode:
            self._finish_interactive()

    def _term_size(self) -> tuple[int, int]:
        """按当前模拟器视图的像素尺寸反推终端列数 / 行数（等宽 13px Consolas）。"""
        w = self.term_stack.width()
        h = self.term_stack.height()
        fm = QFontMetrics(QFont("Consolas", 13))
        cw = fm.horizontalAdvance("M") or 8
        lh = fm.lineSpacing() or 16
        cols = max(20, int(w / cw) - 1)
        rows = max(8, int(h / lh) - 1)
        return cols, rows

    def _resize_interactive_term(self) -> None:
        """窗口缩放时让模拟器和远端 pty 一起改尺寸，避免全屏程序错位。"""
        if not (self._interactive_mode and self._inter_use_emu):
            return
        cols, rows = self._term_size()
        if (cols, rows) == self._inter_size:
            return
        self._inter_size = (cols, rows)
        self.term_emu.resize_term(cols, rows)
        sess = self.session
        if sess is not None:
            try:
                sess.resize_term(cols, rows)
            except Exception:
                pass

    def _reset_interactive(self) -> None:
        if not self._interactive_mode and not self.inter_bar.isVisible():
            self.cmd_input.setPlaceholderText(CMD_PLACEHOLDER)
            self.btn_run.setText("执行")
            return
        self._interactive_mode = False
        self.inter_bar.setVisible(False)
        self.btn_inter_finish.setEnabled(True)
        self.btn_run.setText("执行")
        self.cmd_input.setPlaceholderText(CMD_PLACEHOLDER)
        # 结束都切回日志视图；并把远端 pty 尺寸恢复成常规宽屏，
        # 否则后续普通命令的结束标记可能被窄屏折行截断。
        self.term_stack.setCurrentWidget(self.out)
        try:
            self.cmd_input.setFocus()
        except Exception:
            pass
        sess = self.session
        if sess is not None:
            try:
                sess.resize_term(200, 50)
            except Exception:
                pass

    def _send_interactive_line(self, text: str) -> None:
        # 交互模式只按 Ctrl+C 退出（eventFilter 里统一处理），q 一律当普通按键送程序。
        # 但 exit / logout 要拦：程序已退出、顶层 shell 接管时，这一整行会被当成登出
        # 命令直接断开 SSH，所以要挡在界面这一层，不送进远端。
        if (self._interactive_mode and self._inter_exit_guard
                and (text or "").strip().lower() in ("exit", "logout")):
            self._inter_ignore_exit()
            return
        sess = self.session
        if not sess or not getattr(sess, "interactive", False):
            self._reset_interactive()
            self.append_line("交互程序已结束，已回到命令行；这条内容没有发出去。", MUTED)
            return
        try:
            sess.send_input(text)
        except Exception as exc:  # noqa: BLE001
            self.append_line("发送失败：" + str(exc), DANGER)

    def _interrupt_interactive(self) -> None:
        sess = self.session
        if not sess:
            return
        try:
            sess.send_keys("\x03")
        except Exception as exc:  # noqa: BLE001
            self.append_line("发送中断失败：" + str(exc), DANGER)
            return
        self.append_info("已发送 Ctrl+C")

    def _finish_interactive(self) -> None:
        self._inter_raw_line = ""
        sess = self.session
        if not sess or not getattr(sess, "interactive", False):
            self._reset_interactive()
            return
        try:
            sess.finish_interactive()
        except Exception as exc:  # noqa: BLE001
            self.append_line("结束交互失败：" + str(exc), DANGER)
            return
        self.btn_inter_finish.setEnabled(False)
        self.inter_tip.setText("正在收回命令行（若仍停在程序里，请再按一次 Ctrl+C）")
        # 程序没退出时收尾会失败，几秒后把按钮放出来让用户重试
        QTimer.singleShot(3200, self._rearm_finish_button)

    def _rearm_finish_button(self) -> None:
        if self._interactive_mode:
            self.btn_inter_finish.setEnabled(True)
            self._restore_inter_tip()

    _INTER_EXIT_TIP = "交互模式只支持按 Ctrl+C 退出（或点「结束交互」），已忽略 exit"

    def _inter_ignore_exit(self) -> None:
        """拦下交互模式里的 exit / logout：它一旦落到顶层 shell 就会直接登出断连。"""
        self.inter_tip.setText(self._INTER_EXIT_TIP)
        QTimer.singleShot(2600, self._restore_inter_tip)

    def _restore_inter_tip(self) -> None:
        if not self._interactive_mode:
            return
        kind = f"（{self._inter_kind}）" if self._inter_kind else ""
        self.inter_tip.setText(
            f"交互模式{kind}：终端和下方输入框都能直接键入，Esc/方向键/退格/文字"
            f"逐键即时送达（像真实 SSH 终端）；{self._inter_quit_hint('', '')}")

    # -------------------------------------------------------------- 密码输入
    def _exec_with_password(self, cmd: str) -> None:
        """需要密码的命令：发下去，等 pty 弹提示，再把密码框里的内容送过去。"""
        sess = self.session
        if not sess:
            return
        if getattr(sess, "busy", False):
            if not self._interrupt_busy_for_user():
                self.append_line("上一条命令还没返回，本次输入已取消。若卡在交互式命令，"
                                 "请点右上「重新连接」。", WARN)
                return
            self.append_line("已中断上一条命令，正在执行本次命令。", WARN)
        self._pwd_event.clear()
        self._pwd_answer = None
        self._pwd_pending = False
        self._pwd_cmd = password_program(cmd) or (cmd.split()[0] if cmd.split() else "命令")
        # 密码命令也是一条正在跑的命令：按钮要变「停止」、Ctrl+C 要能中断。
        # 旧实现只禁用输入框和按钮却没置位，于是密码发出后整条命令跑完前
        # 回车无反应、按钮点不了、Ctrl+C 也不走中断，用户只能干等。
        self._set_cmd_running(True)
        self.cmd_input.setEnabled(False)
        self.btn_run.setEnabled(False)
        # 密码命令同样不设总时长：密码送出后命令可一直运行，只有点「停止」才中断。
        # _ask_password 里的 180s 是「等用户输入密码」的交互时限，与命令超时无关，保留。
        task = BackgroundTask(
            sess.run_with_password, cmd, self._ask_password, None, self._emit_output
        )
        self._task = task
        task.done.connect(self._after_exec)
        task.failed.connect(self._on_pwd_failed)
        task.start()

    def _ask_password(self, question: str) -> str | None:
        """后台线程调用：请界面弹密码条，然后阻塞等用户提交。"""
        self.password_prompt.emit(question or "Password:")
        if not self._pwd_event.wait(180.0):
            return None
        return self._pwd_answer

    def _on_password_prompt(self, question: str) -> None:
        self._pwd_pending = True
        self.pwd_tip.setText(f"{getattr(self, '_pwd_cmd', '命令')} 需要密码")
        self.pwd_input.clear_secret()
        self.pwd_bar.setVisible(True)
        self.cmd_input.setEnabled(False)
        self.btn_run.setEnabled(False)
        self.pwd_input.setFocus()
        self.append_line(
            f"[等待输入] {question.strip()}（密码只发给这台服务器，不进历史、不落盘；"
            "回车发送，Esc 取消）", MUTED,
        )

    def _submit_password(self, secret: str) -> None:
        if not self._pwd_pending:
            return
        self._pwd_pending = False
        self.pwd_bar.setVisible(False)
        self.append_line("[密码已发送]" if secret else "[空密码已发送]", MUTED)
        self._pwd_answer = secret
        # 密码已交给远端，命令可能还要跑很久（启动服务尤其如此）。此时恢复输入框
        # 与「停止」按钮：回车/Ctrl+C 能中断，下一条命令也能立即发出去，
        # 不再出现「sudo -i 之后整块界面锁死、只能干等超时」。
        self.cmd_input.setEnabled(True)
        self.btn_run.setEnabled(True)
        self.cmd_input.setFocus()
        self._pwd_event.set()

    def _cancel_password(self) -> None:
        if not self._pwd_pending:
            return
        self._pwd_pending = False
        self.pwd_bar.setVisible(False)
        self.append_line("[已取消：未输入密码]", MUTED)
        self._pwd_answer = None
        self._pwd_event.set()

    def _reset_pwd_bar(self) -> None:
        """收尾：释放可能仍在等密码的后台线程，收起密码条、恢复命令行输入。"""
        if self._pwd_pending:
            self._pwd_answer = None
            self._pwd_event.set()
            self._pwd_pending = False
        self.pwd_input.clear_secret()
        self.pwd_bar.setVisible(False)
        self.cmd_input.setEnabled(True)
        self.btn_run.setEnabled(True)

    def _on_pwd_failed(self, msg: str) -> None:
        self._reset_pwd_bar()
        self.append_line("执行失败：" + msg, DANGER)

    def eventFilter(self, obj, event):  # noqa: N802
        # Ctrl+滚轮调字号：命令行区与自然语言区各自独立。必须放在最前，
        # 且未按住 Ctrl 时放行给 Qt 正常滚动，不干扰终端/对话的滚动体验。
        if event.type() == event.Type.Wheel:
            return self._handle_font_wheel(obj, event)
        if event.type() == event.Type.KeyPress:
            # 双击 Ctrl：在终端显示区与命令输入框之间切换焦点（FinalShell 习惯）
            if (not self._interactive_mode and event.key() == Qt.Key_Control
                    and not event.isAutoRepeat()):
                now = time.monotonic()
                if now - self._last_ctrl_at <= CTRL_DOUBLE_WINDOW:
                    self._last_ctrl_at = 0.0
                    self._toggle_terminal_focus()
                    return True
                self._last_ctrl_at = now

            # 查找条里：Esc 关闭 / Shift+回车往前找
            if obj is self.find_input:
                key = event.key()
                if key == Qt.Key_Escape:
                    self._toggle_find()
                    return True
                if key == Qt.Key_Return and event.modifiers() & Qt.ShiftModifier:
                    self._find_text(False)
                    return True

            # 交互模式下，焦点在终端显示区**或底部输入框**时都逐键透传。
            # 之前只转发终端显示区：用户习惯性点一下输入框再按 i，i 被缓存在输入框里
            # 直到回车才发，vim 因此始终进不了 insert，后续方向键也只在输入框里移动光标。
            # Xshell / FinalShell 在全屏程序里都只有一个原始输入通道，这里对齐该行为。
            term_targets = (
                self.term_emu, self.term_emu.viewport(),
                self.out, self.out.viewport(),
                self.cmd_input,
            )
            if self._interactive_mode and obj in term_targets:
                # 交互模式下纯 Ctrl+C = 点「结束交互」：打断前台程序、补结束标记，
                # 真正收回命令行。旧行为只是把 \x03 透传给远端，vim/top 收到后由程序
                # 自己处理，界面仍卡在交互模式，用户以为「按了没退出」。
                # 有选区时让位给复制；Ctrl+Shift+C / Ctrl+Alt+C 仍按原始按键透传，
                # 不影响 vim 内部的 Ctrl+组合键；autoRepeat 不重复触发收尾。
                if (event.key() == Qt.Key_C
                        and (event.modifiers() & Qt.ControlModifier)
                        and not (event.modifiers() & (Qt.ShiftModifier | Qt.AltModifier))
                        and not event.isAutoRepeat()
                        and not self._has_selected_text(obj)):
                    self._finish_interactive()
                    return True
                seq = self._term_key_sequence(event)
                if seq is not None:
                    self._send_keys_to_session(seq)
                    return True
                # 修饰键自身的按下/抬起（Shift/Ctrl/Alt）没有对应字节，必须继续交给
                # Qt，否则 Qt 内部修饰状态不完整，后续 Shift+← / Ctrl+← 会丢修饰位。
                return False
            if obj is self.cmd_input:
                key = event.key()
                mods = event.modifiers()
                if key == Qt.Key_Tab and not (mods & (Qt.ControlModifier | Qt.AltModifier)):
                    self._tab_complete()
                    return True
                if key == Qt.Key_Up and (mods & Qt.AltModifier) and self._history:
                    # Alt+↑ 直接弹出历史列表（FinalShell 习惯），普通 ↑ 仍是逐条回填
                    self.history_menu.popup(self.cmd_input.mapToGlobal(QPoint(0, self.cmd_input.height())))
                    self._hist_idx = len(self._history)
                    return True
                if key == Qt.Key_Up and self._history:
                    self._hist_idx = max(0, self._hist_idx - 1)
                    self.cmd_input.setText(self._history[self._hist_idx])
                    return True
                if key == Qt.Key_Down and self._history:
                    self._hist_idx = min(len(self._history), self._hist_idx + 1)
                    self.cmd_input.setText(self._history[self._hist_idx] if self._hist_idx < len(self._history) else "")
                    return True
                if key == Qt.Key_Escape:
                    # Esc：先关查找条，否则在交互模式把焦点交回终端（Esc 发给程序）
                    if self._find_bar_open:
                        self._toggle_find()
                        return True
                    if self._interactive_mode:
                        (self.term_emu if self._inter_use_emu else self.out).setFocus()
                        return True
                if key == Qt.Key_L and event.modifiers() & Qt.ControlModifier:
                    self.out.clear()
                    return True
                if key == Qt.Key_C and (mods & Qt.ControlModifier) and not (
                        mods & (Qt.ShiftModifier | Qt.AltModifier)):
                    # 交互模式的 Ctrl+C 已在上面 term_targets 分支统一处理为「结束交互」；
                    # 这里是与上面保持一致性的兜底（cmd_input 也在 term_targets 中，
                    # 正常不会走到）。有选区时优先复制，不抢快捷键。
                    if self._interactive_mode and not self.cmd_input.hasSelectedText():
                        self._finish_interactive()
                        return True
                    # 普通命令（如 wget 下载）执行中，Ctrl+C 中断当前命令——
                    # 和「停止」按钮同一入口。有选区时优先复制，不抢快捷键。
                    if (getattr(self, "_cmd_running", False)
                            and not self.cmd_input.hasSelectedText()):
                        self._interrupt_command()
                        return True
        return super().eventFilter(obj, event)

    # --------------------------------------------------- 交互模式键盘透传
    def _term_key_sequence(self, ev) -> str | None:
        """把 Qt 按键事件翻译成 xterm 兼容的字节序列，逐键原样送远端 pty。

        返回 None 表示这个键不转发（交给 Qt 默认处理）；返回字符串则原样发送。
        交互程序（尤其 vim）靠原始字节辨认「i / Esc / 方向键 / Ctrl+]」，任何一字节
        被输入框吞掉，都会表现为「进不了 insert、光标不动、编辑没反应」。
        """
        key = ev.key()
        mods = ev.modifiers()
        ctrl = bool(mods & Qt.ControlModifier)
        alt = bool(mods & Qt.AltModifier)
        shift = bool(mods & Qt.ShiftModifier)
        text = ev.text()

        # 带修饰的方向键 / Home / End：xterm 用 CSI 1; modifier + 末尾字母。
        # vim insert 模式里 Ctrl+← 跳词、Shift+← 选区都靠这些序列；旧逻辑把所有
        # Ctrl+字母以外的组合键都丢掉，导致「进 insert 后方向键没反应」。
        nav = {
            Qt.Key_Up: "A", Qt.Key_Down: "B", Qt.Key_Right: "C", Qt.Key_Left: "D",
            Qt.Key_Home: "H", Qt.Key_End: "F",
        }
        if key in nav and (ctrl or alt or shift):
            # xterm modifyOtherKeys：Shift=1、Alt=2、Ctrl=4，再加基础值 1。
            # 即 Shift+→ => 1;2C，Ctrl+← => 1;5D，别把 Shift 错编码成 Meta(8)。
            mod = 1 + (1 if shift else 0) + (2 if alt else 0) + (4 if ctrl else 0)
            return f"\x1b[1;{mod}{nav[key]}"

        if ctrl:
            # 粘贴：Ctrl+V / Ctrl+Shift+V -> 剪贴板内容透传（中文等非 ASCII 也走这里）。
            # 必须在通用控制字符分支之前处理，否则 Ctrl+V 会被当成 \x16。
            if key == Qt.Key_V:
                return self._clipboard_text()
            # 显式的高频控制键（text 为空时也要能工作）
            explicit = {
                Qt.Key_C: "\x03", Qt.Key_D: "\x04", Qt.Key_Z: "\x1a",
                Qt.Key_BracketLeft: "\x1b", Qt.Key_Backspace: "\x08",
            }
            if key in explicit:
                return explicit[key]
            # 通用 Ctrl+ASCII：取低 5 位。覆盖 Ctrl+] (\x1d)、Ctrl+\ (\x1c)、
            # Ctrl+^ (\x1e)、Ctrl+_ (\x1f)、Ctrl+@ (\x00) 这些原来全部丢失的键，
            # 其中 Ctrl+] 正是 vim 的「跳转标签定义」（截图里的 E388 来源）。
            if len(text) == 1 and 0 <= ord(text) <= 0x7f:
                return chr(ord(text) & 0x1f)
            if Qt.Key_A <= key <= Qt.Key_Z:
                return chr(key - Qt.Key_A + 1)
            return None

        if key == Qt.Key_Tab and shift:
            return "\x1b[Z"          # Shift+Tab = back-tab，vim 里常用
        if alt and text:
            return "\x1b" + text

        # DECCKM（CSI ?1h）：vim / less / emacs 等全屏程序进入时打开「应用光标键模式」，
        # 方向键、Home/End、F1~F4 必须从 CSI（ESC [ A）改成 SS3（ESC O A）。
        # 之前无论模式一律发 CSI，vim 把 ESC[A 当成「滚一行」，于是方向键看着没反应 ——
        # 这正是「按 i 进 insert 后方向键不能移动光标」的根因。xterm/xterm.js/Warp
        # 都按这个规则编码；带修饰键的方向键仍是 CSI 1;n，与 xterm 行为一致。
        # 只有「全屏模拟器交互」才可能处于 DECCKM 模式；行式交互（mysql/python）
        # 走日志视图，远端没发 ?1h，方向键必须是 CSI，不能沿用上一次 vim 残留的模式。
        emu = getattr(self, "term_emu", None)
        app_cursor = bool(
            getattr(self, "_interactive_mode", False)
            and getattr(self, "_inter_use_emu", False)
            and emu is not None
            and getattr(emu, "app_cursor", False)
        )
        if app_cursor:
            ss3 = {
                Qt.Key_Up: "\x1bOA", Qt.Key_Down: "\x1bOB",
                Qt.Key_Right: "\x1bOC", Qt.Key_Left: "\x1bOD",
                Qt.Key_Home: "\x1bOH", Qt.Key_End: "\x1bOF",
                Qt.Key_F1: "\x1bOP", Qt.Key_F2: "\x1bOQ",
                Qt.Key_F3: "\x1bOR", Qt.Key_F4: "\x1bOS",
            }
            if key in ss3:
                return ss3[key]

        mapping = {
            Qt.Key_Enter: "\r", Qt.Key_Return: "\r",
            Qt.Key_Backspace: "\x7f", Qt.Key_Delete: "\x1b[3~",
            Qt.Key_Escape: "\x1b", Qt.Key_Tab: "\t",
            Qt.Key_Up: "\x1b[A", Qt.Key_Down: "\x1b[B",
            Qt.Key_Right: "\x1b[C", Qt.Key_Left: "\x1b[D",
            Qt.Key_Home: "\x1b[H", Qt.Key_End: "\x1b[F",
            Qt.Key_PageUp: "\x1b[5~", Qt.Key_PageDown: "\x1b[6~",
            Qt.Key_Insert: "\x1b[2~",
            Qt.Key_F1: "\x1bOP", Qt.Key_F2: "\x1bOQ", Qt.Key_F3: "\x1bOR",
            Qt.Key_F4: "\x1bOS", Qt.Key_F5: "\x1b[15~", Qt.Key_F6: "\x1b[17~",
            Qt.Key_F7: "\x1b[18~", Qt.Key_F8: "\x1b[19~", Qt.Key_F9: "\x1b[20~",
            Qt.Key_F10: "\x1b[21~", Qt.Key_F11: "\x1b[23~", Qt.Key_F12: "\x1b[24~",
        }
        if key in mapping:
            return mapping[key]
        if text and text.isprintable():
            return text
        return None

    @staticmethod
    def _clipboard_text() -> str:
        clip = QApplication.clipboard()
        return clip.text() if clip is not None else ""

    def _has_selected_text(self, obj) -> bool:
        """交互模式下 Ctrl+C 前先判断是否有选区：有则让 Qt 复制，不抢快捷键。

        终端显示区（QTextEdit / TerminalEmulator）与底部输入框（QLineEdit）的选区
        API 不同：前者是 ``textCursor().hasSelection()``，后者是 ``hasSelectedText()``。
        事件过滤器可能拿到 viewport（QWidget），此时要取它的父控件判断。
        """
        widgets = [obj]
        if hasattr(obj, "parent"):
            try:
                parent = obj.parent()
                if parent is not None:
                    widgets.append(parent)
            except Exception:  # noqa: BLE001
                pass
        for w in widgets:
            if w is None:
                continue
            if hasattr(w, "hasSelectedText"):
                try:
                    if w.hasSelectedText():
                        return True
                except Exception:  # noqa: BLE001
                    pass
            if hasattr(w, "textCursor"):
                try:
                    if w.textCursor().hasSelection():
                        return True
                except Exception:  # noqa: BLE001
                    pass
        return False

    def _send_keys_to_session(self, seq: str) -> None:
        # 交互模式只按 Ctrl+C 退出（在 eventFilter 里统一处理）；q 不再代为退出，
        # 和真实 SSH 终端一样原样送给程序（top/less 自己会处理）。
        # 唯一例外是 exit / logout：程序已退出、顶层 shell 接管时，这串字节会被
        # 当成登出命令断开 SSH，所以拦下回车，并用 Ctrl+C 清掉 shell 里的半行残留。
        if self._interactive_mode and self._inter_exit_guard:
            if seq in ("\r", "\n"):
                typed = self._inter_raw_line.strip().lower()
                self._inter_raw_line = ""
                if typed in ("exit", "logout"):
                    sess = self.session
                    try:
                        if sess and getattr(sess, "interactive", False):
                            sess.send_keys("\x03")
                    except Exception:  # noqa: BLE001
                        pass
                    self._inter_ignore_exit()
                    return
            elif len(seq) == 1 and seq.isprintable():
                self._inter_raw_line = (self._inter_raw_line + seq)[-64:]
            elif seq == "\x7f":
                self._inter_raw_line = self._inter_raw_line[:-1]
        sess = self.session
        if not sess or not getattr(sess, "interactive", False):
            return
        try:
            sess.send_keys(seq)
        except Exception as exc:  # noqa: BLE001
            self.append_line("发送失败：" + str(exc), DANGER)

    # -------------------------------------------------------------- Tab 补全
    def _tab_complete(self) -> None:
        """远程目录补全：唯一命中直接补全，多命中补到公共前缀并列出候选。"""
        if self._tab_busy:
            # 网络卡住时 8 秒后允许重新发起，避免 Tab 永久失效
            if time.time() - self._tab_started < 8.0:
                return
        if not self.connected or not self.session:
            return
        text = self.cmd_input.text()
        pos = self.cmd_input.cursorPosition()
        start, word = word_at(text, pos)
        # `cat ` + Tab：命令后已经敲了空格，词本身为空，但用户想补当前目录下
        # 的文件名。旧代码见空词就 return，Tab 看起来完全失效。空输入行
        # （光标在开头）仍不弹候选，避免一按 Tab 就把整个目录刷出来。
        if not word and not (start > 0 and text[start - 1].isspace()):
            return

        sess = self.session
        snapshot = text

        def job(w: str) -> dict | None:
            return complete_word(w, sess.cwd, sess.home_dir(), sess.listdir)

        self._tab_busy = True
        self._tab_started = time.time()
        task = BackgroundTask(job, word)
        self._tab_task = task
        task.done.connect(lambda info: self._apply_completion(snapshot, start, pos, info))
        task.failed.connect(self._on_tab_failed)
        task.start()

    def _on_tab_failed(self, message: str) -> None:
        self._tab_busy = False
        self.append_line(f"[补全失败：{message}]", MUTED)

    def _apply_completion(self, snapshot: str, start: int, pos: int, info) -> None:
        self._tab_busy = False
        if not info or self.cmd_input.text() != snapshot:
            return
        plan = completion_replacement(info)
        if plan["word"] is not None:
            self.cmd_input.setText(snapshot[:start] + plan["word"] + snapshot[pos:])
            self.cmd_input.setCursorPosition(start + len(plan["word"]))
        if plan["candidates"]:
            key = (info["target"], plan["total"])
            if key == self._last_candidates:
                return  # 连续按 Tab 同一批候选，不重复刷屏
            self._last_candidates = key
            self._show_candidates(plan["candidates"], plan["total"])
        else:
            self._last_candidates = None

    def _show_candidates(self, names: list[str], total: int) -> None:
        line = "  ".join(names)
        if total > len(names):
            line += f"  …（共 {total} 项，仅显示前 {len(names)} 项）"
        self.append_line(line, MUTED)
        self.append_html("<br/>")

    # ------------------------------------------------------------------ AI
    def _chat_line(self, role: str, text: str) -> None:
        tone = theme.current()
        colors = {
            "user": (ACCENT, "我"),
            "assistant": (tone["ASSISTANT_TEXT"], "AI"),
            "cmd": (WARN, "执行"),
            "result": (MUTED, "结果"),
            "warn": (DANGER, "注意"),
            "info": (MUTED, "提示"),
        }
        color, label = colors.get(role, (MUTED, role))
        mono = 'font-family:"Cascadia Mono","Consolas",monospace;' if role in ("cmd", "result") else ""
        body = escape(text).replace("\n", "<br/>")
        # 每条消息必须以 <br/> 收尾：QTextDocument.insertHtml 在文末插 <div> 时不会另起
        # 一段，会把 [执行][结果][注意] 挤在同一行（之前的毛病）。
        self._chat_log.append(
            f'<span style="color:{color};font-weight:600">[{label}]</span>'
            f'<span style="{mono}color:{tone["CHAT_TEXT"]}"> {body}</span><br/>',
            keep=(role == "user"),
        )

    def _send_natural(self) -> None:
        if not self._ai_ready:
            QMessageBox.information(self, "未配置大模型", f"{AI_LOCK_TIP}。\n{AI_LOCK_SUB}。")
            return
        if not self.connected or not self.session:
            self.append_line("尚未连接服务器。", WARN)
            return
        if self.kind == "windows":
            QMessageBox.information(
                self, "Windows 主机",
                "自然语言指令依赖命令行通道，这台 Windows 主机没有开启 SSH，无法执行。\n"
                "可以先用「远程桌面」页操作，或在目标机开启 OpenSSH Server 后重连。")
            return
        if self._interactive_mode:
            QMessageBox.information(
                self, "正在交互模式",
                "远端还有交互程序占着终端（vi / mysql / python 等）。\n"
                "先退出它并点「结束交互」回到命令行，AI 才能接管。")
            return
        if self._agent and self._agent.is_alive():
            QMessageBox.information(self, "提示", "上一轮 AI 任务还在执行，请先停止或等待完成。")
            return
        goal = self.nl_input.text().strip()
        if not goal:
            return

        # 命令直通：输入本身就是一条可直接执行的命令时，原样执行、不交给大模型改写。
        # 判定放在所有前置检查之后（连接 / 交互模式 / agent 占用都要先满足），
        # 复用手动命令链路 _dispatch_command，危险确认 / 交互 / 密码处理行为一致。
        if looks_like_command(goal):
            self.nl_input.clear()
            self._current_goal = goal
            self._last_assistant = ""
            self._chat_line("user", goal)
            self._chat_line("info", "识别为可直接执行的命令，原样执行（不经 AI 改写）")
            self.append_info(f"命令直通：{goal}")
            self._log("AI", "命令直通", goal)
            self._history.append(goal)
            self._hist_idx = len(self._history)
            self._set_ai_state("")
            self._dispatch_command(goal)
            return

        self._current_goal = goal
        self.nl_input.clear()
        self._last_assistant = ""
        self._chat_line("user", goal)
        self.append_info(f"AI 任务：{goal}")
        self._log("AI", "自然语言指令", f"目标：{goal}")
        ai = self.store.ai
        client = QwenClient(ai["base_url"], ai["api_key"], ai["model"],
                            timeout=float(ai.get("timeout") or 120),
                            proxy=str(ai.get("proxy") or "auto"))

        bridge = AgentBridge()
        bridge.status.connect(self._on_agent_status)
        bridge.message.connect(self._on_agent_message)
        bridge.output.connect(self.append_output)
        bridge.need_approval.connect(self._on_need_approval)
        bridge.finished.connect(self._on_agent_finished)
        bridge.failed.connect(self._on_agent_failed)
        self._agent_bridge = bridge

        worker = AgentWorker(
            self.session,
            client,
            goal,
            bridge,
            max_rounds=int(ai.get("max_rounds") or 16),
            # 命令执行不设超时：AI 代理发起的命令也只在用户点「停止」时才中断。
            # ai 里的 timeout 只用于模型 HTTP 请求（上面 QwenClient），不再截断命令。
            cmd_timeout=None,
            auto_readonly=bool(ai.get("auto_readonly", True)),
            auto_approve=self._auto_approve_non_dangerous,
        )
        self._agent = worker
        worker.start()
        self._stop_requested = False
        self._set_agent_controls("running")
        self._set_ai_state("运行中…", WARN)
        self.tabs.setCurrentIndex(0)

    def _on_agent_status(self, text: str) -> None:
        self._set_ai_state(text, WARN)

    def _on_agent_message(self, role: str, text: str) -> None:
        """AI 消息进聊天区；执行类消息同时回显到上方命令行窗口。"""
        self._chat_line(role, text)
        if role == "assistant":
            self._last_assistant = (text or "").strip()
        if role == "cmd":
            self.append_cmd(text)
            if not self._history or self._history[-1] != text:
                self._history.append(text)
                self._hist_idx = len(self._history)
        elif role == "warn":
            self.append_line(text, WARN)

    def _on_need_approval(self, commands: list, reason: str) -> None:
        """需要确认的命令一律弹模态确认框：高危走红色高危模式，其余走中性卡片。

        代理线程会停在 ``_approve_evt`` 上等用户点「允许 / 拒绝」，
        所以不会出现命令悄悄溜进终端的情况。
        """
        from PySide6.QtWidgets import QDialog

        from .dialogs import ApprovalDialog

        cmds = [str(c) for c in commands]
        self._pending_commands = cmds
        self._pending_reason = str(reason or "")
        approved = False
        edited: list[str] | None = None
        try:
            dlg = ApprovalDialog(self, cmds, self._pending_reason,
                                 ai=self.store.ai, goal=self._current_goal,
                                 auto_approve_checked=self._auto_approve_non_dangerous)
            approved = dlg.exec() == QDialog.DialogCode.Accepted
            # 勾选状态无论点「允许」还是「拒绝」都按会话保存并回显：用户勾上后
            # 拒绝某条高危命令，不代表取消「非高危自动执行」；取消勾选恢复逐条确认。
            chk = getattr(dlg, "chk_auto", None)
            self._auto_approve_non_dangerous = bool(chk is not None and chk.isChecked())
            if self._agent is not None:
                self._agent.set_auto_approve(self._auto_approve_non_dangerous)
            if approved:
                edited = [str(c) for c in (getattr(dlg, "commands", None) or cmds)]
        except Exception as exc:  # 对话框异常一律按拒绝处理，绝不让代理线程悬空
            self.append_line(f"确认框异常，已按拒绝处理：{exc}", DANGER)
            approved = False
        if approved:
            self._finish_approval(True, edited or cmds)
        else:
            self._finish_approval(False)

    def _clear_preview(self) -> None:
        """兼容旧调用：命令预览已改回模态确认框，这里无需清理。"""
        return

    def _finish_approval(self, approved: bool, commands: list[str] | None = None) -> None:
        cmds = getattr(self, "_pending_commands", []) or []
        reason = getattr(self, "_pending_reason", "")
        try:
            self._log("审批", "允许执行" if approved else "拒绝执行",
                      " | ".join(cmds)[:300], reason[:200])
        except Exception:
            pass
        if self._agent:
            self._agent.approve(approved, commands if approved else None)

    def _on_agent_finished(self, summary: str) -> None:
        self._clear_preview()
        self._log("AI", "任务结束", (summary or "")[:300],
                  "已停止" if self._stop_requested else "已完成")
        tail = (summary or "").strip()
        # 结论常常已经作为 AI 消息显示过一次，这里不再重复贴一遍
        if tail and tail != self._last_assistant:
            self._chat_line("assistant", tail)
        stopped = self._stop_requested
        self._set_agent_controls("stopped" if stopped else "done")
        # 按钮已经是「已停止 / 完成」，顶部状态栏不再重复一遍
        self._set_ai_state("")
        self.append_info("AI 任务已停止" if stopped else "AI 任务结束")
        self._update_prompt()

    def _on_agent_failed(self, msg: str) -> None:
        self._clear_preview()
        self._log("AI", "任务失败", msg[:300])
        self._chat_line("warn", msg)
        self._set_agent_controls("failed")
        self._set_ai_state("")

    def _stop_agent(self) -> None:
        if self._agent and self._agent.is_alive():
            self._clear_preview()
            self._agent.cancel()
            self._stop_requested = True
            # cancel() 只设事件、只在命令之间生效；当前正阻塞在 _collect 里的那条命令
            # 收不到它。必须真的发 Ctrl+C 打断前台进程，命令才会尽快返回、释放 _lock，
            # 否则「停止」形同虚设，界面一直停在「停止中」直到命令自己的 120s 超时。
            sess = self.session
            fn = getattr(sess, "interrupt_current", None) if sess else None
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
            self._chat_line("warn", "已请求停止，正在中断当前命令…")
            self.btn_stop.setText("停止中")
            self.btn_stop.setEnabled(False)

    def _set_agent_controls(self, state: str) -> None:
        """停止按钮兼作状态灯：未启动 / 停止（运行中可点） / 停止中 / 完成 / 已停止 / 失败。"""
        self._agent_ui_state = state
        self.btn_send.setEnabled(self._ai_ready and state not in ("running", "stopping"))
        self.btn_stop.setEnabled(self._ai_ready and state == "running")
        tips = {
            "idle": ("未启动", "AI 任务未启动。发送自然语言指令后此按钮变为「停止」，可中断执行。"),
            "running": ("停止", "中断当前 AI 任务（当前命令会先返回）"),
            "stopping": ("停止中", "正在等待当前命令返回，请稍候"),
            "done": ("完成", "上一轮 AI 任务已达成目标，可继续发送新的指令"),
            "stopped": ("已停止", "上一轮 AI 任务已被手动停止"),
            "failed": ("失败", "上一轮 AI 任务执行失败，详情见下方聊天区"),
        }
        text, tip = tips.get(state, tips["idle"])
        self.btn_stop.setText(text)
        self.btn_stop.setToolTip(tip)
        # 只有「可以点来中断」的红色才有意义；完成态用绿色收尾
        self._style_button_flag("danger", state in ("running", "stopping"))
        self._style_button_flag("done", state == "done")

    def _style_button_flag(self, name: str, on: bool) -> None:
        """按需切换 QSS 属性并重绘，避免按钮一直挂着「停止」的红色。"""
        if bool(self.btn_stop.property(name)) == on:
            return
        self.btn_stop.setProperty(name, on)
        self.btn_stop.style().unpolish(self.btn_stop)
        self.btn_stop.style().polish(self.btn_stop)

    # ------------------------------------------------------------------ 其它
    def title(self) -> str:
        return self.server.get("name") or self.server.get("host", "")

    def shutdown(self) -> None:
        if self._agent:
            self._agent.cancel()
        # 关闭标签时不再让在途后台任务继续向远端发命令（F-32）
        task = getattr(self, "_task", None)
        if task is not None:
            task.cancel()
            thread = getattr(task, "_thread", None)
            if thread is not None and thread.is_alive():
                sess = self.session
                if sess is not None and hasattr(sess, "interrupt_current"):
                    try:
                        sess.interrupt_current()
                    except Exception:
                        pass
                try:
                    thread.join(timeout=0.5)
                except Exception:
                    pass
        self._pwd_answer = None
        self._pwd_event.set()
        if self.session:
            self.session.close()
        self.closed.emit(self.key)
