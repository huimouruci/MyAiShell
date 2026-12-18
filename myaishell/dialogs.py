"""对话框：服务器信息、AI 参数、修改类命令确认。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QGuiApplication, QTextOption
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .ai_engine import QwenClient, is_dangerous
from .conn_test import test_target
from .net import last_note as net_note
from .theme import ACCENT, DANGER, MUTED, OK, WARN
from .worker import BackgroundTask


class ServerDialog(QDialog):
    """新建 / 编辑服务器连接。

    ``store`` 只用于「测试连接」时读这台机器的历史系统类型（可选）。
    """

    KINDS = (("linux", "Linux / Unix 服务器（SSH）"),
             ("windows", "Windows 服务器（远程桌面）"))

    # 高级行（旧设备兼容 / SSH 私钥 / 私钥口令 / 备注）在界面上先隐藏。
    # 控件仍然创建：编辑已有服务器时原值会被 _collect() 原样带回，不会清空配置；
    # 想把它们放出来只改这一个开关即可。
    SHOW_ADVANCED_ROWS = False

    def __init__(self, parent=None, server: dict | None = None,
                 groups: list[str] | None = None, store=None):
        super().__init__(parent)
        self.setWindowTitle("编辑服务器" if server else "新建服务器")
        self.setMinimumWidth(480)
        self._task = None
        self._store = store
        srv = server or {}
        self._lbl: dict[str, tuple[QLabel, str]] = {}

        kind = str(srv.get("system") or "").lower()
        if kind not in ("linux", "windows"):
            kind = "windows" if int(srv.get("port") or 22) in (3389, 445) else "linux"

        # 类型放最上面：先定系统，下面的必填规则跟着变
        self.kind_combo = QComboBox()
        for key, text in self.KINDS:
            self.kind_combo.addItem(text, key)
        self.kind_combo.setCurrentIndex(1 if kind == "windows" else 0)
        self.kind_combo.currentIndexChanged.connect(self._apply_kind)

        self.name_edit = QLineEdit(srv.get("name", ""))
        self.name_edit.setPlaceholderText("例如：测试机-01")
        self.group_combo = QComboBox()
        self.group_combo.setEditable(True)
        self.group_combo.addItems(groups or ["默认"])
        if srv.get("group"):
            self.group_combo.setCurrentText(srv["group"])
        self.host_edit = QLineEdit(srv.get("host", ""))
        self.host_edit.setPlaceholderText("IP 或域名，例如 198.51.100.10")
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        port_val = int(srv.get("port") or 22)
        if kind == "windows":
            self.port_spin.setValue(port_val if port_val in (0, 3389) else 0)
        else:
            self.port_spin.setValue(port_val or 22)
        self.user_edit = QLineEdit(srv.get("username") or ("Administrator" if kind == "windows" else "root"))
        self.user_edit.setPlaceholderText("可留空，首次登录时输入")
        self.pwd_edit = QLineEdit(srv.get("password", ""))
        self.pwd_edit.setEchoMode(QLineEdit.Password)
        self.pwd_edit.setPlaceholderText("可留空，首次登录时输入")
        self.show_pwd = QCheckBox("显示密码")
        self.show_pwd.toggled.connect(
            lambda on: self.pwd_edit.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password)
        )
        self.remember_chk = QCheckBox("记住密码（登录成功后写入本地配置文件）")
        self.remember_chk.setChecked(bool(srv.get("remember", True)))
        self.legacy_sha1_chk = QCheckBox("旧设备兼容：允许 SHA-1 主机密钥（弱算法，默认关闭）")
        self.legacy_sha1_chk.setChecked(bool(srv.get("legacy_sha1")))
        self.key_path_edit = QLineEdit(srv.get("key_path", ""))
        self.key_path_edit.setPlaceholderText("可选：私钥文件路径（填了就优先用私钥认证）")
        self.key_pass_edit = QLineEdit(srv.get("key_passphrase", ""))
        self.key_pass_edit.setEchoMode(QLineEdit.Password)
        self.key_pass_edit.setPlaceholderText("可选：私钥口令")
        self.note_edit = QLineEdit(srv.get("note", ""))
        self.note_edit.setPlaceholderText("备注（可留空）")

        pwd_row = QWidget()
        pwd_layout = QHBoxLayout(pwd_row)
        pwd_layout.setContentsMargins(0, 0, 0, 0)
        pwd_layout.setSpacing(8)
        pwd_layout.addWidget(self.pwd_edit, 1)
        pwd_layout.addWidget(self.show_pwd)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setSpacing(9)
        form.addRow(self._lab("kind", "类型", True), self.kind_combo)
        form.addRow(self._lab("name", "名称", True), self.name_edit)
        form.addRow(self._lab("group", "分组", False), self.group_combo)
        form.addRow(self._lab("host", "主机 IP", True), self.host_edit)
        form.addRow(self._lab("port", "端口", True), self.port_spin)
        form.addRow(self._lab("user", "用户名", False), self.user_edit)
        form.addRow(self._lab("pwd", "密码", False), pwd_row)
        form.addRow("", self.remember_chk)
        # 高级行的标签照样登记到 self._lbl（必填标记逻辑依赖它），只是不进表单；
        # 标签无父控件、也不 show，因此不会显示。
        lbl_key = self._lab("key", "SSH 私钥", False)
        lbl_keypass = self._lab("keypass", "私钥口令", False)
        lbl_note = self._lab("note", "备注", False)
        if self.SHOW_ADVANCED_ROWS:
            form.addRow("", self.legacy_sha1_chk)
            form.addRow(lbl_key, self.key_path_edit)
            form.addRow(lbl_keypass, self.key_pass_edit)
            form.addRow(lbl_note, self.note_edit)

        self.hint = QLabel("")
        self.hint.setStyleSheet(f"color:{MUTED};")
        self.hint.setWordWrap(True)

        btn_test = QPushButton("测试连接")
        btn_test.clicked.connect(self._test)
        box = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        box.button(QDialogButtonBox.Save).setText("保存")
        box.button(QDialogButtonBox.Cancel).setText("取消")
        box.button(QDialogButtonBox.Save).setProperty("accent", True)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)

        bottom = QHBoxLayout()
        bottom.addWidget(btn_test)
        bottom.addStretch(1)
        bottom.addWidget(box)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(12)
        layout.addLayout(form)
        layout.addWidget(self.hint)
        layout.addLayout(bottom)

        self._server_id = srv.get("id")
        self._apply_kind()

    # ------------------------------------------------------- 必填标记 / 类型联动
    @staticmethod
    def _mark(text: str, required: bool) -> str:
        """必填项前面加红色星号（富文本标签）。"""
        if not required:
            return text
        return f'<span style="color:{DANGER};font-weight:600">*</span> {text}'

    def _lab(self, key: str, text: str, required: bool) -> QLabel:
        lbl = QLabel(self._mark(text, required))
        lbl.setTextFormat(Qt.RichText)
        self._lbl[key] = (lbl, text)
        return lbl

    def _set_required(self, key: str, required: bool) -> None:
        item = self._lbl.get(key)
        if item is not None:
            lbl, text = item
            lbl.setText(self._mark(text, required))

    def current_kind(self) -> str:
        return str(self.kind_combo.currentData() or "linux")

    def _apply_kind(self) -> None:
        """Windows：端口可留空（自动 3389）；Linux：端口必填。
        备注 / SSH 私钥 / 私钥口令 / 旧设备兼容属于高级行，当前按
        ``SHOW_ADVANCED_ROWS`` 隐藏，但仍保留已有取值。"""
        win = self.current_kind() == "windows"
        if win:
            port = self.port_spin.value()
            self.port_spin.setRange(0, 65535)
            self.port_spin.setSpecialValueText("自动（RDP 3389）")
            if port not in (0, 3389):
                self.port_spin.setValue(0)
            if self.user_edit.text().strip() in ("", "root"):
                self.user_edit.setText("Administrator")
            self.note_edit.setPlaceholderText("备注（可留空，非必填）")
            self.hint.setText("Windows 服务器走远程桌面：端口留空则自动使用 3389；"
                              "端口、用户名与密码都不是必填项，首次登录时再填。")
        else:
            if self.port_spin.value() == 0:
                self.port_spin.setValue(22)
            self.port_spin.setSpecialValueText("")
            self.port_spin.setRange(1, 65535)
            if self.user_edit.text().strip() in ("", "Administrator"):
                self.user_edit.setText("root")
            self.note_edit.setPlaceholderText("备注（可留空）")
            self.hint.setText("Linux / Unix 服务器：名称、主机 IP、端口必填（带红色 * 号）；"
                              "用户名与密码可以留空，第一次登录时输入，连上后自动记住。")
        self.hint.setStyleSheet(f"color:{MUTED};")
        self._set_required("port", not win)

    # ---------------------------------------------------------------- 校验
    def _collect(self) -> dict | None:
        kind = self.current_kind()
        name = self.name_edit.text().strip()
        host = self.host_edit.text().strip()
        user = self.user_edit.text().strip()
        port = int(self.port_spin.value())
        missing: list[tuple[str, QWidget]] = []
        if not name:
            missing.append(("名称", self.name_edit))
        if not host:
            missing.append(("主机 IP", self.host_edit))
        if kind == "linux" and port <= 0:
            missing.append(("端口", self.port_spin))
        # 用户名 / 密码允许留空：第一次登录时会弹框问，连上后自动记住并写回
        if missing:
            names = "、".join(m[0] for m in missing)
            tip = f"请填写：{names}。"
            if kind == "windows":
                tip += "\n（Windows 服务器只有端口可以不填）"
            QMessageBox.warning(self, "缺少信息", tip)
            missing[0][1].setFocus()
            return None
        return {
            "id": self._server_id,
            "name": name,
            "system": kind,
            "group": self.group_combo.currentText().strip() or "默认",
            "host": host,
            "port": port,
            "username": user,
            "password": self.pwd_edit.text(),
            "remember": self.remember_chk.isChecked(),
            "note": self.note_edit.text().strip(),
            "legacy_sha1": self.legacy_sha1_chk.isChecked(),
            "key_path": self.key_path_edit.text().strip(),
            "key_passphrase": self.key_pass_edit.text(),
        }

    def accept(self) -> None:
        """回车 / 点保存 / 程序调用都走这里，保证 result_server 一定被赋值。"""
        data = self._collect()
        if data is None:
            return
        self.result_server = data
        super().accept()

    def _test(self) -> None:
        data = self._collect()
        if data is None:
            return
        port = data["port"] or (3389 if data["system"] == "windows" else 22)
        self.hint.setText("正在连接…")
        self.hint.setStyleSheet(f"color:{WARN};")
        try:
            # 和真正连接走同一套判定：Windows 主机不再报「SSH 握手失败」
            self._task = BackgroundTask(
                test_target, data["host"], port,
                data["username"], data["password"], self._store,
                key_path=data.get("key_path", ""), key_passphrase=data.get("key_passphrase", ""),
            )
        except Exception as exc:
            self.hint.setText(f"连接失败：{exc}")
            self.hint.setStyleSheet(f"color:{DANGER};")
            return
        self._task.done.connect(self._on_test_ok)
        self._task.failed.connect(self._on_test_fail)
        self._task.start()

    def _on_test_ok(self, result) -> None:
        text, _system = result if isinstance(result, tuple) else (str(result), "")
        body = str(text or "").strip().replace("\n", " ")
        # 说清楚测试和保存是两件事：测试验的是输入框里的账号密码，双击连接
        # 读的是本地配置。不留这句话，用户会以为「测通了就等于存好了」。
        self.hint.setText(
            "连接成功：" + body
            + "\n本次只验证了输入框里的账号密码；点「保存」后，双击连接才会用这份密码。")
        self.hint.setStyleSheet(f"color:{OK};")

    def _on_test_fail(self, msg: str) -> None:
        self.hint.setText(f"连接失败：{msg}")
        self.hint.setStyleSheet(f"color:{DANGER};")


EXPLAIN_SYSTEM_PROMPT = """你是 Linux 命令讲解员。用户正在确认一段准备在服务器上执行的命令，需要你先把这段命令讲清楚再决定是否放行。

只输出中文纯文本，不要 markdown 代码块，不要寒暄。严格按下面三段组织，每段以「标签：」开头，段与段之间空一行：

命令作用：
逐条说明每条命令本身是做什么的（有几条就写几行，格式「命令 → 作用」）

整句含义：
把整条命令串起来讲：管道怎么传递数据、2>&1 把什么重定向到哪里、&& 前后是什么关系、这一步在整个目标里起什么作用

执行后果：
执行后服务器会发生什么变化：会不会写文件/改配置/删数据/启动或停止服务、影响哪些路径或进程、能否回滚、有哪些需要留意的风险

硬性要求：
1. 总长度不超过 320 字，宁可短也不要说废话。
2. 只解释给定的命令，不要改写成别的命令，不要给出替代方案，不要反问用户。
3. 不确定的地方直接说「取决于…」，不要编造具体文件名或数值。"""


def explain_messages(commands: list[str]) -> list[dict]:
    """构造「解释这段命令」的对话消息。"""
    body = "\n".join(f"{i + 1}. {c}" for i, c in enumerate(commands))
    return [
        {"role": "system", "content": EXPLAIN_SYSTEM_PROMPT},
        {"role": "user", "content": f"需要解释的命令如下：\n{body}"},
    ]


def explain_commands(ai: dict | None, commands: list[str], timeout: float = 60.0) -> str:
    """调用模型解释命令；同步阻塞，调用方应放到后台线程里跑。"""
    ai = ai or {}
    client = QwenClient(
        str(ai.get("base_url") or ""), str(ai.get("api_key") or ""),
        str(ai.get("model") or ""), timeout=timeout,
        proxy=str(ai.get("proxy") or "auto"),
    )
    return (client.chat(explain_messages(commands), 0.2, 1200) or "").strip()


class ApprovalDialog(QDialog):
    """执行修改类命令前的确认。

    除了「允许 / 拒绝」，右下角提示还提供「解释命令含义」入口：
    点击后调用大模型，讲清命令的作用、整句含义与执行后果，帮助不确定的用户做决定。
    """

    def __init__(self, parent, commands: list[str], reason: str, ai: dict | None = None,
                 explain_fn=None, goal: str = "", auto_approve_checked: bool = False):
        super().__init__(parent)
        self.setMinimumSize(620, 340)
        self.commands = [str(c) for c in commands]
        self._ai = ai or {}
        self._explain_fn = explain_fn          # 测试注入；None 时走真实模型
        self._explain_text = ""
        self._explain_open = False
        self._explain_task = None
        self._base_size: tuple[int, int] | None = None
        self._danger = any(is_dangerous(c) for c in self.commands)
        pal = theme.current()

        # 高危：红色边框 + 红色警示条 + 明确的标题；普通修改类保持克制的中性卡片
        self.setWindowTitle("高危操作确认" if self._danger else "命令预览与确认")
        self.setObjectName("dangerDialog" if self._danger else "approvalDialog")
        self.setModal(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(10)
        first = 0

        if self._danger:
            bar = QFrame()
            bar.setObjectName("dangerBar")
            bl = QVBoxLayout(bar)
            bl.setContentsMargins(12, 10, 12, 10)
            bl.setSpacing(4)
            bang = QLabel("⚠  高危操作确认")
            bang.setProperty("role", "title")
            bl.addWidget(bang)
            desc = QLabel("该命令可能造成不可逆的数据或系统损坏，且通常无法回滚；"
                          "请先核对路径与参数，确认无误后再继续。")
            desc.setWordWrap(True)
            bl.addWidget(desc)
            layout.addWidget(bar)
            first += 1

        title = QLabel("AI 准备执行以下会改变服务器状态的命令，请确认：")
        title.setProperty("role", "title")
        info = QLabel(reason)
        info.setStyleSheet(f"color:{DANGER if self._danger else WARN};")
        info.setWordWrap(True)

        self._code = code = QPlainTextEdit("\n\n".join(self.commands))
        code.setObjectName("commandCode")
        code.setReadOnly(True)
        font = QFont("Cascadia Mono")
        font.setStyleHint(QFont.Monospace)
        font.setPointSize(10)
        code.setFont(font)

        self.warn = QLabel(self._warn_html())
        self.warn.setStyleSheet(f"color:{DANGER if self._danger else MUTED};")
        self.warn.setWordWrap(True)
        self.warn.setTextFormat(Qt.RichText)
        self.warn.setOpenExternalLinks(False)
        self.warn.linkActivated.connect(self._on_link)

        self.explain_box = QPlainTextEdit()
        self.explain_box.setReadOnly(True)
        self.explain_box.setMinimumHeight(168)
        self.explain_box.setPlaceholderText("正在请求 AI 解释…")
        self.explain_box.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.explain_box.setObjectName("explainBox")
        self.explain_box.setVisible(False)

        # 按钮行：复选框紧贴「允许执行」右侧，勾选状态由 UI 会话保存并在每次
        # 弹框时回显；用户再次弹框时取消勾选即可恢复逐条确认。
        self.chk_auto = QCheckBox("本次会话非高危命令全部允许执行")
        self.chk_auto.setObjectName("autoRunCheck")
        self.chk_auto.setChecked(bool(auto_approve_checked))
        self.chk_auto.setToolTip(
            "勾选后，非高危的修改类命令自动执行，不再逐一弹框；高危命令仍会"
            "单独弹红色确认框。状态在本会话内保持，取消勾选即恢复逐条确认。"
        )

        ok_btn = QPushButton("允许执行")
        ok_btn.setProperty("danger" if self._danger else "accent", True)
        no_btn = QPushButton("拒绝")
        ok_btn.clicked.connect(self.accept)
        no_btn.clicked.connect(self.reject)
        if not self._danger:
            ok_btn.setDefault(True)
            ok_btn.setAutoDefault(True)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(self.chk_auto)
        btn_row.addStretch(1)
        btn_row.addWidget(no_btn)

        self.chk_ack = None
        if self._danger:
            self.chk_ack = QCheckBox("我已知晓风险，确认执行")
            self.chk_ack.setObjectName("ackCheck")
            self.chk_ack.toggled.connect(ok_btn.setEnabled)
            ok_btn.setEnabled(False)
            # 取消是默认焦点，避免回车误触红色确认
            no_btn.setDefault(True)
            no_btn.setAutoDefault(True)
            no_btn.setFocus()
            layout.addWidget(self.chk_ack)
            first += 1

        layout.addWidget(title)
        layout.addWidget(info)
        layout.addWidget(code, 1)
        layout.addWidget(self.explain_box)
        layout.addWidget(self.warn)
        layout.addLayout(btn_row)
        self._layout = layout
        self._code_idx = layout.count() - 4
        self._explain_idx = layout.count() - 3

    # ------------------------------------------------------------ 提示行
    def _link_style(self) -> str:
        return f"color:{ACCENT}; text-decoration:underline;"

    def _warn_html(self) -> str:
        head = ("危险提示：该命令被判定为高危（可能不可逆）；不确定时请点“拒绝”"
                if self._danger else "执行前请确认命令内容无误；不确定时请点“拒绝”")
        if self._explain_open:
            return f'{head}。<a href="explain" style="{self._link_style()}">收起命令解释</a>'
        return (f'{head}，或先<a href="explain" style="{self._link_style()}">'
                "解释命令含义</a>。")

    def _on_link(self, href: str) -> None:
        if href == "explain":
            self._toggle_explain()

    # ------------------------------------------------------------ 解释
    def _ai_ready(self) -> bool:
        return self._explain_fn is not None or bool(
            str(self._ai.get("base_url") or "").strip()
            and str(self._ai.get("api_key") or "").strip()
        )

    def _toggle_explain(self) -> None:
        if self._explain_open:
            self._collapse()
            return
        if not self._ai_ready():
            QMessageBox.information(
                self, "未配置 AI 接口",
                "解释命令需要调用大模型。请先在“设置 → AI 大模型设置”里填写接口地址与 API Key。",
            )
            return
        self._expand()
        if self._explain_text:
            self.explain_box.setPlainText(self._explain_text)
            return
        self.explain_box.setPlainText("正在请求 AI 解释…")
        fn = self._explain_fn or (lambda cmds: explain_commands(self._ai, cmds))
        try:
            self._explain_task = BackgroundTask(fn, list(self.commands))
        except Exception as exc:  # noqa: BLE001
            self.explain_box.setPlainText(f"解释失败：{exc}")
            return
        self._explain_task.done.connect(self._on_explain_done)
        self._explain_task.failed.connect(self._on_explain_failed)
        self._explain_task.start()

    def _on_explain_done(self, text) -> None:
        body = str(text or "").strip()
        if not body:
            body = "模型没有返回内容，可稍后再点一次「解释命令含义」重试。"
        else:
            self._explain_text = body
        self.explain_box.setPlainText(body)

    def _on_explain_failed(self, msg: str) -> None:
        self.explain_box.setPlainText(f"AI 解释失败：{msg}\n\n可稍后再试，或直接按自己的判断点“允许执行 / 拒绝”。")

    def _expand(self) -> None:
        self._explain_open = True
        if self._base_size is None:
            self._base_size = (self.width(), self.height())
        self.explain_box.setVisible(True)
        # 命令区在展开后让出空间：多出来的高度给解释面板，命令区自己滚动
        self._code.setMaximumHeight(150)
        self._layout.setStretch(self._code_idx, 0)
        self._layout.setStretch(self._explain_idx, 1)
        self.warn.setText(self._warn_html())
        w, h = self._base_size
        self._resize_to(max(w, 680), max(h + 190, 540))

    def _collapse(self) -> None:
        self._explain_open = False
        self.explain_box.setVisible(False)
        self._code.setMaximumHeight(16777215)
        self._layout.setStretch(self._code_idx, 1)
        self._layout.setStretch(self._explain_idx, 0)
        self.warn.setText(self._warn_html())
        w, h = self._base_size or (self.width(), self.height())
        self._resize_to(w, h)

    def _resize_to(self, width: int, height: int) -> None:
        """展开/收起时自己算尺寸，并保证窗口完整留在屏幕内。"""
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            # 小屏幕 / 高缩放比下别硬撑：先按可用区域收一收
            width = min(width, max(620, area.width() - 40))
            height = min(height, max(340, area.height() - 40))
        self.resize(width, height)
        if screen is None:
            return
        geo = self.frameGeometry()
        x = min(max(geo.x(), area.left()), max(area.left(), area.right() - geo.width()))
        y = min(max(geo.y(), area.top()), max(area.top(), area.bottom() - geo.height()))
        if (x, y) != (geo.x(), geo.y()):
            self.move(x, y)

    def keyPressEvent(self, event) -> None:
        # Escape 等价于「拒绝」，保持与原按钮盒一致的行为
        if event.key() == Qt.Key_Escape:
            self.reject()
        else:
            super().keyPressEvent(event)



class AISettingsDialog(QDialog):
    """多套 AI 大模型设置：左侧列表切换 / 新增 / 删除，右侧编辑参数。

    只传 ``ai``（旧调用方式）时等价于「一条默认模型」，``values()`` 行为不变。
    """

    def __init__(self, parent, ai: dict, profiles: list[dict] | None = None,
                 active_id: str = ""):
        super().__init__(parent)
        self.setWindowTitle("AI 大模型设置")
        self.setMinimumWidth(720)
        self.setMinimumHeight(420)
        self._task = None
        self._active_id = str(active_id or "")
        seed = dict(ai or {})
        if profiles:
            self._profiles = [dict(x) for x in profiles]
        else:
            seed.setdefault("name", "千问（默认）")
            seed.setdefault("id", "default")
            self._profiles = [seed]
        for i, item in enumerate(self._profiles):
            item.setdefault("id", f"profile-{i}")
            item.setdefault("name", f"模型 {i + 1}")
        if not any(p["id"] == self._active_id for p in self._profiles):
            self._active_id = self._profiles[0]["id"]
        self._index = 0

        # ---------------- 左侧：模型列表 ----------------
        self.list = QListWidget()
        self.list.setFixedWidth(170)
        self.list.setToolTip("选中一个模型编辑；自然语言区右上角的下拉框决定当前用哪个")
        self.btn_add = QPushButton("新增模型")
        self.btn_del = QPushButton("删除模型")
        self.btn_add.clicked.connect(self._add_profile)
        self.btn_del.clicked.connect(self._del_profile)
        left_btns = QHBoxLayout()
        left_btns.setSpacing(6)
        left_btns.addWidget(self.btn_add)
        left_btns.addWidget(self.btn_del)
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(6)
        left.addWidget(QLabel("模型列表"))
        left.addWidget(self.list, 1)
        left.addLayout(left_btns)

        # ---------------- 右侧：参数表单 ----------------
        self.name_edit = QLineEdit()
        self.base_edit = QLineEdit(seed.get("base_url", ""))
        self.key_edit = QLineEdit(seed.get("api_key", ""))
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.model_edit = QLineEdit(seed.get("model", ""))
        self.rounds_spin = QSpinBox()
        self.rounds_spin.setRange(1, 60)
        self.rounds_spin.setValue(16)
        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(10, 900)
        self.timeout_spin.setSuffix(" 秒")
        self.timeout_spin.setValue(120)
        self.auto_chk = QCheckBox("查询类命令自动执行（不弹确认框）")
        self.auto_chk.setChecked(True)

        # 网络代理：内网模型服务常被"没开代理软件但系统代理还开着"坑到，给个一键直连
        self.proxy_combo = QComboBox()
        self.proxy_combo.addItem("跟随系统（自动）", "auto")
        self.proxy_combo.addItem("直连（不走代理）", "direct")
        self.proxy_combo.addItem("自定义代理…", "manual")
        self.proxy_combo.setToolTip("连不上内网或公网模型服务时，先试「直连」")
        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("http://127.0.0.1:7890")
        self.proxy_edit.setVisible(False)
        self.proxy_combo.currentIndexChanged.connect(
            lambda: self.proxy_edit.setVisible(self.proxy_combo.currentData() == "manual")
        )
        proxy_row = QWidget()
        proxy_lay = QHBoxLayout(proxy_row)
        proxy_lay.setContentsMargins(0, 0, 0, 0)
        proxy_lay.setSpacing(8)
        proxy_lay.addWidget(self.proxy_combo)
        proxy_lay.addWidget(self.proxy_edit, 1)

        form = QFormLayout()
        form.setSpacing(9)
        form.addRow("显示名称", self.name_edit)
        form.addRow("接口地址", self.base_edit)
        form.addRow("API Key", self.key_edit)
        form.addRow("模型名称", self.model_edit)
        form.addRow("最大轮次", self.rounds_spin)
        form.addRow("模型请求超时", self.timeout_spin)
        form.addRow("网络代理", proxy_row)
        form.addRow("", self.auto_chk)

        self.hint = QLabel(
            "接口需为 OpenAI 兼容格式（/chat/completions）。"
            "接口地址与模型名称留空时，自然语言指令区会置灰不可用。"
            "可以多配几套（例如千问、DeepSeek），在自然语言区右上角下拉切换。"
            "连不上时先看「网络代理」：内网服务选「直连」，公网服务确认代理软件已启动。"
            "「模型请求超时」只限制模型接口请求；命令执行不设超时，"
            "tail -f、下载、常驻服务可一直运行，只有点「停止」才中断。"
        )
        self.hint.setStyleSheet(f"color:{MUTED};")
        self.hint.setWordWrap(True)

        btn_test = QPushButton("测试当前接口")
        btn_test.clicked.connect(self._test)
        box = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        box.button(QDialogButtonBox.Save).setText("保存")
        box.button(QDialogButtonBox.Cancel).setText("取消")
        box.button(QDialogButtonBox.Save).setProperty("accent", True)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)

        bottom = QHBoxLayout()
        bottom.addWidget(btn_test)
        bottom.addStretch(1)
        bottom.addWidget(box)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(10)
        right.addLayout(form)
        right.addWidget(self.hint)
        right.addStretch(1)
        right.addLayout(bottom)

        body = QHBoxLayout()
        body.setSpacing(14)
        body.addLayout(left)
        body.addLayout(right, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(12)
        layout.addLayout(body, 1)

        self._fill_list()
        start = next((i for i, p in enumerate(self._profiles)
                      if p["id"] == self._active_id), 0)
        self.list.setCurrentRow(start)
        self._load(start)
        self.list.currentRowChanged.connect(self._on_row_changed)

    # ------------------------------------------------------------ 列表
    def _fill_list(self) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for p in self._profiles:
            self.list.addItem(str(p.get("name") or "未命名"))
        self.list.blockSignals(False)

    def _on_row_changed(self, row: int) -> None:
        if row < 0 or row >= len(self._profiles):
            return
        self._store_current()
        self._load(row)
        self._fill_list()
        self.list.blockSignals(True)
        self.list.setCurrentRow(row)
        self.list.blockSignals(False)

    def _store_current(self) -> None:
        if not (0 <= self._index < len(self._profiles)):
            return
        p = self._profiles[self._index]
        p.update(self.values(sync=False))

    def _load(self, row: int) -> None:
        p = self._profiles[row]
        self._index = row
        self.name_edit.setText(str(p.get("name") or ""))
        self.base_edit.setText(str(p.get("base_url") or ""))
        self.key_edit.setText(str(p.get("api_key") or ""))
        self.model_edit.setText(str(p.get("model") or ""))
        self.rounds_spin.setValue(int(p.get("max_rounds") or 16))
        self.timeout_spin.setValue(int(p.get("timeout") or 120))
        self.auto_chk.setChecked(bool(p.get("auto_readonly", True)))
        proxy = str(p.get("proxy") or "auto")
        if proxy in ("auto", "direct"):
            self.proxy_combo.setCurrentIndex(0 if proxy == "auto" else 1)
            self.proxy_edit.setText("")
        else:
            self.proxy_combo.setCurrentIndex(2)
            self.proxy_edit.setText(proxy)
        self.proxy_edit.setVisible(self.proxy_combo.currentData() == "manual")

    def _add_profile(self) -> None:
        import uuid
        self._store_current()
        pid = uuid.uuid4().hex[:12]
        self._profiles.append({
            "id": pid, "name": f"新模型 {len(self._profiles) + 1}",
            "base_url": "", "api_key": "", "model": "",
            "max_rounds": 16, "timeout": 120, "auto_readonly": True, "proxy": "auto",
        })
        self._fill_list()
        row = len(self._profiles) - 1
        self.list.blockSignals(True)
        self.list.setCurrentRow(row)
        self.list.blockSignals(False)
        self._load(row)
        self.name_edit.setFocus()

    def _del_profile(self) -> None:
        if len(self._profiles) <= 1:
            self.hint.setText("至少保留一套模型配置，不能全部删除。")
            self.hint.setStyleSheet(f"color:{WARN};")
            return
        row = self.list.currentRow()
        if row < 0:
            return
        removed = self._profiles.pop(row)
        if removed.get("id") == self._active_id:
            self._active_id = self._profiles[0]["id"]
        self._fill_list()
        row = min(row, len(self._profiles) - 1)
        self._index = row
        self.list.blockSignals(True)
        self.list.setCurrentRow(row)
        self.list.blockSignals(False)
        self._load(row)

    def _proxy_value(self) -> str:
        data = self.proxy_combo.currentData() or "auto"
        if data == "manual":
            return self.proxy_edit.text().strip() or "auto"
        return str(data)

    # ------------------------------------------------------------ 取值
    def values(self, sync: bool = True) -> dict:
        """当前表单对应的模型配置（兼容旧接口：单套参数字典）。"""
        p = self._profiles[self._index] if 0 <= self._index < len(self._profiles) else {}
        out = {
            "id": str(p.get("id") or "default"),
            "name": self.name_edit.text().strip() or "未命名",
            "base_url": self.base_edit.text().strip(),
            "api_key": self.key_edit.text().strip(),
            "model": self.model_edit.text().strip(),
            "max_rounds": int(self.rounds_spin.value()),
            "timeout": int(self.timeout_spin.value()),
            "auto_readonly": self.auto_chk.isChecked(),
            "proxy": self._proxy_value(),
        }
        if sync:
            p.update(out)
        return out

    def all_profiles(self) -> list[dict]:
        """保存时取全部模型（含正在编辑的这一条）。"""
        self._store_current()
        return [dict(p) for p in self._profiles]

    def active_id(self) -> str:
        return self._active_id

    def _test(self) -> None:
        v = self.values()
        if not v["base_url"] or not v["model"]:
            self.hint.setText("请先填写接口地址与模型名称，再测试接口。")
            self.hint.setStyleSheet(f"color:{WARN};")
            return
        client = QwenClient(v["base_url"], v["api_key"], v["model"], timeout=20,
                            proxy=v.get("proxy") or "auto")
        self.hint.setText("正在请求模型…")
        self.hint.setStyleSheet(f"color:{WARN};")
        self._task = BackgroundTask(
            client.chat, [{"role": "user", "content": "只回复两个字：可用"}], 0.0, 32
        )
        self._task.done.connect(lambda r: (self.hint.setText(
            f"接口可用，模型返回：{str(r).strip()[:60]}"
            + (f"（{net_note()}）" if net_note() else "")),
            self.hint.setStyleSheet(f"color:{OK};")))
        self._task.failed.connect(lambda m: (self.hint.setText(f"接口不可用：{m}"),
                                             self.hint.setStyleSheet(f"color:{DANGER};")))
        self._task.start()


class QuickCommandEditDialog(QDialog):
    """单条快捷命令输入弹窗：显示名称 + 命令内容。"""

    def __init__(self, parent=None, label: str = "", cmd: str = "", editing: bool = False):
        super().__init__(parent)
        self.setWindowTitle("编辑快捷命令" if editing else "新增快捷命令")
        self.setMinimumWidth(420)
        form = QFormLayout(self)
        self.name_edit = QLineEdit(label)
        self.name_edit.setPlaceholderText("如：查看磁盘使用率")
        self.cmd_edit = QLineEdit(cmd)
        self.cmd_edit.setPlaceholderText("如：df -h")
        form.addRow("显示名称：", self.name_edit)
        form.addRow("命令内容：", self.cmd_edit)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.button(QDialogButtonBox.Ok).setText("确定")
        box.button(QDialogButtonBox.Cancel).setText("取消")
        box.button(QDialogButtonBox.Ok).setProperty("accent", True)
        box.accepted.connect(self._on_ok)
        box.rejected.connect(self.reject)
        form.addRow(box)

    def _on_ok(self) -> None:
        if not self.name_edit.text().strip() or not self.cmd_edit.text().strip():
            QMessageBox.information(self, "提示", "请填写显示名称和命令内容。")
            return
        self.accept()

    @property
    def values(self) -> dict:
        return {"label": self.name_edit.text().strip(), "cmd": self.cmd_edit.text().strip()}


class QuickCommandsDialog(QDialog):
    """快捷命令管理：新增、编辑、删除、上移/下移调整顺序。

    新增 / 编辑均通过弹窗填写；每次增删改排序后立即通过 ``changed`` 信号
    写回配置，不再需要底部的「保存 / 取消」。关闭用右上角 × 即可。
    """

    changed = Signal(list)

    def __init__(self, parent=None, commands: list[dict] | None = None):
        super().__init__(parent)
        self.setWindowTitle("快捷命令管理")
        self.resize(560, 420)
        self._items = [
            {"label": str(q.get("label") or ""), "cmd": str(q.get("cmd") or "")}
            for q in (commands or [])
            if isinstance(q, dict) and (q.get("label") or q.get("cmd"))
        ]

        root = QVBoxLayout(self)
        tip = QLabel("双击列表项或选中后点「编辑」修改；每次改动即时生效，关闭窗口即可。")
        tip.setStyleSheet(f"color:{MUTED};")
        tip.setWordWrap(True)
        root.addWidget(tip)

        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _it: self.edit_item())
        root.addWidget(self.list, 1)

        ops = QHBoxLayout()
        btn_add = QPushButton("新增")
        btn_add.clicked.connect(self.add_item)
        btn_edit = QPushButton("编辑")
        btn_edit.clicked.connect(self.edit_item)
        btn_del = QPushButton("删除")
        btn_del.clicked.connect(self.delete_item)
        btn_up = QPushButton("上移")
        btn_up.clicked.connect(lambda: self.move_item(-1))
        btn_down = QPushButton("下移")
        btn_down.clicked.connect(lambda: self.move_item(1))
        for b in (btn_add, btn_edit, btn_del, btn_up, btn_down):
            ops.addWidget(b)
        ops.addStretch(1)
        root.addLayout(ops)

        self._render()

    # -------------------------------------------------------------- 内部
    def _render(self, select: int = -1) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for q in self._items:
            self.list.addItem(f"{q['label']}  ·  {q['cmd']}")
        self.list.blockSignals(False)
        if self._items:
            self.list.setCurrentRow(max(0, min(select, len(self._items) - 1)))

    def _emit_changed(self) -> None:
        self.changed.emit([dict(q) for q in self._items])

    # -------------------------------------------------------------- 操作
    def add_item(self) -> None:
        dlg = QuickCommandEditDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        item = dlg.values
        self._items.append(item)
        self._render(len(self._items) - 1)
        self._emit_changed()

    def edit_item(self) -> None:
        row = self.list.currentRow()
        if not (0 <= row < len(self._items)):
            QMessageBox.information(self, "提示", "请先在列表选中一条快捷命令。")
            return
        cur = self._items[row]
        dlg = QuickCommandEditDialog(self, cur["label"], cur["cmd"], editing=True)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._items[row] = dlg.values
        self._render(row)
        self._emit_changed()

    def delete_item(self) -> None:
        row = self.list.currentRow()
        if not (0 <= row < len(self._items)):
            return
        self._items.pop(row)
        self._render(min(row, len(self._items) - 1) if self._items else -1)
        self._emit_changed()

    def move_item(self, delta: int) -> None:
        row = self.list.currentRow()
        target = row + delta
        if not (0 <= row < len(self._items)) or not (0 <= target < len(self._items)):
            return
        self._items[row], self._items[target] = self._items[target], self._items[row]
        self._render(target)
        self._emit_changed()

    @property
    def commands(self) -> list[dict]:
        return [dict(q) for q in self._items]
