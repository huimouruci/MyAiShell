"""MCP 服务设置对话框。

让用户开关 MyAIShell 的 MCP 服务、设置监听地址 / 端口 / 访问令牌，并展示客户端
要填写的连接地址。配置写入 ``store.data["mcp"]``；确定后由主窗口按新配置启停服务。
"""
from __future__ import annotations

import re
import secrets

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QSpinBox, QVBoxLayout,
)


class McpDialog(QDialog):
    def __init__(self, parent, config: dict, status_text: str, endpoint: str):
        super().__init__(parent)
        self.setWindowTitle("MCP 服务设置")
        self.setMinimumWidth(460)
        self._config = dict(config)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        self.chk_enable = QCheckBox("启用 MCP 服务（允许其它大模型/工具连接并下达命令）")
        self.chk_enable.setChecked(bool(self._config.get("enabled")))
        lay.addWidget(self.chk_enable)

        form = QFormLayout()
        form.setSpacing(8)
        form.setContentsMargins(0, 0, 0, 0)

        self.edit_host = QLineEdit(self._config.get("host") or "127.0.0.1")
        self.edit_host.setPlaceholderText("127.0.0.1（仅本机）；0.0.0.0 允许局域网")
        form.addRow("监听地址", self.edit_host)

        self.spin_port = QSpinBox()
        self.spin_port.setRange(1, 65535)
        self.spin_port.setValue(int(self._config.get("port") or 18765))
        form.addRow("端口", self.spin_port)

        self.chk_lan_http = QCheckBox("我确认仅在可信网络 / VPN 内使用明文 HTTP")
        self.chk_lan_http.setChecked(bool(self._config.get("allow_lan_http")))
        form.addRow("非本机监听", self.chk_lan_http)

        perms = set(self._config.get("permissions") or ("read", "connect", "execute"))
        self.chk_perm_read = QCheckBox("读取")
        self.chk_perm_read.setChecked("read" in perms)
        self.chk_perm_connect = QCheckBox("连接")
        self.chk_perm_connect.setChecked("connect" in perms)
        self.chk_perm_execute = QCheckBox("执行")
        self.chk_perm_execute.setChecked("execute" in perms)
        perm_row = QHBoxLayout()
        for w in (self.chk_perm_read, self.chk_perm_connect, self.chk_perm_execute):
            perm_row.addWidget(w)
        perm_row.addStretch(1)
        form.addRow("令牌权限", perm_row)

        row_token = QHBoxLayout()
        self.edit_token = QLineEdit(self._config.get("token") or "")
        self.edit_token.setEchoMode(QLineEdit.Password)
        self.edit_token.setPlaceholderText("至少 32 位字母数字；可点右侧按钮生成 192 bit 随机令牌")
        btn_gen = QPushButton("生成随机令牌")
        btn_gen.setFixedHeight(30)
        btn_gen.setToolTip("生成 192 bit 随机令牌（48 位十六进制）")
        btn_gen.clicked.connect(self._gen_token)
        btn_show = QPushButton("显示/隐藏")
        btn_show.setFixedHeight(30)
        btn_show.setCheckable(True)
        btn_show.toggled.connect(lambda on: self.edit_token.setEchoMode(
            QLineEdit.Normal if on else QLineEdit.Password))
        row_token.addWidget(self.edit_token, 1)
        row_token.addWidget(btn_gen)
        row_token.addWidget(btn_show)
        form.addRow("访问令牌", row_token)
        lay.addLayout(form)

        self.lbl_status = QLabel(status_text)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setProperty("role", "hint")
        lay.addWidget(self.lbl_status)

        self.lbl_endpoint = QLabel(f"客户端连接地址：<b>{endpoint}</b>" if endpoint else "")
        self.lbl_endpoint.setWordWrap(True)
        self.lbl_endpoint.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.lbl_endpoint)

        hint = QLabel(
            "说明：MCP 服务让 Claude Desktop、Cursor、自建 Agent 等任意支持 MCP 的客户端，"
            "通过本地址查询 MyAIShell 已配置的服务器，并向其发送命令。命令执行具有等价"
            "于直接在服务器上操作的能力，请仅在可信环境启用，并妥善保管令牌。")
        hint.setWordWrap(True)
        hint.setProperty("role", "hint")
        lay.addWidget(hint)

        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)

    def _gen_token(self) -> None:
        self.edit_token.setEchoMode(QLineEdit.Normal)
        self.edit_token.setText(secrets.token_hex(24))

    def config(self) -> dict:
        token = (self.edit_token.text() or "").strip()
        enabled = self.chk_enable.isChecked()
        if enabled:
            if len(token) < 32 or not re.fullmatch(r"[A-Za-z0-9_\-]{32,256}", token):
                raise ValueError("访问令牌至少 32 位，且只能包含字母、数字、下划线和连字符；请点「生成随机令牌」。")
            host = (self.edit_host.text() or "127.0.0.1").strip()
            if host not in ("127.0.0.1", "::1", "localhost") and not self.chk_lan_http.isChecked():
                raise ValueError("监听非本机地址会通过明文 HTTP 传输令牌；请确认仅在可信网络 / VPN 使用，并勾选确认项。")
        if not (self.chk_perm_read.isChecked() or self.chk_perm_connect.isChecked()
                or self.chk_perm_execute.isChecked()):
            raise ValueError("至少要给令牌授予一项权限。")
        permissions = []
        for flag, name in ((self.chk_perm_read, "read"), (self.chk_perm_connect, "connect"),
                           (self.chk_perm_execute, "execute")):
            if flag.isChecked():
                permissions.append(name)
        return {
            "enabled": enabled,
            "host": (self.edit_host.text() or "127.0.0.1").strip(),
            "port": int(self.spin_port.value()),
            "token": token,
            "allow_lan_http": self.chk_lan_http.isChecked(),
            "permissions": permissions,
        }
