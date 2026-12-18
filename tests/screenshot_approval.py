"""确认框截图（开发自用）：展示「解释命令含义」入口与展开后的解释面板。

用法：
    python -u tests/screenshot_approval.py            # → docs/screenshot-approval.png

说明：
  * 走 windows 平台插件，字体才正常；offscreen 下会全是方块。
  * 解释文案是内置的示例文本，不调用大模型，也不写任何配置文件。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtWidgets import QApplication

from myaishell.dialogs import ApprovalDialog
from myaishell.theme import QSS

CMDS = ["xz -t /xxdata/mysql-8.0.36-linux-glibc2.12-x86_64.tar.xz 2>&1 | head -5"]
REASON = ("xz -t /xxdata/mysql-8.0.36-linux-glibc2.12-x86_64.tar.xz 2>&1 | head -5\n"
          "    → 存在写入/重定向等副作用")

EXPLAIN = """命令作用：
xz -t xxx.tar.xz → 测试压缩包完整性，不执行解压
2>&1 | head -5 → 把标准错误并入标准输出，只显示前 5 行

整句含义：
xz 先把包真正解一遍但只校验、不落盘，2>&1 确保校验失败的信息也能被 head 捕获，
head -5 截断输出避免刷屏；整句就是在确认这个 MySQL 安装包有没有损坏。

执行后果：
只读取压缩包，不写文件、不改配置、不动服务，可反复执行。风险极低；
包损坏会输出错误信息并以非 0 退出码收尾，包正常则只有“校验通过”之类的一两行。"""


def main() -> int:
    app = QApplication([])
    app.setStyleSheet(QSS)

    dlg = ApprovalDialog(None, CMDS, REASON,
                         ai={"base_url": "http://stub/v1", "api_key": "stub", "model": "stub"},
                         explain_fn=lambda cmds: EXPLAIN)
    dlg.resize(720, 470)
    dlg._toggle_explain()
    dlg._explain_text = EXPLAIN
    dlg.explain_box.setPlainText(EXPLAIN)
    dlg.show()

    out = Path(__file__).resolve().parents[1] / "docs" / "screenshot-approval.png"
    out.parent.mkdir(parents=True, exist_ok=True)

    deadline = time.time() + 1.0
    while time.time() < deadline:
        app.processEvents()
        time.sleep(0.02)
    ok = dlg.grab().save(str(out))
    print("saved" if ok else "save failed", out, flush=True)
    sys.stdout.flush()
    os._exit(0 if ok else 1)


if __name__ == "__main__":
    sys.exit(main())
