"""「远程桌面」页：Windows 主机的一键 RDP 入口。

Windows 的远程桌面是系统自带客户端（mstsc）的窗口，没法像网页那样嵌进 Qt
控件里（Qt6 已经没有 ActiveX 容器了）。所以这一页承担的是"控制台"的角色：
把连接参数摆清楚、一键拉起、随时看状态，并且把文件通道（SMB 共享）指给用户。
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import oplog
from .theme import ACCENT, DANGER, MUTED, OK, WARN
from .worker import BackgroundTask


class RdpPanel(QWidget):
    """Windows 远程桌面的操作面板。"""

    status = Signal(str)

    def __init__(self, server: dict, session_getter, parent=None):
        super().__init__(parent)
        self.server = dict(server or {})
        self._session = session_getter
        self._busy = False
        self._rdp_full = True          # 当前窗口是否为全屏（切换全屏时用作基准）
        self._task = None

        title = QLabel("远程桌面（RDP）")
        title.setStyleSheet(f"color:{ACCENT}; font-weight:600; font-size:13px;")
        self.lamp = QLabel("● 未打开")
        self.lamp.setStyleSheet(f"color:{MUTED};")

        head = QHBoxLayout()
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(self.lamp)

        self.rows = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        for idx, (key, label) in enumerate((
            ("target", "目标"), ("user", "账号"), ("system", "系统"), ("files", "文件通道"),
        )):
            name = QLabel(label)
            name.setStyleSheet(f"color:{MUTED};")
            value = QLabel("—")
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(name, idx, 0, Qt.AlignRight | Qt.AlignTop)
            grid.addWidget(value, idx, 1)
            self.rows[key] = value
        grid.setColumnStretch(1, 1)

        card = QFrame()
        card.setObjectName("rdpCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 10, 14, 10)
        card_layout.setSpacing(8)
        card_layout.addLayout(grid)

        # 显示模式与证书提示不再让用户选：一律全屏打开、一律自动处理证书警告。
        # 全屏是唯一不会「连上后放不大」的模式；证书警告在内网自签证书机器上必弹，
        # 留个开关只会让人多点一次。想窗口显示用下面的「切换全屏」重开。

        # ---------------- 按钮 ----------------
        self.btn_open = QPushButton("打开远程桌面")
        self.btn_open.setProperty("accent", True)
        self.btn_open.setMinimumWidth(120)
        self.btn_open.clicked.connect(self.open_rdp)
        self.btn_full = QPushButton("切换全屏")
        self.btn_full.setEnabled(False)
        self.btn_full.setToolTip(
            "按相反模式重开远程桌面：全屏 ⇄ 窗口（mstsc 窗口模式连上后不能就地切全屏）。\n"
            "全屏时也可以直接在远程桌面窗口里按 Ctrl+Alt+Break 切回窗口。\n"
            "服务器上的桌面会话会保留，重连后还是原来的界面。"
        )
        self.btn_full.clicked.connect(self.toggle_full)
        self.btn_close = QPushButton("关闭远程桌面")
        self.btn_close.setEnabled(False)
        self.btn_close.clicked.connect(self.close_rdp)
        self.btn_share = QPushButton("打开共享目录")
        self.btn_share.setToolTip("在资源管理器里打开这台机器的 C$ 共享")
        self.btn_share.clicked.connect(self.open_share)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addWidget(self.btn_open)
        btns.addWidget(self.btn_full)
        btns.addWidget(self.btn_close)
        btns.addWidget(self.btn_share)
        btns.addStretch(1)

        self.hint = QLabel("")
        self.hint.setWordWrap(True)
        self.hint.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.hint.setStyleSheet(f"color:{MUTED}; background:transparent;")
        # 空状态别留一大块空白：先放一句说明，第一次写日志时自动清掉
        self._hint_placeholder = (
            "还没有打开过远程桌面。\n"
            "点上面的「打开远程桌面」即可连过去，连上之后这里会逐步记录："
            "预置凭据 → 拉起客户端 → TCP 连接建立 → 证书提示已处理 → 会话窗口出现 → 连接断开。"
        )
        self.hint.setText(self._hint_placeholder)

        tips = QLabel(
            "文件怎么传：切到「文件」页，远程栏就是这台机器的 C 盘；"
            "把文件从资源管理器拖进去是上传，把远程文件拖到本地栏是下载，"
            "文件夹也一样（会递归复制）。远程桌面里也可以直接用剪贴板在两个桌面之间复制粘贴文字。"
        )
        tips.setWordWrap(True)
        tips.setStyleSheet(f"color:{MUTED}; background:transparent;")

        ssh_tip = QLabel(
            "想要命令行：在目标机上用管理员 PowerShell 执行 "
            "Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0，"
            "再 Start-Service sshd；之后 MyAIShell 会自动识别并给出命令行页。"
        )
        ssh_tip.setWordWrap(True)
        ssh_tip.setStyleSheet("color:#6b7480; background:transparent;")

        log_title = QLabel("连接记录")
        log_title.setStyleSheet(f"color:{MUTED};")
        log_box = QWidget()
        log_layout = QVBoxLayout(log_box)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_layout.setSpacing(4)
        log_layout.addWidget(log_title)
        log_layout.addWidget(self.hint, 1)

        log_frame = QFrame()
        log_frame.setObjectName("rdpLog")
        frame_layout = QVBoxLayout(log_frame)
        frame_layout.setContentsMargins(12, 8, 12, 8)
        frame_layout.setSpacing(6)
        frame_layout.addWidget(log_box)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(10)
        layout.addLayout(head)
        layout.addWidget(card)
        layout.addLayout(btns)
        layout.addWidget(tips)
        layout.addWidget(ssh_tip)
        layout.addWidget(log_frame, 1)

        self._timer = QTimer(self)
        self._timer.setInterval(1500)
        self._timer.timeout.connect(self.refresh_state)
        self._timer.start()
        self.refresh_info()

    # ------------------------------------------------------------------ 信息
    def refresh_info(self) -> None:
        sess = self._session()
        host = self.server.get("host", "")
        port = getattr(sess, "rdp_port", 3389) or 3389
        user = self.server.get("username", "")
        self.rows["target"].setText(f"{host}:{port}")
        self.rows["user"].setText(user or "—")
        if sess is not None and hasattr(sess, "info_text"):
            system = sess.info_text()
            share = getattr(sess, "root", "") or "—"
        else:
            system = "Windows（待连接）"
            share = "—"
        self.rows["system"].setText(system)
        self.rows["files"].setText(f"{share}（SMB 共享）" if share != "—" else "—")

    def _set_lamp(self, text: str, color: str) -> None:
        self.lamp.setText(text)
        self.lamp.setStyleSheet(f"color:{color};")

    def refresh_state(self) -> None:
        if self._busy:
            return
        sess = self._session()
        running = bool(sess is not None and hasattr(sess, "rdp_running") and sess.rdp_running())
        self.btn_close.setEnabled(running)
        self.btn_open.setEnabled(not running)
        self.btn_full.setEnabled(running)
        self._set_lamp("● 远程桌面已打开" if running else "● 未打开",
                       OK if running else MUTED)
        note = getattr(sess, "cert_note", "") if sess is not None else ""
        if note and note not in self.hint.text():
            self._append_hint(note)

    def _log(self, action: str, detail: str = "", result: str = "") -> None:
        host = str(self.server.get("host") or "local")
        try:
            oplog.write(host, "远程桌面", action, detail, result)
        except Exception:
            pass

    def _append_hint(self, text: str) -> None:
        current = self.hint.text().strip()
        if current == self._hint_placeholder.strip():
            current = ""
        self.hint.setText((current + "\n" if current else "") + text)
        self.hint.setStyleSheet(f"color:{MUTED};")

    # ------------------------------------------------------------------ 操作
    def open_rdp(self) -> None:
        sess = self._session()
        if sess is None or not hasattr(sess, "open_rdp"):
            self._set_lamp("● 未连接", DANGER)
            self._append_hint("尚未连接这台主机，无法打开远程桌面。")
            return
        self._log("打开", "全屏 / 自动处理证书警告")
        try:
            msg = sess.open_rdp(fullscreen=True, ignore_cert=True)
        except Exception as exc:  # noqa: BLE001
            self._set_lamp("● 打开失败", DANGER)
            self._append_hint(f"打开失败：{exc}")
            self.status.emit(f"远程桌面打开失败：{exc}")
            self._log("打开失败", str(exc)[:200])
            return
        self._rdp_full = True
        self._log("打开成功", str(msg)[:200])
        self._append_hint(msg)
        self.status.emit(msg)
        QTimer.singleShot(600, self.refresh_state)

    def toggle_full(self) -> None:
        """全屏 ⇄ 窗口：mstsc 没法就地切换，只能关掉按另一种模式重开。"""
        sess = self._session()
        if sess is None or not hasattr(sess, "reopen_rdp") or self._busy:
            return
        target = not bool(getattr(sess, "rdp_fullscreen", self._rdp_full))
        self._busy = True
        for btn in (self.btn_open, self.btn_full, self.btn_close):
            btn.setEnabled(False)
        self._set_lamp("● 正在切换…", WARN)
        self._append_hint(f"正在按{'全屏' if target else '窗口'}模式重新打开远程桌面…")
        self.status.emit("正在切换远程桌面显示模式…")
        self._log("切换显示模式", "目标=" + ("全屏" if target else "窗口"))
        self._task = BackgroundTask(sess.reopen_rdp, target, True)
        self._task.done.connect(lambda msg: self._on_toggled(target, msg))
        self._task.failed.connect(self._on_toggle_failed)
        self._task.start()

    def _on_toggled(self, target: bool, msg) -> None:
        self._busy = False
        self._rdp_full = bool(target)
        self._append_hint(str(msg))
        self.status.emit(str(msg))
        QTimer.singleShot(800, self.refresh_state)

    def _on_toggle_failed(self, msg: str) -> None:
        self._busy = False
        self._append_hint(f"切换全屏失败：{msg}")
        self.status.emit(f"切换全屏失败：{msg}")
        self._log("切换失败", str(msg)[:200])
        QTimer.singleShot(500, self.refresh_state)

    def close_rdp(self) -> None:
        sess = self._session()
        if sess is None or not hasattr(sess, "close_rdp"):
            return
        try:
            msg = sess.close_rdp()
        except Exception as exc:  # noqa: BLE001
            self._append_hint(f"关闭失败：{exc}")
            return
        self._append_hint(msg)
        self.status.emit(msg)
        self._log("关闭", str(msg)[:200])
        QTimer.singleShot(400, self.refresh_state)

    def open_share(self) -> None:
        sess = self._session()
        root = getattr(sess, "root", "") if sess is not None else ""
        if not root:
            self._append_hint("还没连上共享，先在文件页刷新一次。")
            return
        try:
            os.startfile(root)  # noqa: S606  (Windows 专用)
        except Exception as exc:  # noqa: BLE001
            self._append_hint(f"打开共享目录失败：{exc}")
