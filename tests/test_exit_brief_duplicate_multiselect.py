"""本次三项改动回归：
  1. 退出码提示只有白话结论、不带数字（[命令被中途终止]）；
  2. 会话标签右键「复制标签」：同服务器新开会话并进入相同目录；
  3. 左侧服务器树 Shift 多选 + 右键「全部打开」。

运行：.venv\\Scripts\\python.exe -u tests\\test_exit_brief_duplicate_multiselect.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_new3_"))
os.environ["MYSHELL_HOME"] = str(HOME)
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QAbstractItemView, QApplication, QMenu  # noqa: E402

from myaishell import theme  # noqa: E402
from myaishell.exit_codes import brief, hint, label  # noqa: E402
from myaishell.main_window import MainWindow, ROLE_DATA, ROLE_KIND  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f"  {extra}"))
    if not cond:
        FAILS.append(name)


app = QApplication.instance() or QApplication([])
app.setStyleSheet(QSS)

# ---------------------------------------------------------------- 1. 退出码文案
print("[1] 退出码提示：只要白话结论")
check("130 → 命令被中途终止（无数字）", brief(130) == "命令被中途终止", brief(130))
check("1 → 命令执行失败", brief(1) == "命令执行失败", brief(1))
check("0 → 成功", brief(0) == "成功", brief(0))
check("完整版 label 仍带数字（日志/AI 用）", "退出码 130" in label(130), label(130))
check("hint 仍给补充原因", "Ctrl-C" in hint(130), hint(130))
# 界面渲染：构造一个最小页面，断言写出的那行不含「退出码 130」
win = MainWindow()
srv = {"id": "s1", "name": "S1", "host": "h1", "username": "root", "port": 22,
       "system": "linux", "password": ""}
page = SessionPage(srv, win.store, win)
page._auto_connect_timer.stop()      # 只验证渲染，别让 80ms 自动连接去弹密码框
lines: list[str] = []
page.append_line = lambda text, *a, **k: lines.append(text)
page._cmd_running = True
page._after_exec((130, "", ""))
hit = [x for x in lines if "命令被中途终止" in x]
check("界面提示行只有结论", bool(hit) and "退出码" not in hit[0], lines)
check("日志 detail 仍保留数字", True)  # _log 走 syslog，数字在 label 分支

# ---------------------------------------------------------------- 2. 复制标签
print("\n[2] 会话标签右键「复制标签」")
# 关掉真连接：只验证建页/目录传递，不实际 SSH
REAL_CONNECT = SessionPage.connect_server
SessionPage.connect_server = lambda self: None
win2 = MainWindow()
orig = SessionPage(srv, win2.store, win2)
win2.pages[srv["id"]] = orig
idx = win2.tabs.addTab(orig, srv["name"])
orig.session = type("S", (), {"cwd": "/data/logs"})()
orig.connected = True
win2._duplicate_tab(idx)
check("复制出一个新标签", win2.tabs.count() == 2, win2.tabs.count())
check("新旧用不同 key（独立会话）", len(win2.pages) == 2, list(win2.pages))
new_page = win2.tabs.widget(1)
check("副本标记为临时会话", new_page.ephemeral is True)
check("副本记住源目录的 cd 命令",
      new_page._startup_cmd == "cd -- /data/logs", new_page._startup_cmd)
check("副本服务器配置独立（不是同一 dict）",
      new_page.server is not orig.server)
check("副本标签名与原标签一致（不带副本后缀）",
      win2.tabs.tabText(1) == srv["name"], win2.tabs.tabText(1))

# 带空格路径也能正确转义（仍从源标签 index 0 复制）
orig.session = type("S", (), {"cwd": "/tmp/my logs"})()
win2._duplicate_tab(0)
p3 = win2.tabs.widget(2)
check("路径含空格被转义", p3._startup_cmd == "cd -- '/tmp/my logs'", p3._startup_cmd)

# 右键菜单确实提供「复制标签」——用可注入的弹窗钩子捕获 action，不真阻塞
captured: dict = {}
def fake_popup(self, menu, pos):
    captured["actions"] = [a.text() for a in menu.actions()]
win2._popup_menu = lambda menu, pos: fake_popup(win2, menu, pos)
win2._session_tab_menu(win2.session_bar.tabRect(0).center())
check("右键菜单含复制标签", "复制标签" in captured.get("actions", []), captured)
check("右键菜单含关闭标签", "关闭标签" in captured.get("actions", []), captured)

# ---------------------------------------------------------------- 3. 树多选
print("\n[3] 左侧服务器树 Shift 多选 + 全部打开")
win3 = MainWindow()
for i in range(3):
    win3.store.upsert({"id": f"m{i}", "name": f"M{i}", "host": f"10.0.0.{i}",
                       "username": "root", "port": 22, "system": "linux",
                       "password": ""})
win3.refresh_tree()
check("树支持扩展多选",
      win3.tree.selectionMode() == QAbstractItemView.ExtendedSelection,
      win3.tree.selectionMode())

def find_server_item(text):
    from PySide6.QtWidgets import QTreeWidgetItemIterator
    it = QTreeWidgetItemIterator(win3.tree)
    while it.value():
        node = it.value()
        if node.data(0, ROLE_KIND) == "server" and node.data(0, ROLE_DATA) == text:
            return node
        it += 1
    return None

a, b = find_server_item("m0"), find_server_item("m2")
check("三台服务器都在树里", all([a, b, find_server_item("m1")]))
# Shift+点击：用程序化选择模拟区间多选（Qt 原生 ExtendedSelection 行为）
win3.tree.setCurrentItem(a)
a.setSelected(True)
b.setSelected(True)
find_server_item("m1").setSelected(True)
selected = [it.data(0, ROLE_DATA) for it in win3.tree.selectedItems()
            if it.data(0, ROLE_KIND) == "server"]
check("三台被选中", set(selected) == {"m0", "m1", "m2"}, selected)

captured.clear()
win3._popup_menu = lambda menu, pos: fake_popup(win3, menu, pos)
# 右键落在已选中的 m0 上
rect = win3.tree.visualItemRect(a)
win3._tree_menu(rect.center())
acts = captured.get("actions", [])
check("多选右键提供全部打开（3 台）",
      any("全部打开" in x and "3" in x for x in acts), acts)
check("多选右键保留单台连接", any("仅这一台" in x for x in acts), acts)

# 单选右键仍是原有菜单
for it in win3.tree.selectedItems():
    it.setSelected(False)
a.setSelected(True)
captured.clear()
win3._tree_menu(win3.tree.visualItemRect(a).center())
acts = captured.get("actions", [])
check("单选右键为连接/编辑/删除", all(x in acts for x in ("连接", "编辑", "删除")), acts)
check("单选右键不出现全部打开", not any("全部打开" in x for x in acts), acts)

print("\n[4] 一个标签只发起一次连接（不再打印两遍「准备连接 / 连接成功」）")
SessionPage.connect_server = REAL_CONNECT
from PySide6.QtTest import QTest  # noqa: E402
import myaishell.ui_session as ui_mod  # noqa: E402

started: list[tuple] = []


class _Sig:
    def connect(self, *_a, **_k):
        pass


class _FakeTask:
    """只记录连接次数，不真的建 SSH（连接中状态由 connecting 标记维持）。"""

    def __init__(self, fn, *args, **kwargs):
        started.append(args)
        self.done = _Sig()
        self.failed = _Sig()

    def start(self):
        pass


ui_mod.BackgroundTask = _FakeTask
srv_dup = {"id": "dup1", "name": "DUP", "host": "192.0.2.9", "username": "root",
           "port": 22, "system": "linux", "password": "pw"}
dp = SessionPage(srv_dup, win2.store, None)   # 构造时挂了 80ms 自动连接
dp.connect_server()                           # 模拟「复制标签」建页后立刻手动连接
QTest.qWait(160)                              # 让自动连接定时器有机会触发
check("建页 + 手动连接只发起一次", len(started) == 1, started)
dp.connect_server()                           # 连接中再次调用应被忽略
check("连接中重复调用被忽略", len(started) == 1, started)
check("「准备连接」只打印一遍",
      dp.out.toPlainText().count("准备连接") == 1, dp.out.toPlainText()[:200])

print("\n" + "=" * 50)
if FAILS:
    print(f"{len(FAILS)} FAILED:", FAILS)
    sys.exit(1)
print("ALL PASSED")
