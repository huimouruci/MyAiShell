"""回归测试：全新安装必须是空列表（不能凭空出现任何服务器）。

覆盖三件事：
1. empty_config() 本身不带服务器、不带预置分组；
2. 首次启动在空目录里生成的配置是空列表；
3. 即使 %APPDATA%\\NetShell 里躺着旧配置，也不会被自动导入；
4. 空列表时界面给出「双击此处添加」的引导，添加一台后引导消失。

运行：.venv\\Scripts\\python.exe -u tests/test_fresh_start.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f"  {extra}"))
    if not cond:
        FAILS.append(name)


# ---------------------------------------------------------------- 纯配置层
print("[1] empty_config() 是真正的空配置")
from myaishell import config_store  # noqa: E402

cfg = config_store.empty_config()
check("servers 为空数组", cfg["servers"] == [], cfg.get("servers"))
check("groups 不预置任何分组", cfg["groups"] == [], cfg.get("groups"))
check("AI 参数默认不内置密钥", cfg["ai"].get("api_key", "") == "", cfg.get("ai"))
check("AI 接口地址默认为空（由用户填写）", cfg["ai"].get("base_url", "") == "", cfg.get("ai"))
check("赞助入口默认不显示（showDonate=0）", cfg.get("showDonate") == 0, cfg.get("showDonate"))


print("[2] 空目录首次启动 → 空列表，并落盘为 []")
tmp_home = Path(tempfile.mkdtemp(prefix="myshell_fresh_"))
os.environ["MYSHELL_HOME"] = str(tmp_home)
config_store._CONFIG_DIR = None

path = config_store.config_path()
store = config_store.ConfigStore()
check("配置文件建在指定目录", path.parent == tmp_home, f"{path.parent} vs {tmp_home}")
check("内存里没有服务器", store.servers() == [], store.servers())
check("首启就写出了配置文件", path.exists(), str(path))
disk = json.loads(path.read_text(encoding="utf-8"))
check("磁盘上的 servers 为空", disk["servers"] == [], disk.get("servers"))
check("磁盘上的 groups 为空", disk["groups"] == [], disk.get("groups"))
check("磁盘上的 showDonate 为 0（默认不显示赞助）", disk.get("showDonate") == 0, disk.get("showDonate"))


print("[3] AppData 里有旧 NetShell 配置也不会被带进来")
tmp_appdata = Path(tempfile.mkdtemp(prefix="myshell_appdata_"))
legacy = tmp_appdata / "NetShell"
legacy.mkdir(parents=True, exist_ok=True)
(legacy / "servers.json").write_text(
    json.dumps(
        {
            "version": 1,
            "ai": {},
            "groups": ["机房"],
            "servers": [
                {"id": "old1", "name": "129AI长机器", "group": "机房", "host": "10.0.50.129",
                 "port": 22, "username": "root", "password": "", "remember": True, "note": ""}
            ],
        },
        ensure_ascii=False,
    ),
    encoding="utf-8",
)

tmp_home2 = Path(tempfile.mkdtemp(prefix="myshell_fresh2_"))
os.environ["MYSHELL_HOME"] = str(tmp_home2)
os.environ["APPDATA"] = str(tmp_appdata)
config_store._CONFIG_DIR = None

store2 = config_store.ConfigStore()
check("没有继承旧 NetShell 的服务器", store2.servers() == [], store2.servers())
check("没有继承旧分组", store2.groups() == [], store2.groups())
check("没有生成 migrated 备份文件", not (tmp_home2 / "servers.migrated.json").exists())

# 清理旧的 AppData 影响，后续窗口测试用干净的 home
os.environ["MYSHELL_HOME"] = str(tmp_home)
config_store._CONFIG_DIR = None


# ---------------------------------------------------------------- 界面层
print("[4] 空列表界面的引导节点")
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QPushButton as _QPushButton  # noqa: E402

from myaishell.main_window import MainWindow, ROLE_KIND  # noqa: E402
from myaishell.theme import QSS  # noqa: E402

app = QApplication([])
app.setStyleSheet(QSS)
win = MainWindow()
win.resize(1100, 700)


def kinds():
    out = []

    def walk(item):
        out.append(item.data(0, ROLE_KIND))
        for j in range(item.childCount()):
            walk(item.child(j))

    for i in range(win.tree.topLevelItemCount()):
        walk(win.tree.topLevelItem(i))
    return out


check("初始列表没有任何 server 节点", "server" not in kinds(), kinds())
check("给出了 empty 引导节点", "empty" in kinds(), kinds())
label = ""
for i in range(win.tree.topLevelItemCount()):
    top = win.tree.topLevelItem(i)
    for j in range(top.childCount()):
        if top.child(j).data(0, ROLE_KIND) == "empty":
            label = top.child(j).text(0)
check("引导文案提示如何添加", "添加" in label or "新建" in label, label)
has_new_btn = any(b.text() == "新建连接" for b in win.findChildren(_QPushButton))
check("起始页提供「新建连接」入口", has_new_btn)

print("[5] 添加一台后引导消失、节点出现")
win.store.upsert({"name": "我的服务器", "group": "默认", "host": "192.168.1.10",
                  "port": 22, "username": "root", "password": "", "remember": True, "note": ""})
win.refresh_tree()
check("列表出现该服务器", "server" in kinds(), kinds())
check("引导节点已移除", "empty" not in kinds(), kinds())

print("[6] 双击引导节点会打开新建对话框")
win.store.delete(win.store.servers()[0]["id"])
win.refresh_tree()
opened = {"n": 0}
orig_new = win.new_server


def fake_new(*a, **k):
    opened["n"] += 1


win.new_server = fake_new  # 只验回调是否触发，不真的弹窗
for i in range(win.tree.topLevelItemCount()):
    top = win.tree.topLevelItem(i)
    for j in range(top.childCount()):
        it = top.child(j)
        if it.data(0, ROLE_KIND) == "empty":
            win._tree_activated(it, 0)
check("双击引导触发新建连接", opened["n"] == 1, opened)
win.new_server = orig_new

print("[7] 搜索无匹配时给出提示而不是空白")
win.store.upsert({"name": "甲机器", "group": "默认", "host": "10.1.1.1",
                  "port": 22, "username": "root", "password": "", "remember": True, "note": ""})
win.search.setText("找不到的关键字")
win.refresh_tree()
texts = []
for i in range(win.tree.topLevelItemCount()):
    top = win.tree.topLevelItem(i)
    for j in range(top.childCount()):
        texts.append(top.child(j).text(0))
check("出现无匹配提示", any("没有匹配" in t for t in texts), texts)
win.search.setText("")
win.refresh_tree()

print("[8] 旧配置没有 showDonate 时自动补 0，不显示赞助")
from myaishell import config_store as cs  # noqa: E402

old_home = Path(tempfile.mkdtemp(prefix="myshell_donate_"))
cs._CONFIG_DIR = None
os.environ["MYSHELL_HOME"] = str(old_home)
old_path = cs.config_path()
old_path.parent.mkdir(parents=True, exist_ok=True)
old_path.write_text(json.dumps({"version": 3, "servers": [], "groups": [],
                                "ui": {"theme": "dark"}}), encoding="utf-8")
old_store = cs.ConfigStore()
check("旧配置读入后不显示赞助", old_store.show_donate is False, old_store.data.get("showDonate"))
back = json.loads(old_path.read_text(encoding="utf-8"))
check("旧配置被补写 showDonate=0", back.get("showDonate") == 0, back.get("showDonate"))

back["showDonate"] = 1
old_path.write_text(json.dumps(back), encoding="utf-8")
check("改成 1 后显示赞助", cs.ConfigStore().show_donate is True)
back["showDonate"] = "1"
old_path.write_text(json.dumps(back), encoding="utf-8")
check("字符串 \"1\" 也认", cs.ConfigStore().show_donate is True)
back["showDonate"] = 7
old_path.write_text(json.dumps(back), encoding="utf-8")
check("非法值归一为 0（不显示）", cs.ConfigStore().show_donate is False)

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS}")
    sys.stdout.flush()
    os._exit(1)
print("ALL PASS")
sys.stdout.flush()
os._exit(0)
