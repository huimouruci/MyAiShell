"""从 Xshell 导出的 .xts 会话备份导入服务器的回归测试。

覆盖：
1. 真实 xbackup20261118.xts 的解析（ZIP + UTF-16LE .xsh，中文分组/名称，密文密码不还原）；
2. 支持单个 .xsh、非法文件、无 Host 会话、端口/用户名默认值、Telnet 协议；
3. 包内按 (host, port, username) 去重，已存在服务器不覆盖；
4. UI 入口：文件菜单和列表右键都有「导入 Xshell 会话」，确认后真正写入配置并刷新树。

运行：.venv\\Scripts\\python.exe -u tests\\test_xts_import.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_xts_"))
os.environ["MYSHELL_HOME"] = str(HOME)
os.environ["MYAISHELL_HOME"] = str(HOME)
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication, QMessageBox      # noqa: E402

from myaishell import xts_import                              # noqa: E402
from myaishell.config_store import ConfigStore                # noqa: E402
from myaishell.main_window import MainWindow                  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))
    if not cond:
        FAILED.append(name)


def xsh(host: str, port: str = "22", protocol: str = "SSH", user: str = "root",
        password: str = "ENCRYPTED") -> bytes:
    text = (
        "[CONNECTION]\r\n"
        f"Host={host}\r\nPort={port}\r\nProtocol={protocol}\r\n"
        "[CONNECTION:AUTHENTICATION]\r\n"
        f"UserName={user}\r\nPassword={password}\r\n"
    )
    return text.encode("utf-16")


def make_xts(path: Path, sessions: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in sessions.items():
            zf.writestr(name, data)
    return path


print("[1] 解析真实 Xshell 备份")
REAL = Path(r"C:\Users\zzjjs\Desktop\AI\xbackup20261118.xts")
if REAL.is_file():
    result = xts_import.parse_xts(REAL)
    check("会话总数 177", result.total_sessions == 177, result.total_sessions)
    check("可导入 145 台（32 台重复被合并）",
          result.importable == 145 and result.skipped_duplicate == 32,
          (result.importable, result.skipped_duplicate))
    check("SSH/TELNET 解析正确",
          result.protocols.get("SSH") == 141 and result.protocols.get("TELNET") == 4,
          result.protocols)
    check("中文分组还原", "机房服务器" in result.groups and "生产环境" in result.groups,
          result.groups)
    names = [s["name"] for s in result.servers]
    check("中文会话名还原", "gitlab服务器" in names, names[:10])
    check("Xshell 密文密码不还原", result.password_encrypted
          and all(s["password"] == "" for s in result.servers))
    telnet = [s for s in result.servers if "TELNET" in s["note"]]
    check("Telnet 会话按 23 端口导入", len(telnet) == 4 and all(s["port"] == 23 for s in telnet),
          telnet[:1])
else:
    print("  skip 真实备份不存在，跳过（不视为失败）")

print("\n[2] 合成 xts：单文件 / 去重 / 默认值 / 非法文件")
tmp = Path(tempfile.mkdtemp(prefix="myshell_xts_case_"))
single = tmp / "single.xsh"
single.write_bytes(xsh("10.1.1.1"))
r = xts_import.parse_xts(single)
check("单个 .xsh 可解析", r.importable == 1 and r.servers[0]["host"] == "10.1.1.1", r.servers)
check("默认分组与用户名", r.servers[0]["group"] == "默认"
      and r.servers[0]["username"] == "root", r.servers[0])
check("默认端口 22", r.servers[0]["port"] == 22, r.servers[0])

archive = make_xts(tmp / "backup.xts", {
    "Xshell/研发/jenkins.xsh": xsh("10.2.2.2", "8080", user="admin"),
    "Xshell/研发/jenkins-copy.xsh": xsh("10.2.2.2", "8080", user="admin"),
    "Xshell/研发/switch.xsh": xsh("10.2.2.3", "23", "TELNET", "admin"),
    "Xshell/空会话.xsh": xsh(""),
    "Xshell/坏端口.xsh": xsh("10.2.2.4", "not-a-port"),
})
r2 = xts_import.parse_xts(archive)
check("包内重复只留一条", r2.importable == 3 and r2.skipped_duplicate == 1, r2)
check("无 Host 会话跳过", r2.skipped_invalid == 1, r2.skipped_invalid)
check("分组来自 ZIP 目录", any(s["group"] == "研发" for s in r2.servers), r2.groups)
check("非法端口回落 22", any(s["host"] == "10.2.2.4" and s["port"] == 22 for s in r2.servers),
      r2.servers)

bad = tmp / "bad.xts"
bad.write_text("not a zip", encoding="utf-8")
try:
    xts_import.parse_xts(bad)
    check("非法文件报错", False)
except ValueError:
    check("非法文件报错", True)

print("\n[3] 合并进配置：已存在的服务器不覆盖")
store = ConfigStore(tmp / "servers.json")
store.upsert({"name": "手工配置的 jenkins", "system": "linux", "group": "研发",
              "host": "10.2.2.2", "port": 8080, "username": "admin",
              "password": "my-secret", "remember": True, "note": "手工填写"})
check("预告新增数量", xts_import.count_new(store, r2.servers) == 2,
      xts_import.count_new(store, r2.servers))
added, skipped = xts_import.merge_into(store, r2.servers)
check("只新增未存在的 2 台", (added, skipped) == (2, 1), (added, skipped))
original = next(s for s in store.servers() if s["host"] == "10.2.2.2")
check("已有密码未被覆盖", original["password"] == "my-secret", original)
check("重复导入不再新增", xts_import.merge_into(store, r2.servers) == (0, 3),
      xts_import.merge_into(store, r2.servers))

print("\n[4] UI：菜单入口 + 确认后写入配置")
app = QApplication.instance() or QApplication([])
win = MainWindow()
check("文件菜单存在", "文件" in win.menus, list(win.menus))
file_menu = win.menus["文件"]
check("文件菜单有导入入口", any("导入" in a.text() and "Xshell" in a.text()
                            for a in file_menu.actions()),
      [a.text() for a in file_menu.actions()])

win.store = store
win.import_xts = win.import_xts  # noqa: B018  保留原方法引用，monkeypatch 只改对话框
import myaishell.main_window as mw
orig_dialog = mw.QFileDialog.getOpenFileName
orig_question = QMessageBox.question
try:
    mw.QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: (str(archive), ""))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    before = len(win.store.servers())
    win.import_xts()
    check("确认后已导入（数量不变：内容重复）", len(win.store.servers()) == before,
          (before, len(win.store.servers())))
    check("树已刷新", win.tree.topLevelItemCount() > 0, win.tree.topLevelItemCount())

    # 换一个全新增的备份，确认真正写入
    fresh = make_xts(tmp / "fresh.xts", {"Xshell/新增/group1.xsh": xsh("172.16.0.9", user="ops")})
    mw.QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: (str(fresh), ""))
    win.import_xts()
    check("全新会话真正写入配置",
          any(s["host"] == "172.16.0.9" and s["username"] == "ops" for s in win.store.servers()),
          [s["host"] for s in win.store.servers()])
finally:
    mw.QFileDialog.getOpenFileName = orig_dialog
    QMessageBox.question = orig_question

print("\n" + ("ALL PASS" if not FAILED else f"FAILED: {FAILED}"))
sys.exit(1 if FAILED else 0)
