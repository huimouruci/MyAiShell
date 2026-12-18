"""给列目录输出里的文件名按类型着色。

远端的 ``ls`` 在非 tty 的 SSH 会话里通常不带 ANSI 颜色（截图里那种纯文本
``drwxr-xr-x ... mysql-data`` 就是），文件名和权限串挤成一片，找东西费眼。
这里在 ANSI 渲染器内部补一层：只认列目录格式的行，按权限位 / 扩展名给
**文件名**上色，其它普通输出一个字都不动。

颜色全部走 ``theme.file_color()``，深色主题用亮色，护眼 / 白色主题用压过
饱和度的深色，白底上不会刺眼。
"""
from __future__ import annotations

import re
from html import escape

from . import theme
from .ansi import html_ws

# 长格式（ls -l / ll）：权限串开头，末尾是文件名，可能跟 " -> 目标"
_LS_LONG = re.compile(
    r"^\s*(?P<meta>[-dlbcps][rwxstST-]{9}[.+@]?\s+.*?\s+)"
    r"(?P<name>\S+)(?P<arrow>\s+->\s+.+?)?\s*$"
)
_TOTAL = re.compile(r"^\s*(total\s+\d+|总用量\s+\d+)\s*$", re.IGNORECASE)
# 提示符 / 日志 / 分隔线：这些行不参与短格式着色
_SKIP = re.compile(r"^\s*(\[|\$|#|>|;|<|--|\||\d{4}[-/])")
# ls 默认多列输出用两个以上空格对齐
_COLS = re.compile(r"\s{2,}")

# 压缩包 / 包文件 -> 红色。用户约定的 7 类颜色里，只有这七类着色，其余
# （文本、日志、数据、文档、代码、图片、媒体等）一律普通白色，和 Xshell /
# FinalShell 默认一致，不搞花哨的按扩展名多色。
_ARCHIVE = {
    ".tar", ".gz", ".tgz", ".xz", ".txz", ".bz2", ".tbz", ".zip", ".rar",
    ".7z", ".zst", ".iso", ".rpm", ".deb", ".jar", ".war", ".bz", ".lz4",
    ".apk", ".msi", ".dmg", ".pkg",
}

# 会「罗列文件名」的命令：输出是一列/多列文件名，需要给不同类型补色。
# svn list / svn ls 走 file:// 直读时输出的正是纯文件名列表（用户截图场景），
# 必须算进来，否则这些行的文件名一律是默认色，目录/压缩包/可执行文件分不出来。
LISTING_COMMANDS = re.compile(
    r"^\s*(?:sudo\s+)?(?:ls|ll|la|dir|vdir|find|locate|tree|svn\s+(?:list|ls))\b",
    re.IGNORECASE,
)

# 短格式（svn list / ls 无 -l）没有权限位，只有文件名：常见「名不见扩展名」的
# 可执行文件靠这张表认出来，保证绿色可执行文件的语义在 svn list 下也成立。
_KNOWN_EXEC = {
    "bash", "sh", "zsh", "python", "python2", "python3", "perl", "ruby", "node",
    "java", "go", "gcc", "g++", "make", "cmake", "curl", "wget", "ssh", "scp",
    "rsync", "nginx", "apachectl", "systemctl", "docker", "kubectl", "vim", "vi",
    "mysql", "redis-server", "redis-cli", "cat", "grep", "awk", "sed", "find",
    "tar", "zip", "unzip", "gzip", "ps", "top", "htop", "pip", "pip3", "npm",
}


def is_listing_command(cmd: str) -> bool:
    """判断命令是否以列目录结尾（多行批量 / && / ; 串联时取最后一段）。

    批量执行里常见 ``cd /study/\\nll`` 或 ``cd /study/ && ll``，实际产生文件
    列表的是最后一段；只看整串开头会把 ll 漏判，导致文件名不上色。
    """
    text = (cmd or "").strip()
    if not text:
        return False
    for sep in ("\n", "&&", ";"):
        parts = text.split(sep)
        if len(parts) > 1:
            text = parts[-1].strip()
    return bool(LISTING_COMMANDS.match(text))


def classify(name: str, mode: str = "") -> str:
    """返回一个调色板键名；normal 表示不额外着色。"""
    n = (name or "").strip()
    if not n:
        return "normal"
    first = (mode or "")[:1]
    if first == "d" or n.endswith("/"):
        return "dir"
    if first == "l" or " -> " in n:
        return "link"
    # b=块设备 / c=字符设备 -> 黄；s=套接字 / p=管道(FIFO) -> 灰（其它类型）
    if first in ("b", "c"):
        return "device"
    if first in ("s", "p"):
        return "other"
    low = n.lower()
    dot = low.rfind(".")
    ext = low[dot:] if dot >= 0 else ""
    # 压缩包优先：像 mysql-8.0.36.tar.xz 这种多段扩展名，取最后一段 .xz 即可；
    # 需要先于「脚本扩展名」判断，否则 .tar.gz 之类可能被当成别的类型。
    if ext in _ARCHIVE:
        return "archive"
    # 可执行文件：长格式看权限位的 x；短格式（svn list / ls）没有权限位，
    # 就靠「无扩展名且是常见可执行名」或已知可执行扩展名（.sh/.exe/.bin）识别。
    has_x = "x" in (mode or "")[:10]
    # 可执行色严格按权限位的 x 判断（FinalShell / LS_COLORS 的语义）：有权限位的
    # 长格式行，startnginx.sh 没有 x 就是普通文件，只有 chmod +x 后才变绿。
    # 扩展名/常见名推断只用于没有权限位的短格式（svn list / ls 无 -l）。
    _SCRIPT_EXEC = {".sh", ".bash", ".exe", ".bin", ".out", ".run", ".appimage"}
    if mode:
        if has_x:
            return "exec"
        # 有权限位但没有 x 的普通文件（含 .sh/.py/.txt 等）一律普通白色。
        return "normal"
    # 短格式（svn list / ls）无权限位：靠常见可执行名或脚本扩展名推断绿色，
    # 其余全部普通白色 —— 对齐用户约定的 7 类颜色。
    if (not ext and low in _KNOWN_EXEC) or ext in _SCRIPT_EXEC:
        return "exec"
    return "normal"


def _paint(name: str, kind: str) -> str:
    if kind == "normal":
        return html_ws(name)
    color = theme.file_color(kind)
    return f'<span style="color:{color}">{html_ws(name)}</span>'


def _long_line(line: str) -> str | None:
    m = _LS_LONG.match(line)
    if not m:
        return None
    meta, name, arrow = m.group("meta"), m.group("name"), m.group("arrow") or ""
    mode = meta.strip().split(" ", 1)[0]
    kind = "link" if arrow else classify(name, mode)
    # 箭头后面的链接目标也跟着链接色，整段更整齐
    tail = html_ws(arrow) if not arrow else _paint(arrow, "link")
    return html_ws(meta) + _paint(name, kind) + tail


def _short_line(line: str) -> str:
    """短格式（纯文件名，一列或多列）。只在明确是列目录命令的输出里启用。"""
    stripped = line.strip()
    if not stripped or _TOTAL.match(line) or _SKIP.match(line):
        return html_ws(line)
    parts = [p for p in _COLS.split(line.strip()) if p]
    if not parts:
        return html_ws(line)
    # 行首缩进按原样保留
    lead = line[: len(line) - len(line.lstrip())]
    out = [html_ws(lead)]
    for i, part in enumerate(parts):
        out.append(_paint(part, classify(part)))
        if i < len(parts) - 1:
            out.append("&nbsp;&nbsp;")
    return "".join(out)


def colorize_line(line: str, listing_hint: bool = False) -> str:
    """把一行纯文本转成 HTML；不是列目录行就原样转义。"""
    painted = _long_line(line)
    if painted is not None:
        return painted
    if listing_hint and line.strip() and not _TOTAL.match(line):
        return _short_line(line)
    return html_ws(line)


def colorize_plain(text: str, listing_hint: bool = False) -> str:
    """给一段不含 ANSI 颜色码的输出补文件色（保留换行与空格）。"""
    if not text:
        return ""
    lines = text.split("\n")
    return "<br/>".join(colorize_line(line, listing_hint) for line in lines)
