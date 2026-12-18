"""按主机 IP 分文件记录操作日志。

每个主机一个日志文件，放在「程序工作目录 / log」下（目录基准复用
``config_store.base_dir``：打包后是 exe 同目录，源码运行是项目根）。
日志是纯文本，一行一条，字段用 " | " 分隔，直接用记事本就能看。

设计要点：
  * 写日志绝不影响主程序：所有 IO 都吞掉异常，失败静默忽略。
  * 绝不落盘密码 / 密钥：写盘前对整行做一次脱敏。
  * 线程安全：所有读写共用一把锁。
  * 单文件超过 5 MB 时轮转出 <name>.1.log。
"""
from __future__ import annotations

import os
import re
import threading
from datetime import datetime
from pathlib import Path

from .config_store import base_dir

# 单个日志文件的体积上限（字节）
MAX_BYTES = 5 * 1024 * 1024

# 文件名里不允许出现的字符：路径分隔符、Windows 保留字符、空白与控制字符
_BAD_CHAR_RE = re.compile(r'[\\/:*?"<>|\s\x00-\x1f\x7f]')

# 需要压平的换行符，统一变字面量 \n，保证一条日志只占一行
_LINE_BREAKS = ("\r\n", "\r", "\n", "\v", "\f", "\x85", "\u2028", "\u2029")

# 脱敏规则：至少覆盖 sk- 开头的 key 与 password=xxx，大小写不敏感；
# 另尽力覆盖 -p<密码> 这类命令行形式。命中整段替换成 ***。
from .redact import mask as _mask_shared  # noqa: E402

# 复用统一脱敏规则，避免与 syslog 漂移
def _mask_secrets(text: str) -> str:  # noqa: F811
    return _mask_shared(text)

_SECRET_PATTERNS = ()  # 兼容旧引用；实际规则已迁到 redact.py

# Windows 保留设备名，用作文件名会导致写文件失败
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"COM{i}" for i in range(1, 10)
} | {
    f"LPT{i}" for i in range(1, 10)
}

# 所有读写共用一把锁，保证多线程下不丢行、不串行错乱
_LOCK = threading.Lock()


def log_dir() -> Path:
    """日志目录：程序工作目录下的 log 文件夹（纯计算，不负责建目录）。"""
    return base_dir() / "log"


def _safe_host(host: str) -> str:
    """把主机串清洗成单个安全文件名：不含路径分隔符，防目录穿越。"""
    text = str(host or "").strip()
    cleaned = _BAD_CHAR_RE.sub("_", text)
    # 去掉开头的点：避免 ".." 被当成路径、也避免生成隐藏文件
    cleaned = cleaned.lstrip(".")
    if not cleaned:
        return "unknown"
    # 避开 Windows 保留设备名（带任意扩展名都算），否则写文件会失败
    if cleaned.split(".", 1)[0].upper() in _WINDOWS_RESERVED:
        cleaned = "_" + cleaned
    return cleaned


def log_path(host: str) -> Path:
    """该主机对应的日志文件路径，例如 log/192.0.2.31.log。"""
    return log_dir() / (_safe_host(host) + ".log")


def _flatten(text: str) -> str:
    """把字段里的换行压平成字面量 \n，保证一条日志只占一行。"""
    s = "" if text is None else str(text)
    for br in _LINE_BREAKS:
        s = s.replace(br, "\\n")
    return s


def _mask(text: str) -> str:
    """抹掉密码 / 密钥（统一规则，见 redact.py）。"""
    return _mask_shared(text)


def _rotate_if_needed(path: Path) -> None:
    """当前文件超过上限时轮转，保留最近 5 份带序号备份。"""
    try:
        if not path.exists() or path.stat().st_size <= MAX_BYTES:
            return
        for i in range(5, 1, -1):
            src = path.with_name(f"{path.stem}.{i - 1}.log")
            if src.exists():
                os.replace(src, path.with_name(f"{path.stem}.{i}.log"))
        os.replace(path, path.with_name(f"{path.stem}.1.log"))
    except Exception:
        pass


def _escape_field(text: str) -> str:
    """转义字段分隔符，避免远端文件名里的 `|` 伪造日志字段。"""
    return str(text).replace("\\", "\\\\").replace("|", "\\|")


def write(host: str, category: str, action: str,
          detail: str = "", result: str = "") -> None:
    """写一条操作日志：时间戳 | 类别 | 动作 | 详情 | 结果。失败静默忽略。"""
    with _LOCK:
        try:
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            parts = [_flatten(x) for x in (ts, category, action, detail, result)]
            line = _mask(" | ".join(_escape_field(p) for p in parts))
            path = log_path(host)
            path.parent.mkdir(parents=True, exist_ok=True)
            # 日志目录只保证「当前用户能读写」，不收紧、不去继承：
            # 日志要允许随时打开，也要让管理员 / 杀毒能读，不能把人挡在外面。
            try:
                from .config_store import _allow_dir_access
                _allow_dir_access(path.parent)
            except Exception:
                pass
            _rotate_if_needed(path)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            # 日志不能拖垮主程序
            pass


def read(host: str, limit: int = 200) -> list[str]:
    """读该主机最后 limit 行；文件不存在或读失败返回空列表。"""
    with _LOCK:
        try:
            path = log_path(host)
            if not path.exists():
                return []
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                lines = [ln.rstrip("\r\n") for ln in fh]
            if limit <= 0:
                return []
            return lines[-limit:]
        except Exception:
            return []
