"""基于 pyte 的轻量 VT100 终端模拟器，用于「交互模式」下的全屏程序。

为什么需要它：命令行区域本质是一个 ``QTextEdit`` 日志视图，只能把收到的字节「追加」
成一段段文字。而 ``top`` / ``htop`` / ``btop`` / ``vim`` / ``less`` 这类程序靠 VT100
控制序列（交替屏幕缓冲、光标定位、原地擦写）刷新画面 —— 在日志视图里只会看到每一次
刷新都被当成新行往下堆，越滚越长，根本不是「原地刷新」。其它专业 SSH 工具之所以能原地
刷新，是因为它们内置了一个真正的终端模拟器。这里用纯 Python 的 ``pyte`` 补上这一环。

只在「全屏 / 会原地刷新」的交互类型（编辑器、分页器、实时监视）走此模拟器；普通的行式
交互（mysql / python / tail -f）仍走原来的日志视图，保持完整滚动回看，不退化。
"""
from __future__ import annotations

import re

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont, QFontMetrics, QTextCursor
from PySide6.QtWidgets import QTextEdit

import pyte

from . import theme

# pyte 给的颜色名（无下划线）-> 十六进制。标准 16 色在两套主题下都够清晰。
_NAMED_FG = {
    "black": "#555b63", "red": "#e5534b", "green": "#3fb27f", "brown": "#d9a441",
    "yellow": "#d9a441", "blue": "#5aa8ff", "magenta": "#b79ae8", "cyan": "#56b6c2",
    "white": "#d7dbe0",
    "brightblack": "#767d87", "brightred": "#ff7b72", "brightgreen": "#a5e075",
    "brightyellow": "#f0c674", "brightblue": "#79c0ff", "brightmagenta": "#d2a8ff",
    "brightcyan": "#79d8e0", "brightwhite": "#ffffff",
}
_NAMED_BG = {
    "black": "#2a2d31", "red": "#5a2420", "green": "#1d332b", "brown": "#3a301f",
    "yellow": "#3a301f", "blue": "#1e2d44", "magenta": "#33273f", "cyan": "#1c3033",
    "white": "#2c3137",
    "brightblack": "#34383d", "brightred": "#4a2420", "brightgreen": "#1d332b",
    "brightyellow": "#3a301f", "brightblue": "#1e2d44", "brightmagenta": "#33273f",
    "brightcyan": "#1c3033", "brightwhite": "#3a3f45",
}
_HEX_RE = re.compile(r"[0-9a-fA-F]{6}")

# 进入 / 离开「交替屏幕缓冲」用的私有模式号（top/vim/less 靠它实现全屏又不影响原画面）
_ALT_MODES = (47, 1047, 1049)

# DECCKM 应用光标键模式（CSI ?1h / ?1l）：vim/less/emacs 等全屏程序进入时会发 ?1h，
# 此后方向键必须用 SS3（ESC O A/B/C/D），否则程序会把 CSI（ESC [ A）当成「滚一行」
# 或直接丢掉 —— 这正是「vim 里按 i 后方向键不能移动光标」的根因。
_DECCKM = 1 << 5          # pyte 把私有模式 1 存成 1<<5
_DECCKM_ENTER = "\x1b[?1h"
_DECCKM_LEAVE = "\x1b[?1l"

# DECSCURSR（CSI Ps q，xterm/DECSCURSR）光标形状。vim 靠它在普通模式用实心块、
# insert 模式用竖线，专业终端（Xshell/xterm/iTerm2）都认这个序列。pyte 默认不认，
# 于是 vim 从普通模式切到 insert 时光标形状不变、甚至因为 ?25l 直接消失。
# 值：0/1=闪烁块 2=实心块 3=闪烁下划线 4=实下划线 5=闪烁竖线 6=实竖线。
_CURSOR_BLOCK = (0, 1, 2)
_CURSOR_UNDER = (3, 4)
_CURSOR_BAR = (5, 6)


def _as_list(modes):
    if isinstance(modes, int):
        return [modes]
    try:
        return list(modes)
    except TypeError:
        return [modes]


class TermStream(pyte.Stream):
    """在 pyte.Stream 上补一个 DECSCURSR（CSI Ps q）事件，交给 screen.deq 处理。

    pyte 原生的 csi 分发表是类属性，这里复制一份加上 'q'，不改第三方库源码。
    """

    csi = dict(pyte.Stream.csi, q="deq")


class TermScreen(pyte.Screen):
    """pyte 屏幕的子类：额外记录「当前是否在交替屏幕（全屏）里」。

    pyte 切换 alt-screen 时只是换缓冲，不对外暴露状态。我们重写 ``set_mode`` /
    ``reset_mode`` 在远端发出 1049/1047/47 时翻一个旗标：进入全屏时置 True，离开时置
    False。界面据此判断「全屏程序已经退出」，可以自动收尾回到命令行。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.in_alt = False
        self.cursor_shape = 2          # 默认实心块（普通模式）
        self.app_cursor = False        # DECCKM：vim/less 进入后方向键要发 SS3

    @property
    def app_cursor_effective(self) -> bool:
        """兼容两条路：pyte 自己在 mode 集合里记的，和我们显式记的。

        私有模式 1 在 pyte 里存成 ``1 << 5``（见 pyte.modes）；两种入口都认，
        避免某个 pyte 版本行为不同导致方向键编码退回 CSI。
        """
        return bool(self.app_cursor or (_DECCKM in getattr(self, "mode", ())))

    def deq(self, param=None):  # noqa: N802 - DECSCURSR: CSI Ps q
        """记录光标形状；由 _render 据此画块 / 竖线 / 下划线。"""
        try:
            value = int(param) if param is not None else 0
        except (TypeError, ValueError):
            value = 0
        self.cursor_shape = value

    def set_mode(self, *modes, **kwargs):  # noqa: N802
        # pyte 的 Screen.set_mode 签名是 *modes（可一次传多个，如 CSI ?1;2h）。
        # 之前写成单个 modes 会在多模式序列上抛 TypeError，被 feed 的 try/except
        # 吞掉后整帧内容静默丢失 —— 表现为 vim 画面错位、状态行不刷新。
        super().set_mode(*modes, **kwargs)
        mode_list = _as_list(modes)
        if any(m in _ALT_MODES for m in mode_list):
            self.in_alt = True
        # 私有模式 1（DECCKM）：pyte 用 private=True 把它存成 1<<5。
        if kwargs.get("private") and any(m == 1 for m in mode_list):
            self.app_cursor = True

    def reset_mode(self, *modes, **kwargs):  # noqa: N802
        super().reset_mode(*modes, **kwargs)
        mode_list = _as_list(modes)
        if any(m in _ALT_MODES for m in mode_list):
            self.in_alt = False
        if kwargs.get("private") and any(m == 1 for m in mode_list):
            self.app_cursor = False


def _color(name: str, table: dict) -> str | None:
    """把 pyte 的颜色名映射成十六进制；default / 未知 返回 None（交给调用方用主题色）。"""
    if name in (None, "default"):
        return None
    if name in table:
        return table[name]
    if _HEX_RE.fullmatch(name):          # 256 色：pyte 已经解析成 #rrggbb 字符串
        return "#" + name
    return None


def _ws(text: str) -> str:
    """终端文字转 HTML：先转义远端字符，再展开空格/制表符。

    远端输出可能包含 `<img src=...>` 之类文本，不转义会被 QTextEdit 当富文本解析，
    造成界面伪造、外部资源加载等注入问题。
    """
    from html import escape
    body = escape(text)
    return body.replace("\t", "    ").replace(" ", "&nbsp;")


class TerminalEmulator(QTextEdit):
    """一个只读的等宽文本框，把 pyte 的屏幕状态渲染成带颜色、带光标的小终端。"""

    def __init__(self, parent=None, cols: int = 120, rows: int = 38,
                 font_family: str = '"Cascadia Code","Cascadia Mono",Consolas,"JetBrains Mono",monospace',
                 font_size: int = 13):
        super().__init__(parent)
        self.setObjectName("terminal")
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self.setLineWrapMode(QTextEdit.NoWrap)
        self.setAcceptRichText(True)
        self.setFont(QFont(font_family.split(",")[0].strip('"'), font_size))
        self._font_family = font_family
        self._font_size = font_size
        self.cols = cols
        self.rows = rows
        self._last_html = ""
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._render)
        self.screen = TermScreen(cols, rows)
        self.stream = TermStream(self.screen)
        self.reset()

    # ------------------------------------------------------------------ 尺寸
    def resize_term(self, cols: int, rows: int) -> None:
        """pyte 的屏幕不能原地改尺寸，只能重建；内容会清空（全屏程序下一帧会重画）。"""
        cols = max(20, int(cols))
        rows = max(8, int(rows))
        if (cols, rows) == (self.cols, self.rows):
            return
        self.cols, self.rows = cols, rows
        self.screen = TermScreen(cols, rows)
        self.stream = TermStream(self.screen)
        self._last_html = ""
        self._render()

    # ------------------------------------------------------------------ 数据
    def feed(self, data: str) -> None:
        """把一帧远端输出喂给模拟器，并在 30ms 内合并一次重绘（避免一帧多次 setHtml）。"""
        try:
            self.stream.feed(data)
        except Exception:
            # 个别畸形转义序列不应让界面崩；丢掉这段即可
            pass
        if not self._render_timer.isActive():
            self._render_timer.start(30)

    def reset(self) -> None:
        try:
            self.screen.reset()
            # pyte.reset() 会重建 mode 集合，但不会碰我们自己的 app_cursor 布尔；
            # 不清的话上一段 vim（发过 ?1h）退出后，下一个全屏程序没发 ?1h 时
            # 方向键仍会被按 SS3 编码，导致下一个程序里方向键又失效。
            self.screen.app_cursor = False
        except Exception:
            self.screen = TermScreen(self.cols, self.rows)
            self.stream = TermStream(self.screen)
        self._last_html = ""
        self._render()

    @property
    def in_alt(self) -> bool:
        return bool(self.screen.in_alt)

    @property
    def app_cursor(self) -> bool:
        """远端是否处于 DECCKM 应用光标模式（vim/less/emacs 会打开）。

        UI 据此决定方向键发 SS3（ESC O A）还是 CSI（ESC [ A）。
        """
        return bool(getattr(self.screen, "app_cursor_effective", False))

    # ------------------------------------------------------------------ 渲染
    def _render(self) -> None:
        pal = theme.current()
        term_bg = pal["TERM_BG"]
        term_fg = pal["TERM_FG"]
        cur = self.screen.cursor
        cx, cy = cur.x, cur.y
        cursor_hidden = bool(getattr(cur, "hidden", False))
        # 全屏交互程序（vim/less/top）里光标必须始终可见：这些程序常用 ?25l
        # 临时隐藏系统光标再靠 DECSCURSR 报形状，若照单全收，insert 模式就会
        # 「看不到光标在哪、无法编辑」。专业终端（Xshell/xterm）都强制显示。
        show_cursor = (not cursor_hidden) or self.screen.in_alt
        shape = getattr(self.screen, "cursor_shape", 2)
        bar_cursor = shape in _CURSOR_BAR      # insert 模式：竖线
        under_cursor = shape in _CURSOR_UNDER  # 替换模式：下划线
        cursor_color = pal["ACCENT"]
        buf = self.screen.buffer

        lines: list[str] = []
        for y in range(self.rows):
            row = buf[y]
            parts: list[str] = []
            run_fg = None
            run_bg = None
            run_bold = False
            run_rev = False
            run_cur = ""             # 这一段的光标形状："block"/"bar"/"under" 或 ""
            run_text = ""

            def flush():
                nonlocal run_text, run_fg, run_bg, run_bold, run_rev, run_cur
                if not run_text:
                    return
                fg = _color(run_fg, _NAMED_FG) or term_fg
                bg = _color(run_bg, _NAMED_BG)
                if run_rev:
                    fg, bg = (bg or term_bg), fg
                style = [f"color:{fg}"]
                if bg and bg != term_bg:
                    style.append(f"background-color:{bg}")
                if run_bold:
                    style.append("font-weight:600")
                if run_cur == "block":
                    # 普通模式：实心块光标（前景/背景对调，整格高亮）
                    style = [f"color:{term_bg}", f"background-color:{cursor_color}"]
                elif run_cur == "bar":
                    # insert 模式：竖线光标——用强调色 + 下划线标出当前列，
                    # QTextEdit 富文本画不了真正的 1px 竖条，这是最接近且清晰的做法。
                    style = [f"color:{cursor_color}", "text-decoration:underline"]
                elif run_cur == "under":
                    # 替换模式：下划线光标
                    style = [f"color:{fg}", "text-decoration:underline"]
                parts.append(f'<span style="{";".join(style)}">{_ws(run_text)}</span>')
                run_text = ""
                run_fg = run_bg = None
                run_bold = run_rev = False
                run_cur = ""

            for x in range(self.cols):
                ch = row[x]
                data = ch.data
                if data in ("", "\x00"):
                    data = " "
                is_cursor = show_cursor and x == cx and y == cy
                fg, bg, bold, rev = ch.fg, ch.bg, ch.bold, ch.reverse
                cur_kind = ""
                if is_cursor:
                    if bar_cursor:
                        cur_kind = "bar"
                    elif under_cursor:
                        cur_kind = "under"
                    else:
                        cur_kind = "block"
                        rev = True
                if (fg, bg, bold, rev, cur_kind) != (run_fg, run_bg, run_bold, run_rev, run_cur):
                    flush()
                    run_fg, run_bg, run_bold, run_rev, run_cur = fg, bg, bold, rev, cur_kind
                run_text += data
            flush()
            lines.append("".join(parts) if parts else "&nbsp;")

        html = (
            f'<div style="background-color:{term_bg};white-space:pre;'
            f'font-family:{self._font_family};font-size:{self._font_size}px;'
            f'line-height:{self._font_size + 2}px;">'
            + "<br/>".join(lines)
            + "</div>"
        )
        if html == self._last_html:
            return
        self._last_html = html
        self.setHtml(html)
        # 全屏终端不需要滚动：固定从顶开始显示
        self.moveCursor(QTextCursor.Start)
