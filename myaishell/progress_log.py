"""把「回车原地刷新」的进度输出按 FinalShell 风格**原地覆盖**，不刷屏。

背景
----
docker pull / docker compose、wget、curl、rsync、pip、conda、tqdm、apt、
``hf download`` 等工具靠 ``\\r``（有时配合 ``ESC[2K`` / ``ESC[nA``）在同一行反复
重绘进度。命令行区是日志视图：如果每个 ``\\r`` 都新起一行，长时间下载会积累几万行
「Downloading bytes: ...」，把页面撑爆。FinalShell 的行为是**重写这一行**，只在真正
换行时留下一行，因此这里模拟终端的「行尾窗口」：

* ``foo\\rbar\\rbaz`` 最终只显示 ``baz``；
* ``foo\\r\\n``（CRLF）只算一次换行，行首 bracketed-paste 的收尾回车不造空行；
* ``ESC[2K`` 擦整行、``ESC[K`` 擦光标到行尾（追加模型下为空操作，避免吃掉
  ``grep --color`` 给匹配词加的前缀）、``ESC[nA`` / ``ESC[nB`` 上下移行；
* OSC 标题串丢弃，SGR 颜色保留（交给 AnsiRenderer 逐行上色）；
* ``\\b`` 回退只擦掉本帧最后一个可见字符，避免 spinner 留下 ``-\\00/`` 乱码；
* 中文 / emoji 由上游按字节增量解码，这里只处理已解码的字符，不切断多字节字符；
* 被 chunk 切开的 CSI / OSC 序列跨块缓存拼接，不让 ``[01;31m`` 这类残片漏到终端。

跨 chunk 状态只有一小段「行尾窗口」（最多 ``TAIL_MAX`` 行）。每块输出最多产生一次
``rewrite`` 操作，把窗口整体重写回日志末尾——既不会刷屏，又不会重复 insertHtml。
"""
from __future__ import annotations

import re

TAIL_MAX = 12
# 单行超过这个可见字符数就折成多个日志 block。QTextEdit 对单个超长 block
# 的排版是 O(n²)：grep 命中的一行 base64 图片数据有几十万字符，按一块插入
# 会让主线程卡死几十秒；折成 4KB 一块后每次只排版新增的两三块。
FOLD_COLS = 4000

# 仅供 _strip_controls 一次性清理完整 OSC（逐块解析走 progress_ops 自身逻辑）
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# 尚未收到终结字节的 CSI 前缀（参数字节 0x30-0x3F / 中间字节 0x20-0x2F）
_CSI_PREFIX_RE = re.compile(r"\x1b\[[\x30-\x3f]*[\x20-\x2f]*\Z")
_SGR_RE = re.compile(r"\x1b\[[0-9;]*m")
# 其余 C0/C1 控制字符（\t \n \r \b 单独处理）
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x9b]")
# 需要打断「可见字符批量写入」的特殊字符。逐字符 append 到 str 会退化成
# O(n²)：一行 100 万字符的 base64 图片数据要复制 5000 亿次，界面直接卡死。
# 先整段扫描到下一个特殊字符，再一次写进行尾窗口。
_PLAIN_SPECIAL_RE = re.compile(r"[\r\n\b\x1b\t\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x9b]")


class ProgressState:
    """跨 chunk 的行尾窗口状态。

    ``lines`` 与日志末尾若干 block 一一对应；``rendered_len`` 是上一次重写时实际
    占用的 block 数。新块只重写 ``rendered_len`` 个 block，因此永远不会碰窗口之外的
    历史输出。
    """

    __slots__ = ("lines", "widths", "cursor", "overwrite", "rendered_len", "pending",
                 "committed", "mutated", "redraw_line")

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.lines: list[str] = [""]
        self.widths: list[int] = [0]   # 与 lines 一一对应的可见字符数（不含 SGR）
        self.cursor = 0
        self.overwrite = False       # 遇到 \r 后，下一个可见字符覆盖整行
        # 真正的「原地重绘帧」：\r\x1b[2K 之后同一帧内写内容。rich / uv / pip 的
        # Live 进度条每帧都这样，且帧尾带 \n；该 \n 只是帧结束符，不能新建 block，
        # 否则每刷一帧就多留一行、持续刷屏（下载速率文字被推到别处、只剩横条）。
        # wget / docker / tqdm 走「\r 结尾、无 \n」，不置位，行为完全不变。
        self.redraw_line = False
        self.rendered_len = 0        # 0 = 日志末尾那一行还没被本状态占用
        self.pending = ""            # 跨 chunk 未收齐的 CSI / OSC 序列
        # 已真正写进日志的窗口文本。纯追加时只把新增一段交给 QTextDocument，
        # 不再每来一个 chunk 就重写整行——超长 base64 / JSON 单行否则会
        # 触发 O(n²) 的 HTML 解析与布局，界面直接卡死。
        self.committed = ""
        self.mutated = False         # 本块是否改写了已提交内容（\r / \b / CSI 光标）

    @property
    def line_open(self) -> bool:
        """兼容旧调用点：当前是否停在未换行的半行。"""
        return bool(self.lines[-1])


def _newline(state: ProgressState) -> None:
    state.lines.append("")
    state.widths.append(0)
    state.cursor = len(state.lines) - 1
    state.overwrite = False


def _move_down(state: ProgressState) -> None:
    """``\\n`` 的终端语义：光标下移一行；已在末行时才滚动出新行。

    tqdm 多进度条（modelscope / huggingface 的 ``snapshot_download``，
    ``max_workers=8``）每帧按 ``\\r条形A\\n\\r条形B\\x1b[A\\n...`` 在固定的
    几行里来回重绘。旧实现把每个 ``\\n`` 都当"永久新起一行"，于是每刷新一帧
    就多留下几行废弃进度，长时间下载直接刷屏。这里按真实终端处理：光标还在
    窗口中间的旧行上时就只下移到下一行，不再凭空追加。
    """
    state.overwrite = False
    if state.cursor < len(state.lines) - 1:
        state.cursor += 1
        state.mutated = True
    else:
        _newline(state)


def _insert(state: ProgressState, token: str) -> None:
    """写入一段可见字符或 SGR 颜色码；超长行按 FOLD_COLS 折成多块。"""
    if state.overwrite:
        state.lines[state.cursor] = ""
        state.widths[state.cursor] = 0
        state.overwrite = False
        state.mutated = True
    if _SGR_RE.fullmatch(token):
        state.lines[state.cursor] += token
        return
    pos = 0
    while pos < len(token):
        room = FOLD_COLS - state.widths[state.cursor]
        if room <= 0:
            _newline(state)
            continue
        take = min(room, len(token) - pos)
        state.lines[state.cursor] += token[pos:pos + take]
        state.widths[state.cursor] += take
        pos += take
        if pos < len(token):
            _newline(state)


def _csi(state: ProgressState, token: str) -> None:
    """处理非 SGR 的 CSI 控制序列。"""
    final = token[-1]
    params = token[2:-1]
    if final in ("A", "B"):
        try:
            n = max(1, int(params.split(";")[0] or 1))
        except ValueError:
            n = 1
        if final == "A":
            state.cursor = max(0, state.cursor - n)
        else:
            state.cursor = min(len(state.lines) - 1, state.cursor + n)
        state.overwrite = False
        state.mutated = True
    elif final in ("K", "J"):
        # ESC[K / ESC[J（无参数或 0）只擦「光标到行尾」。本窗口是追加模型，
        # 光标之后尚无内容，因此这是空操作，必须保留已写下的行首内容。
        # GNU grep --color=always 会给每个匹配词发
        #   \x1b[01;31m\x1b[Kpython\x1b[m\x1b[K
        # 若把这两个 ESC[K 当擦整行，`python` 之前的用户名 / PID / 父 PID / 时间
        # 列会被整段抹掉，只剩命令尾部（ps -ef|grep python 显示不全的根因）。
        # ESC[2K 擦整行、ESC[1K 擦行首、ESC[2J 清屏才需要清空当前帧。
        mode = 0
        if params:
            try:
                mode = int(params.split(";")[0] or 0)
            except ValueError:
                mode = 0
        if mode >= 2:
            # \r\x1b[2K：回车后再擦整行 = rich / uv / pip 的原地重绘帧起点。
            # 记住这一帧，随后同一帧的 \n 只是结束符，不新建 block（否则刷屏）。
            # 没有前置 \r 的 ESC[2K（清屏）overwrite 为 False，不会误置位。
            if final == "K" and state.overwrite:
                state.redraw_line = True
            if final == "J":
                state.lines[:] = [""]
                state.widths[:] = [0]
                state.cursor = 0
            else:
                state.lines[state.cursor] = ""
                state.widths[state.cursor] = 0
            state.overwrite = False
            state.mutated = True
        elif mode == 1:
            state.lines[state.cursor] = ""
            state.widths[state.cursor] = 0
            state.overwrite = False
            state.mutated = True
    # 其它 CSI（光标位置、隐藏光标等）对日志视图无意义，忽略。


def progress_ops(text: str, state: ProgressState) -> list[tuple[str, int, str]]:
    """把一段输出并入行尾窗口，返回需要落盘的操作。

    返回元素为 ``(操作, 行数, 文本)``：
    - ``rewrite``：重写日志末尾 ``行数`` 个 block 为 ``文本``；
    - ``append``：只在纯追加（没有 ``\\r`` / ``\\b`` / 光标控制改写历史）时把新增
      ``文本`` 直接接到末尾，避免超长行反复整段重绘卡死界面。

    没有可见变化时返回空列表。
    """
    if not text:
        return []
    # 上一块末尾可能是半个 CSI / OSC，先拼上再解析，避免 \x1b 被单独丢掉后
    # "[01;31m" 这类残片变成可见文本（grep --color 分块回传时必现）。
    text = state.pending + text
    state.pending = ""
    state.mutated = False
    changed = False
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "\r":
            j = i + 1
            while j < n and text[j] == "\r":
                j += 1
            if j < n and text[j] == "\n":
                # \r\r\n / \r\n：pty 的一次换行，按终端语义下移一行。
                state.redraw_line = False
                _move_down(state)
                i = j + 1
            else:
                # 真正的回车：先记下「下一帧覆盖本行」，不立刻清空。
                # 这样块尾的 \r 与下一块开头的 \n 仍能正确组成 CRLF。
                state.overwrite = True
                i = j
            changed = True
            continue
        if ch == "\n":
            if state.redraw_line:
                # rich / uv / pip 的 Live 进度条：\r\x1b[2K 擦行后写本帧内容，
                # 帧尾 \n 只是「帧已渲染完」的结束符，下一帧会再次 \r\x1b[2K
                # 覆写同一行。这里绝不能新建 block，否则每帧留一行持续刷屏，
                # 速率 / 百分比被推到一条条废弃行里，末行只剩进度条横条。
                state.redraw_line = False
            else:
                _move_down(state)
            i += 1
            changed = True
            continue
        if ch == "\b":
            if not state.overwrite and state.lines[state.cursor]:
                state.lines[state.cursor] = state.lines[state.cursor][:-1]
                if state.widths[state.cursor] > 0:
                    state.widths[state.cursor] -= 1
                state.mutated = True
            i += 1
            changed = True
            continue
        if ch == "\x1b":
            # OSC（窗口标题 / 超链接）里可能夹着 \r，必须整串丢掉；
            # 没收到 BEL / ST 前先暂存，避免拆块后露出标题文本。
            if i + 1 < n and text[i + 1] == "]":
                j = i + 2
                while j < n and text[j] not in ("\x07", "\x1b"):
                    j += 1
                if j >= n:
                    state.pending = text[i:]
                    break
                if text[j] == "\x07":
                    i = j + 1
                elif j + 1 < n and text[j + 1] == "\\":
                    i = j + 2                   # ESC \ = ST
                else:
                    i = j                       # 半个 OSC 后跟别的 ESC：按普通 ESC 处理
                changed = True
                continue
            m = _CSI_RE.match(text, i)
            if m:
                token = m.group(0)
                if _SGR_RE.fullmatch(token):
                    _insert(state, token)   # 颜色码交给 AnsiRenderer 逐行上色
                else:
                    _csi(state, token)
                i = m.end()
                changed = True
                continue
            if (i + 1 == n or
                    (i + 1 < n and text[i + 1] == "[" and _CSI_PREFIX_RE.match(text[i:]))):
                state.pending = text[i:]        # 序列被 chunk 切断，等下一块补齐
                break
            i += 1                              # 其它 ESC：丢弃
            changed = True
            continue
        if ch == "\t":
            _insert(state, "    ")
            i += 1
            changed = True
            continue
        if _CTRL_RE.fullmatch(ch):
            i += 1
            continue
        # 连续可见字符整段写入：超长 base64 / JSON 单行不再逐字符复制。
        m = _PLAIN_SPECIAL_RE.search(text, i + 1)
        j = m.start() if m else n
        _insert(state, text[i:j])
        i = j
        changed = True

    if not changed:
        return []

    full_payload = "\n".join(state.lines)
    count = max(1, state.rendered_len)

    # 纯追加：上一块提交的尾部窗口仍是当前窗口的前缀，只把新增段落交给
    # QTextDocument。必须在裁剪尾部窗口**之前**比较，否则窗口一满就会
    # 退化成每块重写、旧内容被反复覆盖，超长行又会卡死且只剩最后 12 行。
    delta = ""
    if (not state.mutated and state.committed
            and full_payload.startswith(state.committed)):
        delta = full_payload[len(state.committed):]
        # 新增段落若以换行开头，Qt 的 insertHtml 会把首个空 div 并进上一块，
        # 结果「进度行 + 结果行」被拼成一行。这种边界走 rewrite 重建块。
        if delta.startswith("\n"):
            delta = ""

    if delta:
        _trim_window(state)
        state.committed = "\n".join(state.lines)
        state.rendered_len = len(state.lines)
        return [("append", 0, delta)]

    # 有覆盖 / 光标改写：只重写尾部窗口对应的 block，历史块完全不动。
    # 首次写入一整块超长文本时 full_payload 会折出很多 block，必须全部落盘，
    # 不能先裁到 12 行再写——那会把前 90% 的内容直接丢掉。
    _trim_window(state)
    state.committed = "\n".join(state.lines)
    state.rendered_len = len(state.lines)
    return [("rewrite", count, full_payload)]


def _trim_window(state: ProgressState) -> None:
    """把跨块状态裁到末尾 TAIL_MAX 行；更早的行已经落在日志里。"""
    trimmed = max(0, len(state.lines) - TAIL_MAX)
    if trimmed:
        state.lines = state.lines[trimmed:]
        state.widths = state.widths[trimmed:]
        state.cursor = max(0, state.cursor - trimmed)


def _strip_controls(text: str) -> str:
    """给不经过行尾窗口的纯文本（无 \r）用：只清理不可见控制字符。"""
    return _CSI_RE.sub(lambda m: m.group(0) if _SGR_RE.fullmatch(m.group(0)) else "",
                       _OSC_RE.sub("", text))


def finalshell_text(text: str, state: ProgressState | None = None) -> tuple[str, ProgressState]:
    """兼容旧调用点：返回这块输出处理后行尾窗口的纯文本。

    旧版把每个 ``\\r`` 帧定格成独立行；新版返回的是**当前可见的那一帧**（FinalShell
    的原地刷新语义）。调用方若需要落盘操作，请直接用 :func:`progress_ops`。
    """
    st = state or ProgressState()
    progress_ops(text, st)
    return "\n".join(st.lines), st
