"""首次 SSH 连接的主机密钥确认（TOFU）。

连接发生在后台线程，确认框必须在 Qt 主线程弹出；用 BlockingQueuedConnection
把询问投递到主线程并等待结果。没有 QApplication（例如脚本调用）时一律拒绝，
避免静默信任陌生主机密钥。
"""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QMetaObject, QObject, Qt, QThread, Q_ARG, Q_RETURN_ARG, Slot
from PySide6.QtWidgets import QMessageBox

_PROMPTER: QObject | None = None


class _Prompter(QObject):
    @Slot(str, str, str, int, result=bool)
    def confirm(self, entry: str, fingerprint: str, host: str, port: int) -> bool:
        text = (f"首次连接 {host}:{port}，尚未记录主机密钥。\n\n"
                f"SHA256 指纹：{fingerprint}\n\n"
                "请与服务器管理员核对指纹；确认无误后再连接。"
                "若这是中间人攻击，继续连接会泄露密码。")
        answer = QMessageBox.question(
            None, "确认主机密钥", text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes


def install() -> None:
    """在 QApplication 创建后调用，安装主线程确认器。"""
    global _PROMPTER
    if QCoreApplication.instance() is not None and _PROMPTER is None:
        _PROMPTER = _Prompter()


def confirm_host_key(entry: str, fingerprint: str, host: str, port: int) -> bool:
    app = QCoreApplication.instance()
    if app is None or _PROMPTER is None:
        return False
    if QThread.currentThread() == app.thread():
        return bool(_PROMPTER.confirm(entry, fingerprint, host, port))
    # PySide6 6.12 的 Q_RETURN_ARG 只收一个类型参数，invokeMethod 直接返回槽的
    # 返回值；旧的「Q_RETURN_ARG(bool, result) + ok」写法会抛
    # Q_RETURN_ARG() takes exactly one argument (2 given)，连不上服务器。
    result = QMetaObject.invokeMethod(
        _PROMPTER, "confirm", Qt.ConnectionType.BlockingQueuedConnection,
        Q_RETURN_ARG(bool),
        Q_ARG(str, entry), Q_ARG(str, fingerprint), Q_ARG(str, host), Q_ARG(int, int(port)),
    )
    return bool(result)
