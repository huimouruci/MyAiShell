"""密码输入框：所有字符一律掩码显示。

``su`` / ``sudo`` 这类命令的密码提示只有在那条 pty 里回答才有意义。
过去为便于输入会留最后一位明文，慢速输入可被肩窥 / 录屏逐字符还原；
现在真实密码只存在 ``_secret`` 中，界面永远只显示等长星号。
退格 / Ctrl+V 同步更新，光标始终钉在末尾。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLineEdit

MASK = "*"


class MaskedPasswordEdit(QLineEdit):
    """掩码密码框，回车提交、Esc 取消。"""

    submitted = Signal(str)
    cancelled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._secret = ""
        self.setEchoMode(QLineEdit.Normal)       # 显示的是我们自己拼的掩码串
        self.setContextMenuPolicy(Qt.NoContextMenu)   # 右键粘贴会绕过掩码，禁掉
        self.setPlaceholderText("输入密码（全程掩码显示）")

    # ------------------------------------------------------------------ API
    def secret(self) -> str:
        return self._secret

    def clear_secret(self) -> None:
        self._secret = ""
        self.setText("")

    # ------------------------------------------------------------------ 内部
    def _refresh(self) -> None:
        shown = MASK * len(self._secret)
        self.setText(shown)
        self.setCursorPosition(len(shown))

    def _append(self, text: str) -> None:
        self._secret += text
        self._refresh()

    # ------------------------------------------------------------------ 事件
    def keyPressEvent(self, event):  # noqa: N802
        key = event.key()
        mods = event.modifiers()

        if key in (Qt.Key_Return, Qt.Key_Enter):
            # 若密码来自剪贴板，提交后立刻清掉剪贴板中的明文副本
            try:
                from PySide6.QtWidgets import QApplication
                cb = QApplication.clipboard()
                if cb.text() == self._secret:
                    cb.setText("")
            except Exception:
                pass
            self.submitted.emit(self._secret)
            return
        if key == Qt.Key_Escape:
            self.cancelled.emit()
            return
        if key in (Qt.Key_Backspace, Qt.Key_Delete):
            self._secret = self._secret[:-1]
            self._refresh()
            return
        if mods & Qt.ControlModifier and key == Qt.Key_V:
            self._append(self._clipboard())
            return
        if mods & Qt.ControlModifier and key == Qt.Key_U:
            self.clear_secret()
            return

        text = event.text()
        if text and text.isprintable() and not (mods & (Qt.ControlModifier | Qt.AltModifier)):
            self._append(text)
            return
        # 方向键、Home/End、Tab 等一律忽略：光标永远在末尾，掩码才对得上
        event.ignore()

    def _clipboard(self) -> str:
        from PySide6.QtWidgets import QApplication

        cb = QApplication.clipboard()
        return (cb.text() or "").replace("\n", "").replace("\r", "")
