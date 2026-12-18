"""把带 ANSI 颜色码的终端输出转成 HTML（用于着色显示）。"""
from __future__ import annotations

import re
import unicodedata
from html import escape

from . import theme

CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)")
SGR_RE = re.compile(r"\x1b\[([0-9;]*)m")

# Python 的 rich / 日志库遇到不支持 Unicode 的 stdout（本机 cmd.exe /c 下很常见）
# 会把 ✓/⏱/✅ 这类符号按 ASCII 安全地打成 \u2713 / \u23f1 / \u2705。终端本该显示
# 真实字形，所以渲染前把它们还原。只处理「符号类」字符：中文/字母的 \u4e2d 之类
# 多半是 JSON 或 repr 的原文，解码反而会改变内容含义。
_UNICODE_ESCAPE_RE = re.compile(r"(?<!\\)\\u([0-9a-fA-F]{4})")
# 只还原已知工具输出符号：过去按整个 Unicode S* 类还原，会把 JSON/日志里刻意
# 保留的 \u2192 等字面量也改掉，影响内容完整性判断。
_DECODABLE_ESCAPES = {0x2713, 0x23F1, 0x2705, 0x2192}


def decode_unicode_escapes(text: str) -> str:
    def repl(m: re.Match) -> str:
        cp = int(m.group(1), 16)
        if cp in _DECODABLE_ESCAPES:
            return chr(cp)
        return m.group(0)
    return _UNICODE_ESCAPE_RE.sub(repl, text)

FG = {
    30: "#4a4f57", 31: "#ef5350", 32: "#7fd88f", 33: "#e8b339",
    34: "#5aa8ff", 35: "#c678dd", 36: "#56b6c2", 37: "#d8dee6",
    90: "#7a8290", 91: "#ff7b72", 92: "#a5e075", 93: "#f0c674",
    94: "#79c0ff", 95: "#d2a8ff", 96: "#56d4dd", 97: "#ffffff",
}


def strip_ansi(text: str) -> str:
    text = OSC_RE.sub("", text)
    text = SGR_RE.sub("", text)
    text = CSI_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "")
    return text


def html_ws(text: str) -> str:
    """终端文本转 HTML：保留连续空格与缩进（QTextEdit 会折叠普通空格）。"""
    body = text.replace("\t", "    ")
    body = escape(body)
    body = body.replace("\n", "<br/>")
    return body.replace(" ", "&nbsp;")


def _sgr_has_color(params: str) -> bool:
    """SGR 序列里有没有「真正的颜色」，而不是仅仅 reset / 粗体 / 默认色。

    GNU ls 在 ``LS_COLORS`` 没配置时仍会输出 ``\\x1b[0m`` 之类的复位码；旧逻辑
    只要看到任意 SGR 就关掉本地补色，于是 ``ll`` 整屏都是白的。0/22/39/49/1/4
    这些不算颜色，30~37、90~97、40~47、100~107、38/48 才算。
    """
    if not params:
        return False
    for part in params.split(";"):
        if not part.isdigit():
            continue
        code = int(part)
        if (30 <= code <= 37 or 90 <= code <= 97
                or 40 <= code <= 47 or 100 <= code <= 107
                or code in (38, 48)):
            return True
    return False


class AnsiRenderer:
    """有状态渲染器：跨多次追加保持当前颜色。"""

    def __init__(self):
        self.fg: str | None = None
        self.bold = False
        # 当前命令是不是 ls / ll / find：是的话给纯文本文件名补类型色
        self.listing_hint = False

    def _open(self) -> str:
        styles = []
        # 每段都写明确的前景色：切到白色 / 护眼主题后，历史文字靠 apply_theme
        # 逐片段换色，而新输出直接用当前主题的终端文字色，不依赖控件默认色
        styles.append(f"color:{self.fg or theme.current()['TERM_FG']}")
        if self.bold:
            styles.append("font-weight:600")
        return f'<span style="{";".join(styles)}">' if styles else "<span>"

    def _apply(self, params: str) -> None:
        codes = [int(p) if p.isdigit() else 0 for p in params.split(";")] if params else [0]
        palette = theme.ansi_fg()      # 随主题切换：浅色主题下自动换深色 ANSI
        for code in codes:
            if code == 0:
                self.fg, self.bold = None, False
            elif code == 1:
                self.bold = True
            elif code == 22:
                self.bold = False
            elif code == 39:
                self.fg = None
            elif code in palette:
                self.fg = palette[code]
            elif code == 4:
                pass

    def html(self, text: str) -> str:
        text = decode_unicode_escapes(text)
        text = OSC_RE.sub("", text)
        text = text.replace("\r\n", "\n").replace("\r", "")
        # 逐行渲染：列目录命令的输出里，每一行独立判断「远端是否给这行上了色」。
        # 旧逻辑用整块的 any(SGR 有颜色) 判断，只要同一个 chunk 末尾的 shell 提示符
        # （PS1 常带 \x1b[01;32m 之类颜色）有颜色码，就把前面所有文件行都当成
        # 「远端已着色」而跳过本地补色 —— 于是 ll 整屏全白。逐行判断后 PS1 的颜色
        # 只影响它自己那一行，文件行照常按类型补色。
        lines = text.split("\n")
        out: list[str] = []
        for line in lines:
            # 每行必须是真正的 QTextDocument block，不能用 <br/> 软换行：
            # 单个 block 里塞几十万字符的 base64 行时，Qt 排版会退化成 O(n²)，
            # grep 命中一张内联图片就能把主线程卡死几十秒。
            out.append(f"<div>{self._html_line(line)}</div>")
        return "".join(out)

    def _html_line(self, text: str) -> str:
        sgr = list(SGR_RE.finditer(text))
        has_remote_color = any(_sgr_has_color(m.group(1)) for m in sgr)
        # 长格式列目录行（-rwxr-xr-x ... name）：无论远端是否带颜色，都按本地
        # 7 类约定着色。远端 LS_COLORS 各发行版差异很大——有的把目录设成无色、
        # 可执行文件设成蓝色，照单全收就会出现「目录白、脚本蓝」这种反直觉结果。
        # 权限位是 ls -l 行独有的强特征，命中后强制走本地着色，不受远端配色干扰。
        plain_all = CSI_RE.sub("", text)
        from .file_colors import _LS_LONG
        force_local = bool(_LS_LONG.match(plain_all))
        use_local = force_local or (self.listing_hint and not has_remote_color)

        if use_local:
            # 本行无真实远端颜色，或命中长格式列目录行：吃掉所有 ANSI 码后
            # 整行按列目录格式补色。外层包默认前景色，元数据列（权限/属主/时间）
            # 用它，文件名各有自己的 span。
            parts: list[str] = []
            pos = 0
            for m in sgr:
                parts.append(text[pos:m.start()])
                self._apply(m.group(1))   # 复位 / 粗体状态照常更新
                pos = m.end()
            parts.append(text[pos:])
            plain = CSI_RE.sub("", "".join(parts))
            if not plain.strip():
                return html_ws(plain)
            from .file_colors import colorize_plain
            body = colorize_plain(plain, True)
            return f'<span style="color:{theme.current()["TERM_FG"]}">{body}</span>'

        # 信任远端 ANSI（这行本身有真实颜色，或不是列目录命令）：正常逐段渲染。
        out: list[str] = []
        pos = 0
        for m in sgr:
            chunk = text[pos:m.start()]
            if chunk:
                out.append(self._span(chunk))
            self._apply(m.group(1))
            pos = m.end()
        rest = text[pos:]
        if rest:
            out.append(self._span(rest))
        return "".join(out)

    def _span(self, chunk: str) -> str:
        chunk = CSI_RE.sub("", chunk)
        if not chunk:
            return ""
        body = html_ws(chunk)
        if not chunk.strip():
            # 纯换行 / 空白没有可见字形，别再包一层默认前景色，
            # 否则一段带 ANSI 颜色的输出会被拆出多余的 color: 片段
            return body
        return f"{self._open()}{body}</span>"
