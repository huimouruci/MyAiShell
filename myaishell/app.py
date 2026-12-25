"""程序入口。"""
from __future__ import annotations

import faulthandler
import os
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path


def _log_exception(exc_type, exc_value, exc_tb) -> None:
    text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    # syslog.install_hooks() 已把主线程异常记为 FATAL，这里不再重复写一条。
    try:
        from .config_store import config_dir
        from .redact import mask

        log = config_dir() / "error.log"
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(mask(text) + "\n")
        # error.log 与配置同目录，继承配置目录的 ACL 即可；
        # 不再单独收紧（属主是 Administrators 时会「拒绝访问」，日志必须可访问）。
    except Exception:
        pass
    sys.stderr.write(text)
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        if QApplication.instance():
            QMessageBox.critical(None, "程序异常", text[-1500:])
    except Exception:
        pass


_CRASH_DIAG_INSTALLED = False


def _install_crash_diagnostics() -> None:
    """windowed 构建也要留下闪退现场（2026-12-09 ucrtbase 0xc0000409 闪退修复）。

    那次闪退是 C++ 层 fast-fail / abort：Python 的 excepthook、threading.excepthook
    和 Qt 的 qInstallMessageHandler 都来不及写盘，而 console=False 又把 stderr
    丢掉，syslog 最后一条停在「连接/开始」，事后只剩 WER 的一条「ucrtbase.dll
    出错」。三层补强：

      1. faulthandler 把致命信号（SIGSEGV/SIGABRT/栈溢出）的 Python 栈写进
         ``log/crash.log``，文件句柄保持打开直到进程结束；
      2. ``sys.unraisablehook`` 记录 Python 已放弃传播的异常（析构期异常等）；
      3. 每 30 秒把进程 WorkSet / 提交内存写进 syslog，闪退前若出现内存爬升
         就能直接看出来，不必再靠猜。

    任何一步失败都静默忽略，绝不影响主程序。
    """
    global _CRASH_DIAG_INSTALLED
    if _CRASH_DIAG_INSTALLED:
        return
    _CRASH_DIAG_INSTALLED = True

    try:
        from .config_store import base_dir
        crash_log = base_dir() / "log" / "crash.log"
        crash_log.parent.mkdir(parents=True, exist_ok=True)
        fh = crash_log.open("a", encoding="utf-8", buffering=1)
        # 保持引用，防止句柄被 GC 关闭后 faulthandler 写到一个已关闭的文件
        globals()["_CRASH_LOG_FH"] = fh
        fh.write(f"\n=== 启动 {datetime.now():%Y-%m-%d %H:%M:%S} pid={os.getpid()} ===\n")
        fh.flush()
        faulthandler.enable(file=fh, all_threads=True)
    except Exception:
        pass

    try:
        prev = sys.unraisablehook

        def _unraisable(args) -> None:
            try:
                detail = "".join(traceback.format_exception(
                    args.exc_type, args.exc_value, args.exc_traceback))
                from . import syslog
                syslog.error("unraisable", "Python 放弃传播的异常",
                             f"{getattr(args, 'err_msg', '') or ''} | {detail}")
            except Exception:
                pass
            try:
                prev(args)
            except Exception:
                pass

        sys.unraisablehook = _unraisable
    except Exception:
        pass

    def _memory_watch() -> None:
        try:
            import ctypes
            from ctypes import wintypes

            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            psapi = ctypes.windll.psapi
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            handle = ctypes.windll.kernel32.GetCurrentProcess()
            while True:
                time.sleep(30)
                try:
                    counters = _PMC()
                    counters.cb = ctypes.sizeof(_PMC)
                    if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                        continue
                    from . import syslog
                    syslog.info("app", "内存快照",
                                f"workset={counters.WorkingSetSize // 1048576}MB "
                                f"commit={counters.PagefileUsage // 1048576}MB")
                except Exception:
                    pass
        except Exception:
            return

    threading.Thread(target=_memory_watch, name="mem-watch", daemon=True).start()


def asset_path(name: str) -> Path:
    """资源路径：打包后取 PyInstaller 解包目录，源码运行取项目根。"""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "assets" / name


def main() -> int:
    sys.excepthook = _log_exception
    # 全量系统日志：主线程 / 后台线程异常都落盘到 log/syslog.log
    try:
        from . import syslog
        syslog.install_hooks()
        syslog.info("app", "程序启动", f"pid={os.getpid()} argv={sys.argv[1:]}")
        _install_crash_diagnostics()
    except Exception:
        pass
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")

    # 让 Windows 任务栏稳定显示本程序图标：PyInstaller 单文件默认 AppID 取自临时解包路径，
    # 会导致任务栏按钮没有图标（或显示成空白/默认图标）。显式固定一个稳定 AppID 即可修复。
    # 必须在创建任何窗口 / QApplication 之前调用。
    try:
        import ctypes
        from ctypes import wintypes
        _sh = ctypes.windll.shell32
        _sh.SetCurrentProcessExplicitAppUserModelID.argtypes = [wintypes.LPCWSTR]
        _sh.SetCurrentProcessExplicitAppUserModelID(u"MyAIShell.Desktop.Shell.1")
    except Exception:
        pass

    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QFont, QIcon
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:  # pragma: no cover
        sys.stderr.write(f"缺少 PySide6 依赖：{exc}\n")
        return 2

    from .main_window import MainWindow
    from .theme import QSS

    try:
        syslog.install_qt_hook()
    except Exception:
        pass

    app = QApplication(sys.argv)
    # 唯一一次系统根证书加载放在主线程完成：Python 3.13 的 build_opener 会重新
    # 枚举 Windows 证书库，在后台 AI 线程重复调用曾导致 OpenSSL C 层 Aborted 闪退。
    try:
        from . import net
        net.warmup()
    except Exception:
        pass
    # 首次 SSH 连接的主机密钥确认框必须在主线程弹出
    try:
        from .hostkey_ui import install as install_hostkey_prompt
        install_hostkey_prompt()
    except Exception:
        pass
    app.setApplicationName("MyAIShell")
    # 显示名与窗口标题保持一致，避免标题栏出现冗余的「 - MyAIShell 服务器管理」后缀
    app.setApplicationDisplayName("MyAIShell服务器与网络管理系统")
    app.setOrganizationName("MyAIShell")
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setStyleSheet(QSS)
    icon = asset_path("myaishell.ico")
    if icon.exists():
        qicon = QIcon(str(icon))
        app.setWindowIcon(qicon)
    else:
        qicon = QIcon()

    win = MainWindow()
    # 显式把图标设到主窗口：Windows 任务栏按钮直接读取顶层窗口 HWND 的图标，
    # 仅靠 app.setWindowIcon 在部分 Qt/Win 组合下不会落到任务栏，必须再设一次。
    if not qicon.isNull():
        win.setWindowIcon(qicon)
    win.showMaximized()          # 默认最大化启动；F11 仍是全屏

    try:
        syslog.info("app", "窗口已显示，进入事件循环")
    except Exception:
        pass
    code = app.exec()
    try:
        syslog.info("app", "程序正常退出", f"exit_code={code}")
    except Exception:
        pass
    return code
