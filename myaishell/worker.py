"""轻量后台任务：把阻塞操作放到线程里，用信号回主线程。"""
from __future__ import annotations

import threading
import traceback

from PySide6.QtCore import QObject, Signal


class _Bridge(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(object)


class BackgroundTask(QObject):
    """用法：
        task = BackgroundTask(fn, arg1, kw=1)
        task.bridge.done.connect(handler)
        task.start()
    """

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.bridge = _Bridge()
        self._thread: threading.Thread | None = None
        self.cancelled = threading.Event()

    @property
    def done(self):
        return self.bridge.done

    @property
    def failed(self):
        return self.bridge.failed

    def progress(self, value) -> None:
        """供 fn 内部调用（任意线程）。"""
        self.bridge.progress.emit(value)

    def cancel(self) -> None:
        """请求取消：任务函数可通过 .cancelled 自行检查；不会强杀线程。"""
        self.cancelled.set()

    def start(self) -> "BackgroundTask":
        def runner():
            try:
                if self.cancelled.is_set():
                    return
                result = self.fn(*self.args, **self.kwargs)
                if self.cancelled.is_set():
                    return
                self.bridge.done.emit(result)
            except Exception as exc:  # noqa: BLE001
                detail = f"{type(exc).__name__}: {exc}"
                if not str(exc):
                    detail = traceback.format_exc(limit=3)
                try:
                    from . import syslog
                    syslog.exception("worker", "任务异常", exc)
                except Exception:
                    pass
                self.bridge.failed.emit(detail)

        self._thread = threading.Thread(target=runner, daemon=True)
        self._thread.start()
        return self
