"""「收起输出 / 展开输出」用的双文档日志视图。

QTextEdit / QTextBrowser 里没法单独隐藏某几段文字，但可以同时维护两份
QTextDocument：一份完整记录，一份只留「指令」。切换时把控件指向其中一份，
既不丢历史，也不用重新拼接几千行 HTML。

- ``append(html, keep)``：写入完整文档；``keep=True`` 的（命令 / 用户指令）
  同时写进简要文档。
- ``set_collapsed(True)``：只显示简要文档，所有回复、结果、提示都不见了。
"""
from __future__ import annotations

import re

from PySide6.QtGui import QTextCursor, QTextDocument

MAX_BLOCKS = 5000
TRIM_BLOCKS = 1200
# 单靠 block 数挡不住长任务：一行 base64 被折成 4KB 一块后，5000 块就是
# 20MB 纯文本，QTextDocument 内部每段还要带格式与布局对象，多标签并行时
# 很容易把提交内存吃掉一大截。2026-12-09 的 C++ 层 abort 就发生在 pip
# install 持续吐输出期间，因此再加一道字符总量上限。
MAX_CHARS = 4 * 1024 * 1024
TRIM_CHARS = 2 * 1024 * 1024
# AnsiRenderer.html() 用 <div> 包每一行。Qt 的 insertHtml 会丢掉开头的空 div，
# 导致「窗口行数 != 文档 block 数」，进度重写时就会多删一行历史（表现为下载时
# 从命令行开始逐行消失）。这里拆开逐行插入，并用 insertBlock 强制换行。
_RENDERED_LINE_RE = re.compile(r"<div>(.*?)</div>", re.S)


class CollapsibleLog:
    def __init__(self, widget, max_blocks: int = MAX_BLOCKS, max_chars: int = MAX_CHARS):
        self.widget = widget
        self.max_chars = max_chars
        # 两份文档都必须由我们自己持有：QTextEdit 自己建的那份在 setDocument()
        # 换走时会被 Qt 释放，后续再往里写就会拿到已删除的 C++ 对象。
        self.full = QTextDocument()
        self.brief = QTextDocument()
        widget.setDocument(self.full)
        # 主题切换要同时给完整文档和简要文档换色
        widget._myshell_log = self
        self.collapsed = False
        self.max_blocks = max_blocks

    # ------------------------------------------------------------ 写入
    def append(self, html: str, keep: bool = False) -> int:
        """追加 html，返回完整文档实际新增的 block 数。

        Qt 的 insertHtml 对「空 div」不会生成独立 block；进度窗口若按行数
        记账，重写时就会多删一行历史。调用方用这个返回值校准行数。
        """
        if not html:
            return 0
        before = self.full.blockCount()
        self._insert(self.full, html)
        added = max(0, self.full.blockCount() - before)
        if keep:
            self._insert(self.brief, html)
        self._trim(self.full)
        self._trim(self.brief)
        self._scroll()
        return added

    @staticmethod
    def _insert(doc: QTextDocument, html: str) -> None:
        cur = QTextCursor(doc)
        cur.movePosition(QTextCursor.End)
        lines = _RENDERED_LINE_RE.findall(html)
        if not lines:
            cur.insertHtml(html)
            return
        # 每一行独立成 block：空行也必须占一个 block，否则 ProgressState 按
        # 行数记录的可重写窗口会比真实 block 数大，下一帧就会吃掉历史行。
        for index, line in enumerate(lines):
            cur.insertHtml(line)
            if index < len(lines) - 1:
                cur.insertBlock()

    def _trim(self, doc: QTextDocument) -> None:
        """按块数与字符数双重上限裁剪，防止长任务把 QTextDocument 撑爆。"""
        if doc.blockCount() <= self.max_blocks and doc.characterCount() <= self.max_chars:
            return
        # 先按块数裁（和以前一样一次删 TRIM_BLOCKS 块）；若字符仍然超标，
        # 说明有超长块，就从头部继续整块删到 TRIM_CHARS 以下。
        if doc.blockCount() > self.max_blocks:
            cur = QTextCursor(doc)
            cur.movePosition(QTextCursor.Start)
            cur.movePosition(QTextCursor.Down, QTextCursor.KeepAnchor, TRIM_BLOCKS)
            cur.removeSelectedText()
        target_chars = min(self.max_chars, TRIM_CHARS)
        while doc.characterCount() > target_chars and doc.blockCount() > 1:
            cur = QTextCursor(doc)
            cur.movePosition(QTextCursor.Start)
            cur.movePosition(QTextCursor.Down, QTextCursor.KeepAnchor, 1)
            if not cur.hasSelection():
                break
            cur.removeSelectedText()
        if doc.characterCount() > target_chars:
            # 分多次 insertHtml 时 Qt 会把内容并进同一个 block（实测 20 次
            # <div> 插入只有 1 个 block），上面的按块裁剪就完全失效。
            # 单块超长时直接从块首删掉多余的字符，保住尾部最新内容。
            cur = QTextCursor(doc)
            cur.movePosition(QTextCursor.Start)
            excess = doc.characterCount() - target_chars
            cur.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, excess)
            if cur.hasSelection():
                cur.removeSelectedText()

    def _scroll(self) -> None:
        if self.widget.document() is not self.document():
            return
        bar = self.widget.verticalScrollBar()
        bar.setValue(bar.maximum())

    def document(self) -> QTextDocument:
        return self.brief if self.collapsed else self.full

    def rewrite_tail(self, count: int, html: str) -> int:
        """重写末尾 ``count`` 行为 ``html``（``\\r`` 进度条原地刷新）。

        ``count`` 为 1 时等价于重写当前行。只影响完整文档——简要文档里没有进度行。
        返回 html 实际生成的 block 数：Qt 会丢掉开头的空 ``<div>``，不能直接用
        进度窗口的行数记账，否则下一帧会多删一行历史。
        """
        doc = self.full
        # 字符上限裁剪后 block 数可能少于 render 时记录的 count，直接按旧
        # count 选区会越过文档开头，把整段历史一起删掉。
        count = max(1, min(int(count), doc.blockCount()))
        cur = QTextCursor(doc)
        cur.movePosition(QTextCursor.End)
        # 先锚到末行行首，再逐行上移。分隔符本身只保留最后一行的，
        # 否则连上一行的内容一起吃掉，历史输出会少一行。
        cur.movePosition(QTextCursor.StartOfLine, QTextCursor.KeepAnchor)
        for _ in range(max(1, int(count)) - 1):
            cur.movePosition(QTextCursor.Left, QTextCursor.KeepAnchor, 1)
            cur.movePosition(QTextCursor.StartOfLine, QTextCursor.KeepAnchor)
        if cur.hasSelection():
            cur.removeSelectedText()
        baseline = doc.blockCount()
        if html:
            self._insert(doc, html)
        added = max(0, doc.blockCount() - baseline)
        self._scroll()
        return added

    def rewrite_last_line(self, html: str) -> None:
        """兼容旧调用点：重写当前最后一行。"""
        self.rewrite_tail(1, html)

    def clear(self) -> None:
        self.full.clear()
        self.brief.clear()

    # ------------------------------------------------------------ 切换
    def set_collapsed(self, on: bool) -> None:
        on = bool(on)
        if on == self.collapsed:
            return
        self.collapsed = on
        self.widget.setDocument(self.document())
        self._scroll()

    def toggle(self) -> bool:
        self.set_collapsed(not self.collapsed)
        return self.collapsed
