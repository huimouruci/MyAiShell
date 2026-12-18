"""按 IP 分文件记录操作日志（myshell.oplog）自检。

独立运行（不依赖 PySide6）：
    .venv\\Scripts\\python.exe tests\\test_oplog.py

用临时目录 monkeypatch oplog.log_dir，日志全部落到临时目录，不碰真实项目。
"""
from __future__ import annotations

import re
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from myaishell import oplog  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name
          + (f"  -> {detail}" if not cond else ""), flush=True)
    if not cond:
        FAILS.append(name)


def test_dir_and_name() -> None:
    host = "10.0.50.31"
    d = oplog.log_dir()
    check("1a log 目录初始不存在（验证自动创建）", not d.exists(), str(d))
    p = oplog.log_path(host)
    check("1b 文件名是 IP.log", p.name == "10.0.50.31.log", p.name)
    oplog.write(host, "连接", "SSH 登录", "root@10.0.50.31", "成功")
    check("1c 写日志后自动创建 log 目录", d.is_dir(), str(d))
    check("1d 对应 IP 日志文件已生成", p.exists(), str(p))


def test_read_back() -> None:
    host = "10.0.50.32"
    oplog.write(host, "文件", "上传", "a.txt -> /tmp/a.txt", "完成")
    lines = oplog.read(host)
    check("2a read 能读回一条", len(lines) == 1, repr(lines))
    if not lines:
        return
    text = lines[0]
    check("2b 含 category", "文件" in text, text)
    check("2c 含 action", "上传" in text, text)
    check("2d 含 detail", "a.txt" in text, text)
    check("2e 含 result", "完成" in text, text)
    check("2f 含本地时间戳（精确到秒）",
          bool(re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", text)), text)
    check("2g 字段用 ' | ' 分隔（5 字段）", text.count(" | ") == 4, text)


def test_secret_mask() -> None:
    host = "10.0.50.33"
    detail = "sk-abcdef123456 用 password=secret123 登录，另 -p mypass123"
    oplog.write(host, "连接", "登录", detail, "成功")
    text = "\n".join(oplog.read(host))
    check("3a sk- 密钥不落盘", "sk-abcdef123456" not in text, text)
    check("3b password= 密码不落盘", "secret123" not in text, text)
    check("3c -p 密码不落盘", "mypass123" not in text, text)
    check("3d 脱敏标记 *** 存在", "***" in text, text)


def test_malicious_host() -> None:
    d = oplog.log_dir().resolve()
    # 安全文件名 = 是单个 .log 文件、且不含任何非法字符（中文等合法字符允许保留）
    illegal_re = re.compile(r'[\\/:*?"<>|\s\x00-\x1f\x7f]')

    def safe_name(name: str) -> bool:
        return name.endswith(".log") and name != ".log" and not illegal_re.search(name)

    hosts = ("../../etc/passwd", "..\\..\\windows\\system32",
             "a/b:c*d?e\"f<g>h|i", "带 空格 的主机", "   ", "")
    for host in hosts:
        p = oplog.log_path(host)
        check(f"4a 文件名安全 {host!r}", safe_name(p.name), p.name)
        check(f"4b 无目录穿越 {host!r}", p.resolve().parent == d, str(p))
        oplog.write(host, "测试", "动作", "详情", "结果")
    check("4c 空 host 用 unknown", oplog.log_path("").name == "unknown.log",
          oplog.log_path("").name)
    check("4d log 目录下未被造出子目录",
          all(not x.is_dir() for x in oplog.log_dir().iterdir())
          if oplog.log_dir().exists() else False)


def test_newline_flatten() -> None:
    host = "10.0.50.34"
    oplog.write(host, "命令", "执行", "第一行\r\n第二行\n第三行", "OK")
    lines = oplog.read(host)
    check("5a 一条日志只占一行", len(lines) == 1, repr(lines))
    if lines:
        check("5b 换行被压成字面量 \\n",
              "\\n" in lines[0] and "\n" not in lines[0], repr(lines[0]))


def test_concurrent_write() -> None:
    host = "10.0.50.35"
    total = 20

    def worker(k: int) -> None:
        for i in range(5):
            oplog.write(host, "并发", f"动作-{k}-{i}", f"详情-{k}-{i}", "OK")

    threads = [threading.Thread(target=worker, args=(k,)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    lines = oplog.read(host, limit=100)
    check("6 并发写 20 条不丢行", len(lines) == total, f"实际 {len(lines)} 行")


def test_rotation() -> None:
    host = "rot-host"
    p = oplog.log_path(host)
    rotated = p.with_name(p.stem + ".1.log")
    # 先用一条大记录把文件撑过 5 MB
    big = "x" * (oplog.MAX_BYTES + 1024)
    oplog.write(host, "轮转", "大记录", big, "OK")
    check("7a 轮转前文件已超过上限",
          p.exists() and p.stat().st_size > oplog.MAX_BYTES,
          str(p.stat().st_size) if p.exists() else "文件不存在")
    # 再写一条，触发轮转
    oplog.write(host, "轮转", "新记录", "新的一行", "OK")
    check("7b 超限轮转出 .1.log", rotated.exists(), str(rotated))
    lines = oplog.read(host)
    check("7c 轮转后新文件只含最新一条",
          len(lines) == 1 and "新记录" in lines[0], repr(lines))
    if rotated.exists():
        old = rotated.read_text(encoding="utf-8", errors="replace")
        check("7d 旧内容保留在 .1.log", "大记录" in old, old[:80])


def main() -> int:
    original_log_dir = oplog.log_dir
    with tempfile.TemporaryDirectory() as tmp:
        # log 子目录初始不存在，由 write 自动创建
        target = Path(tmp) / "log"
        oplog.log_dir = lambda: target
        try:
            test_dir_and_name()
            test_read_back()
            test_secret_mask()
            test_malicious_host()
            test_newline_flatten()
            test_concurrent_write()
            test_rotation()
        finally:
            oplog.log_dir = original_log_dir

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("全部通过（0 失败）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
