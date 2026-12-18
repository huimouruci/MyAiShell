"""回归测试：ANSI 序列不被 chunk 切断、marker 容忍插入序列、ll 蓝色不丢。

覆盖用户反馈的三个症状：
  1. vim 画面出现 ?25l / ,1A 乱码 —— 转义序列被固定尾巴切分切断；
  2. 连续命令提示「上一条命令还没返回」—— marker 和退出码之间被插入 ANSI
     后匹配失败，命令等超时、锁长期持有；
  3. ll 目录显示白色 —— SGR \\x1b[01;34m 被切断导致着色失效。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from myaishell.ssh_session import (
    _ansi_safe_cut, _marker_result_re, _MARKER_TAIL_STRIP,
)
from myaishell.ansi import SGR_RE

FAILS = []


def check(name, cond, info=""):
    ok = bool(cond)
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  -> {info}" if not ok and info else ""))
    if not ok:
        FAILS.append(name)


def chunks_of(buf, step, leave=24):
    """模拟 _collect_interactive 的尾巴切分，返回所有 emit 出去的片段。"""
    out, emitted = [], 0
    while len(buf) - emitted > leave:
        want = max(0, len(buf) - leave)
        safe = _ansi_safe_cut(buf, want, emitted)
        if safe <= emitted:
            break
        out.append(buf[emitted:safe])
        emitted = safe
    if emitted < len(buf):
        out.append(buf[emitted:])
    return out


print("[1] ANSI 安全切点：CSI 序列不会被切断")
buf = "hello \x1b[?25lworld\x1b[01;34mdir\x1b[0m tail"
for leave in range(0, 18):
    pieces = chunks_of(buf, 3, leave)
    joined = "".join(pieces)
    check(f"尾巴留白 {leave}：内容无损", joined == buf, repr(joined))
    # 任何一片都不能以裸 CSI 开头/结尾
    check(f"尾巴留白 {leave}：无半截 CSI",
          not any(p.endswith("\x1b") or p.endswith("\x1b[") for p in pieces),
          repr(pieces))

print("\n[2] marker 结果行容忍中间插入的 ANSI 序列")
marker = "NS_END_ab12cd34ef:"
for mid in ("", "\x1b[?25h", "\x1b[?1049l\x1b[?25h", "\x1b]0;title\x07"):
    line = f"{marker}{mid}0:root:/root\n"
    m = _marker_result_re(marker).search(line)
    check(f"插入 {mid!r} 后能匹配", m is not None, repr(line))
    if m:
        tail = _MARKER_TAIL_STRIP.sub("", line[line.index(marker) + len(marker):].split("\n")[0]).strip()
        check(f"插入 {mid!r} 后退出码正确", tail.startswith("0:root:"), repr(tail))

print("\n[3] ll 蓝色 SGR 序列完整、可被着色器识别")
ll_line = "drwxr-xr-x 2 root root 4096 Jan 1 00:00 \x1b[01;34mbackup\x1b[0m\n"
for leave in range(0, 16):
    pieces = chunks_of(ll_line, 3, leave)
    # 每个片段里若有 SGR，必须是完整的
    for p in pieces:
        if "\x1b[" in p:
            check(f"尾巴留白 {leave}：SGR 片段完整",
                  "\x1b[01;34m" in p or "\x1b[0m" in p, repr(p))
    check(f"尾巴留白 {leave}：重组后 SGR 可识别",
          SGR_RE.search("".join(pieces)) is not None)

print("\n[4] 全屏 vim 进出序列完整传递")
vim_stream = ("vim game.conf\r\n\x1b[?1049h\x1b[?25l"
              "{\"a\":1}\x1b[24;1H\x1b[?25h\x1b[?1049l"
              "root@host:~# \x1b[?2004h")
for leave in range(0, 20):
    pieces = chunks_of(vim_stream, 5, leave)
    joined = "".join(pieces)
    check(f"尾巴留白 {leave}：vim 流无损", joined == vim_stream)
    check(f"尾巴留白 {leave}：进屏序列完整", "\x1b[?1049h" in joined)
    check(f"尾巴留白 {leave}：退屏序列完整", "\x1b[?1049l" in joined)

print("\n[5] ll 目录蓝色：分片后仍能被 AnsiRenderer 正确着色")
from myaishell.ansi import AnsiRenderer
ll_line = ("total 8\r\n"
           "drwxr-xr-x 2 root root 4096 Jan 1 00:00 \x1b[01;34mbackup\x1b[0m\r\n"
           "-rw-r--r-- 1 root root 12 Jan 1 00:00 \x1b[0;32mnote.txt\x1b[0m\r\n")
for leave in (0, 5, 24, 128):
    r = AnsiRenderer()
    r.listing_hint = True
    html = "".join(r.html(c) for c in chunks_of(ll_line, leave))
    check(f"尾巴留白 {leave}：目录名着色且 lg 蓝色生效",
          "backup" in html and "#79a9ff" in html, repr(html[-160:]))
    check(f"尾巴留白 {leave}：普通文件绿色生效",
          "note.txt" in html and "#68c98d" in html, repr(html[-160:]))

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS[:8]}")
    sys.exit(1)
print("ALL ANSI CHUNK FIX TESTS PASSED")
