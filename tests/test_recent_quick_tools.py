"""本次三项改动的锁定测试：最近会话双击登录 / 快捷命令管理 / 工具行移除。

运行：.venv\\Scripts\\python.exe -u tests\\test_recent_quick_tools.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_rqt_"))
os.environ["MYSHELL_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication, QDialog, QPushButton  # noqa: E402

from myaishell import theme  # noqa: E402
import myaishell.dialogs as _dialogs  # noqa: E402
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.dialogs import QuickCommandsDialog  # noqa: E402

app = QApplication.instance() or QApplication([])
app.setStyleSheet(theme.build_qss(theme.DARK))

FAILS: list[str] = []


def check(name: str, ok: bool, extra: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  {extra}" if extra and not ok else ""))
    if not ok:
        FAILS.append(name)


# ---------------------------------------------------------------- 配置持久化
store = ConfigStore(HOME / "config.json")
for sid, name in (("a", "服务器A"), ("b", "服务器B")):
    store.upsert({"id": sid, "name": name, "host": f"10.0.0.{ord(sid)}", "username": "root",
                  "port": 22, "password": "", "remember": False, "system": "linux"})
store.touch_recent("a")
store.touch_recent("b")
store.touch_recent("a")
store.touch_recent("local")
check("最近会话最新在前且去重", store.recent_sids() == ["a", "b"], str(store.recent_sids()))
store.replace_quick_commands([
    {"label": "命令一", "cmd": "echo 1"},
    {"label": "命令二", "cmd": "echo 2"},
])
check("快捷命令写回", [q["label"] for q in store.quick_commands()] == ["命令一", "命令二"])

store2 = ConfigStore(HOME / "config.json")
check("重启后最近会话保留", store2.recent_sids() == ["a", "b"])
check("重启后快捷命令保留", [q["cmd"] for q in store2.quick_commands()] == ["echo 1", "echo 2"])

# 删除服务器后，归一化会剔除无效 sid
store2.delete("a")
store3 = ConfigStore(HOME / "config.json")
check("已删除服务器不出现在最近会话", store3.recent_sids() == ["b"], str(store3.recent_sids()))

# ---------------------------------------------------------------- 管理对话框 CRUD + 排序
# 用假的输入弹窗替代真实弹窗，避免离屏测试 exec() 阻塞；按队列给出每次输入值
_next_values: list[tuple[str, str]] = []


class _FakeEditDialog:
    def __init__(self, parent=None, label="", cmd="", editing=False):
        self._label, self._cmd = label, cmd

    def exec(self):
        if _next_values:
            self._label, self._cmd = _next_values.pop(0)
        return QDialog.DialogCode.Accepted

    @property
    def values(self):
        return {"label": self._label, "cmd": self._cmd}


_dialogs.QuickCommandEditDialog = _FakeEditDialog

dlg = QuickCommandsDialog(None, [{"label": "A", "cmd": "a"}, {"label": "B", "cmd": "b"}])
check("对话框载入列表", [q["label"] for q in dlg.commands] == ["A", "B"])
_next_values.append(("C", "c"))
dlg.add_item()
check("新增（弹窗）", [q["label"] for q in dlg.commands] == ["A", "B", "C"])
dlg.move_item(-1)
check("上移", [q["label"] for q in dlg.commands] == ["A", "C", "B"])
check("编辑按钮已改名", any(b.text() == "编辑" for b in dlg.findChildren(QPushButton)))
_next_values.append(("C2", "c2"))
dlg.edit_item()
check("编辑（弹窗）", dlg.commands[1] == {"label": "C2", "cmd": "c2"})
dlg.delete_item()
check("删除", [q["label"] for q in dlg.commands] == ["A", "B"])
check("无底部保存/取消按钮", not hasattr(dlg, "_on_accept") and not hasattr(dlg, "edit_label"))

# ---------------------------------------------------------------- 工具行移除（SessionPage）
from myaishell.ui_session import SessionPage  # noqa: E402

srv = {"id": "s", "name": "测试", "host": "127.0.0.1", "port": 22,
       "username": "root", "password": "x", "remember": False, "system": "linux"}
pg = SessionPage(srv, store3)
pg.resize(1000, 700)
pg.show()
app.processEvents()
for name in ("btn_history", "btn_options", "btn_quick", "btn_upload",
             "btn_download", "btn_find", "btn_font", "btn_bottom"):
    check(f"会话页工具按钮 {name} 已移除", not hasattr(pg, name))
check("命令栏只剩输入框一行", pg._command_bar.layout().count() == 1)
check("历史菜单保留", hasattr(pg, "history_menu"))
check("字号快捷键状态存在", hasattr(pg, "_term_font_px"))

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS[:8]}")
    sys.exit(1)
print("ALL_RECENT_QUICK_TOOLS_TESTS_PASSED")
