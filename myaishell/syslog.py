"""全量系统日志：事无巨细记录运行时行为到 ``log/syslog.log``。

与 ``oplog``（按主机 IP 分文件、只记业务动作）不同，syslog 记录的是「程序运行
本身」：启动 / 退出、每个连接与命令、文件传输的每个阶段、切页、异常（含后台线程
与 Qt 消息）、看门狗复位等。目的是任何卡死 / 闪退都能从日志里看到最后做了什么。

设计要点（沿用 oplog 的约束）：
  * 写日志绝不影响主程序：所有 IO 吞掉异常，失败静默忽略。
  * 绝不落盘密码 / 密钥：与 oplog 同一套脱敏规则。
  * 线程安全：所有写入共用一把锁，后台线程可直接调用。
  * 单文件超过 20 MB 轮转出 syslog.1.log；syslog 要留得多，上限比 oplog 宽。
  * 每行压平换行，一条日志占一行，记事本可直接看。
"""
from __future__ import annotations

import os
import re
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

from .config_store import base_dir

# syslog 上限放宽到 20 MB（要事无巨细）
MAX_BYTES = 20 * 1024 * 1024

_BREAKS = ("\r\n", "\r", "\n", "\v", "\f", "\x85", "\u2028", "\u2029")
_MAX_DETAIL = 4096
from .redact import mask as _mask_shared  # noqa: E402

_LOCK = threading.RLock()
_PATH: Path | None = None


def syslog_path() -> Path:
    """syslog 文件路径：程序工作目录 / log / syslog.log。"""
    return base_dir() / "log" / "syslog.log"


def _flat(text: object) -> str:
    s = "" if text is None else str(text)
    for br in _BREAKS:
        s = s.replace(br, "\\n")
    return s


def _mask(text: str) -> str:
    if len(text) > _MAX_DETAIL:
        text = text[:_MAX_DETAIL] + f"...[截断，原始 {len(text)} 字符]"
    return _mask_shared(text)


def _escape_field(text: str) -> str:
    """转义字段分隔符，避免文件名里的 `|` 伪造出新的日志字段。"""
    return str(text).replace("\\", "\\\\").replace("|", "\\|")


def _rotate(path: Path) -> None:
    """轮转保留 5 份带序号备份，不再覆盖式只留 1 份。"""
    try:
        if not path.exists() or path.stat().st_size <= MAX_BYTES:
            return
        for i in range(5, 1, -1):
            src = path.with_name(f"syslog.{i - 1}.log")
            if src.exists():
                os.replace(src, path.with_name(f"syslog.{i}.log"))
        os.replace(path, path.with_name("syslog.1.log"))
    except Exception:
        pass


def write(level: str, where: str, event: str, detail: object = "") -> None:
    """写一条系统日志：时间 | 级别 | 模块 | 事件 | 详情。失败静默忽略。"""
    with _LOCK:
        try:
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            fields = [ts, level, where, _flat(event), _mask(_flat(detail))]
            line = " | ".join(_escape_field(f) for f in fields)
            path = syslog_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            # 日志目录只保证「当前用户能读写」（恢复继承 + 追加授权），
            # 不做 /inheritance:r 式的独占收紧：日志要能随时打开、能被管理员查看。
            try:
                from .config_store import _allow_dir_access
                _allow_dir_access(path.parent)
            except Exception:
                pass
            _rotate(path)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass


def debug(where: str, event: str, detail: object = "") -> None:
    write("DEBUG", where, event, detail)


def info(where: str, event: str, detail: object = "") -> None:
    write("INFO", where, event, detail)


def warning(where: str, event: str, detail: object = "") -> None:
    write("WARN", where, event, detail)


def error(where: str, event: str, detail: object = "") -> None:
    write("ERROR", where, event, detail)


def critical(where: str, event: str, detail: object = "") -> None:
    write("FATAL", where, event, detail)


def exception(where: str, event: str, exc: BaseException | None = None) -> None:
    """把异常连同完整堆栈写进 syslog（含 ``ChainMap`` 里的上下文异常）。"""
    if exc is not None:
        text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    else:
        text = traceback.format_exc()
    write("ERROR", where, event, text)


def install_hooks() -> None:
    """安装全局异常钩子：主线程、后台线程都要落盘。

    只补充日志，不改变异常原本的处理流程；后者仍由 app._log_exception 弹框提示。
    可重复调用，不会重复安装。
    """
    global _PATH
    if getattr(install_hooks, "_done", False):
        return
    install_hooks._done = True  # type: ignore[attr-defined]

    # 主线程未捕获异常：包一层，先写 syslog 再调用原钩子
    prev = sys.excepthook

    def _hook(exc_type, exc_value, exc_tb):
        try:
            text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
            write("FATAL", "excepthook", "主线程未捕获异常", text)
        except Exception:
            pass
        try:
            if prev is not None:
                prev(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    sys.excepthook = _hook

    # 后台线程未捕获异常：默认只打印到 stderr，这里同时落盘
    def _thread_hook(args):
        try:
            name = getattr(getattr(args, "thread", None), "name", "thread")
            text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
            write("FATAL", "thread:" + str(name), "后台线程未捕获异常", text)
        except Exception:
            pass

    try:
        threading.excepthook = _thread_hook
    except Exception:
        pass


def install_qt_hook() -> None:
    """把 Qt 的 qDebug/qWarning/qCritical/qFatal 也写进 syslog。"""
    if getattr(install_qt_hook, "_done", False):
        return
    install_qt_hook._done = True  # type: ignore[attr-defined]
    try:
        from PySide6.QtCore import qInstallMessageHandler

        def _handler(mode, context, message):
            try:
                level = {0: "DEBUG", 1: "WARN", 2: "FATAL", 3: "FATAL"}.get(int(mode), "INFO")
                where = "qt"
                try:
                    fn = getattr(context, "file", "") or ""
                    if fn:
                        where = "qt:" + os.path.basename(str(fn))
                except Exception:
                    pass
                write(level, where, "Qt 消息", message)
            except Exception:
                pass

        qInstallMessageHandler(_handler)
    except Exception:
        pass
