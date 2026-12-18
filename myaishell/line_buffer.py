"""普通命令输出的「终端行缓冲」：把 \r / \b / ANSI 擦行与光标移动的原地刷新
折叠成「已定格的历史行 + 末尾少量活动行」，交给 UI 分别追加 / 重写。

背景
----
命令行区本质是 ``QTextEdit`` 日志视图，只能把文本一段段追加到末尾。但 wget /
curl / rsync / conda / pip / tqdm / huggingface-cli 的进度条靠控制字符原地刷新：

* ``\\r``        回本行行首，新内容覆盖旧内容；
* ``\\b``        退格（spinner 的 ``- \\ | /`` 靠它擦掉上一帧）；
* ``\\x1b[K``    清光标到行尾（``2K`` 清整行、``1K`` 清行首）；
* ``\\x1b[{n}A`` 光标上移 n 行 —— conda / tqdm 多包并行时回到上面几行重绘；
* ``\\x1b[{n}G`` 光标移到第 n 列。

当普通文本 append，就会出现「同一个包刷几十行」「装完行间距巨大」「spinner
变 \\00/ 乱码」。交互全屏程序已有 pyte 模拟器，但那是固定 rows×cols 的屏幕，
会裁掉滚动历史，不能用于需要完整回看的普通命令输出。

模型
----
维护字符网格 ``grid[row] = [(char, sgr), ...]`` 与逻辑光标。逐字符处理控制码，
普通字符写到光标处（覆盖旧值）。末尾 ``max_active`` 行是「活动区」，可能被后续
``\\r`` / 上移回改；光标下移越过窗口时，最老的那些行被定格进 ``committed``，
之后永不再改。UI 每次 feed 后：

* ``take_committed()`` 的新行 → 追加到日志历史；
* ``active_lines()``      → 整体重写日志末尾的活动区（行数 = 活动行数）。

历史行一旦定格就不会因进度刷新变化，回看时行间距正常；活动行始终只有那么几行，
不会刷屏。颜色用 SGR 参数随字符保存，重建文本时重新插入颜色码，由 AnsiRenderer
按主题着色，主题切换照常生效。
"""
from __future__ import annotations

import re

# 光标 / 擦除类 CSI。SGR（结尾 m）由本类单独记录进单元格，不在此匹配处理，
# 但正则要把它吃掉以免当普通字符。
_CSI_RE = re.compile(r"\x1b\[([0-9;?]*)([A-GKdhJmn])")
_BS, _CR, _LF, _TAB, _BEL = "\b", "\r", "\n", "\t", "\x07"
_ESC = "\x1b"

# 单元格 = (字符, sgr 参数字符串)；sgr="" 表示默认样式
Cell = tuple[str, str]


class LineBuffer:
    """有状态的终端行缓冲。"""

    def __init__(self, max_active: int = 8) -> None:
        self._grid: list[list[Cell]] = [[]]      # 全部行（含活动区）
        self._row = 0                            # 逻辑光标行（相对 _grid[0]）
        self._col = 0                            # 逻辑光标列
        self._sgr = ""                           # 当前 SGR 参数
        self._active_start = 0                   # 活动区起始行号
        self._max_active = max(2, int(max_active))
        self._committed: list[str] = []          # 待 UI 追加的定格行（带 SGR）

    # ---------------------------------------------------------------- 内部
    @staticmethod
    def _cells_text(cells: list[Cell]) -> str:
        """单元格行还原成带 SGR 的文本，相邻同色合并，尾部空白裁掉。"""
        out: list[str] = []
        cur = ""
        for ch, sgr in cells:
            if sgr != cur:
                out.append(f"\x1b[{sgr}m" if sgr else "\x1b[0m")
                cur = sgr
            out.append(ch)
        if cur:
            out.append("\x1b[0m")
        return "".join(out).rstrip()

    def _line(self, row: int) -> list[Cell]:
        # row 不应为负；保险起见 clamp 到活动区起点
        row = max(0, row)
        while len(self._grid) <= row:
            self._grid.append([])
        return self._grid[row]

    @staticmethod
    def _ensure(cells: list[Cell], col: int) -> None:
        while len(cells) < col:
            cells.append((" ", ""))

    def _advance(self) -> None:
        """光标下移到新行后，把超出活动窗口的老行定格。"""
        limit = self._row - self._max_active
        while self._active_start < limit:
            self._committed.append(self._cells_text(self._grid[self._active_start]))
            self._active_start += 1

    # ---------------------------------------------------------------- 输入
    def feed(self, text: str) -> None:
        if not text:
            return
        i, n = 0, len(text)
        while i < n:
            ch = text[i]
            if ch == _ESC:
                m = _CSI_RE.match(text, i)
                if m:
                    self._csi(m.group(1), m.group(2))
                    i = m.end()
                    continue
                if i + 1 < n and text[i + 1] == "]":   # OSC：跳到 BEL / ST
                    j = i + 2
                    while j < n:
                        if text[j] == _BEL:
                            j += 1
                            break
                        if text[j] == _ESC and j + 1 < n and text[j + 1] == "\\":
                            j += 2
                            break
                        j += 1
                    i = j
                    continue
                i += 1                                  # 其它 ESC 单字符：忽略
                continue
            if ch == _CR:
                self._col = 0
            elif ch == _LF:
                if self._row == len(self._grid) - 1:
                    self._grid.append([])
                self._row += 1
                self._col = 0
                self._advance()
            elif ch == _BS:
                self._col = max(0, self._col - 1)
            elif ch == _TAB:
                width = 8 - (self._col % 8)
                cells = self._line(self._row)
                self._ensure(cells, self._col + width)
                for k in range(width):
                    cells[self._col + k] = (" ", self._sgr)
                self._col += width
            elif ch == _BEL:
                pass
            else:
                cells = self._line(self._row)
                self._ensure(cells, self._col + 1)
                cells[self._col] = (ch, self._sgr)
                self._col += 1
            i += 1

    def _csi(self, params: str, final: str) -> None:
        if final == "m":
            self._sgr = params or ""
            return
        if final == "K":
            cells = self._line(self._row)
            mode = int(params) if params.isdigit() else 0
            if mode == 0:                               # 光标到行尾
                del cells[self._col:]
            elif mode == 1:                             # 行首到光标
                for k in range(min(self._col, len(cells))):
                    cells[k] = (" ", "")
            elif mode == 2:                             # 整行
                cells.clear()
                self._col = 0
            return
        if final in ("A", "B", "C", "D", "G", "d"):
            vals = [int(p) for p in params.split(";") if p.isdigit()] or [1]
            num = vals[0] or 1
            if final == "A":
                self._row = max(self._active_start, self._row - num)
            elif final == "B":
                self._row += num
                self._advance()
            elif final == "C":
                self._col += num
            elif final == "D":
                self._col = max(0, self._col - num)
            elif final == "G":                          # 绝对列，1-based
                self._col = max(0, num - 1)
            elif final == "d":                          # 绝对行，1-based（clamp 到活动区）
                self._row = max(self._active_start, num - 1)
            return
        # h/l（?25 光标显隐、?1049 交替屏）、J（清屏）、n（查询）：忽略

    # ---------------------------------------------------------------- 输出
    def take_committed(self) -> list[str]:
        """取出并清空自上次以来新定格的行。"""
        lines, self._committed = self._committed, []
        return lines

    def active_lines(self) -> list[str]:
        """当前活动区各行文本；去掉纯空的尾部行。"""
        lines = [self._cells_text(r) for r in self._grid[self._active_start:]]
        while len(lines) > 1 and not lines[-1]:
            lines.pop()
        return lines

    def active_signature(self) -> str:
        """活动区指纹，UI 用来判断是否需要重绘。"""
        return "\x00".join(self.active_lines())
