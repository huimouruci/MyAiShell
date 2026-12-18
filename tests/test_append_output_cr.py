"""回归：append_output 对含 \\r 的输出不再吞掉夹在中间的真实内容。

旧实现只取 split(\"\\r\") 的首段与末段，把中间整段丢弃 —— 于是 free -g | awk 这类
命令的结果（前后裹着 bracketed-paste 转义 \\x1b[?2004l…\\r）被吞掉、只剩空末段把最后
一行清空。同时进度条（curl/wget，纯单行 \\r 刷新）仍能原地重写、不刷屏。
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path("D:/workbuddyworkspace/2026-11-02-14-39-31")
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication

import myaishell.ui_session as ui
from myaishell.config_store import ConfigStore


def _build_page():
    app = QApplication.instance() or QApplication(sys.argv)
    store = ConfigStore(Path(tempfile.mkdtemp(prefix="t_")) / "servers.json")
    srv = {"id": "t1", "name": "t", "system": "linux", "group": "默认",
           "host": "h", "port": 22, "username": "root", "password": "",
           "remember": False, "note": ""}
    page = ui.SessionPage(srv, store, None)
    return page


def check(label, cond, extra=""):
    status = "通过" if cond else "失败"
    print(f"[{status}] {label} {extra}")
    if not cond:
        globals()["_fail"] = globals().get("_fail", 0) + 1


# 1) 纯函数折叠：free|awk 的裸输出（与真实 on_chunk 回调内容一致）
raw = ('\x1b[?2004l\r\r\n总内存: 31.00G;已用内存: 2.00G;使用率: 6.45%\r\n'
       '\x1b[?2004h\x1b[?2004l\r')
vis = ui._cr_collapse(raw.replace("\r\n", "\n"))
check("折叠后保留内存行", "总内存: 31.00G;已用内存: 2.00G;使用率: 6.45%" in vis,
      repr(vis))
check("折叠后不含空行覆盖痕迹", "\x1b[?2004" not in vis)

# 2) 真实走 append_output：终端文档里应出现结果
page = _build_page()
page.append_cmd("free -g | awk 'NR==2 {printf \"总内存\"}\n")
page.append_output(raw)
doc = page._term_log.full.toPlainText()
check("append_output 后终端文档含结果", "总内存: 31.00G" in doc, repr(doc[-80:]))
check("append_output 后终端文档不含裸转义", "\x1b[?2004" not in doc)

# 3) 进度条（纯单行 \r 刷新，无 \n）按 FinalShell 原地覆盖，不刷屏
page2 = _build_page()
page2.append_html("下载中<br/>")
for pct in ("10%", "20%", "30%"):
    page2.append_output(f"\r{pct}")
    page2.append_output("\r50%")
doc2 = page2._term_log.full.toPlainText()
lines2 = [ln for ln in doc2.splitlines() if ln.strip()]
check("只显示末帧", lines2 == ["下载中", "50%"], repr(lines2))
check("历史行不被覆盖", "下载中" in doc2 and "10%" not in doc2 and "20%" not in doc2,
      repr(doc2[-80:]))
check("刷新次数不产生额外行", len(lines2) == 2, repr(lines2))

# 4) 普通无 \\r 输出不受影响
page3 = _build_page()
page3.append_output("hello\nworld\n")
doc3 = page3._term_log.full.toPlainText()
check("普通多行输出完整", "hello" in doc3 and "world" in doc3)

if globals().get("_fail"):
    print(f"\n有 {globals()['_fail']} 项失败")
    sys.exit(1)
print("\n全部通过")
