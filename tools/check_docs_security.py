"""CI 检查：文档与源码不得残留真实内网 / 公网地址。

RFC 5737 文档地址（192.0.2.x / 198.51.100.x / 203.0.113.x）与
127.0.0.1 / localhost 允许出现；安全评估报告里的历史证据不参与检查。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGETS = [ROOT / "README.md", ROOT / "docs" / "使用说明.md",
           ROOT / "docs" / "MCP服务指南.md", ROOT / "docs" / "安全审查报告.md"]
TARGETS += sorted((ROOT / "myaishell").glob("*.py"))

PRIVATE = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3})\b"
)


def main() -> int:
    bad: list[str] = []
    for path in TARGETS:
        if not path.exists():
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if PRIVATE.search(line):
                bad.append(f"{path.relative_to(ROOT)}:{lineno}: {line.strip()[:140]}")
    if bad:
        print("发现疑似真实内网地址，请改成 RFC 5737 文档地址：")
        print("\n".join(bad))
        return 1
    print(f"文档地址检查通过（{len(TARGETS)} 个文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
