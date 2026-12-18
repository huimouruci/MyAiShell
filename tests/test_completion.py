"""Tab 路径补全：纯逻辑 + 真窗口两条链路。

运行：QT_QPA_PLATFORM=offscreen python tests/test_completion.py
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from myaishell.completer import (  # noqa: E402
    complete,
    common_prefix,
    replacement,
    resolve_dir,
    split_typed,
    token_start,
    word_at,
)

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


# ---------------------------------------------------------------- 纯逻辑
FS = {
    "/data": [
        {"name": "models", "is_dir": True},
        {"name": "datasets", "is_dir": True},
        {"name": "mysql", "is_dir": True},
        {"name": "my.cnf", "is_dir": False},
        {"name": "logs", "is_dir": True},
        {"name": ".hidden", "is_dir": False},
    ],
    "/data/mysql": [
        {"name": "data", "is_dir": True},
        {"name": "my.cnf", "is_dir": False},
    ],
    "/root": [
        {"name": "install.sh", "is_dir": False},
        {"name": "install.log", "is_dir": False},
    ],
}


def fake_listdir(path):
    if path not in FS:
        raise FileNotFoundError(path)
    return FS[path]


print("[1] 分词与拆解")
check("光标在词尾取到整词", word_at("cd /data/my", 11) == (3, "/data/my"))
check("光标在词中间只取前半段", word_at("cd /data/my", 10)[1] == "/data/m")
check("分号后重新起词", word_at("cd /data; ls /ro", 16)[1] == "/ro")
check("重定向后起词", word_at("echo hi > my.cnf", 16)[1] == "my.cnf")
check("拆出目录前缀", split_typed("/data/my") == ("/data/", "my"))
check("无斜杠时目录为空", split_typed("my") == ("", "my"))
check("token_start 边界安全", token_start("", 0) == 0)

print("[2] 目录解析")
check("相对路径基于 cwd", resolve_dir("", "/data", "/root") == "/data")
check("~ 展开为家目录", resolve_dir("~/", "/data", "/root") == "/root")
check("~ 子目录", resolve_dir("~/x/", "/data", "/root") == "/root/x")
check(".. 归一", resolve_dir("../etc/", "/data/mysql", "/root") == "/data/etc")
check("绝对路径归一", resolve_dir("/data//mysql/", "/", "/root") == "/data/mysql")

print("[3] 补全结果")
plan = replacement(complete("/data/mod", "/root", "/root", fake_listdir))
check("唯一命中补完目录并加斜杠", plan["word"] == "/data/models/", plan)
check("唯一命中不列候选", plan["candidates"] == [])

info = complete("/root/install", "/root", "/root", fake_listdir)
plan = replacement(info)
check("多命中补到公共前缀", plan["word"] == "/root/install.", plan)
check("公共前缀阶段不列候选", plan["candidates"] == [])

info = complete("/root/install.", "/root", "/root", fake_listdir)
plan = replacement(info)
check("前缀已最长时列出候选", sorted(plan["candidates"]) == ["install.log", "install.sh"], plan)
check("候选数量正确", plan["total"] == 2)

info = complete("/data/", "/root", "/root", fake_listdir)
check("列出目录全部子项", info is not None and len(info["matches"]) == 5, len(info["matches"]) if info else None)
plan = replacement(info)
check("无公共前缀时列候选", plan["word"] is None and plan["total"] == 5, plan)

plan = replacement(complete("/data/my", "/root", "/root", fake_listdir))
check("多命中但公共前缀等于已输入时不改文本", plan["word"] is None and sorted(plan["candidates"]) == ["my.cnf", "mysql/"], plan)

plan = replacement(complete("/data/my", "/root", "/root", fake_listdir))
check("唯一文件补空格", replacement(complete("/root/install.sh", "/root", "/root", fake_listdir))["word"] == "/root/install.sh ", plan)

check("隐藏文件默认不补", replacement(complete("/data/.", "/root", "/root", fake_listdir))["word"] == "/data/.hidden ")
check("无命中返回 None", complete("/data/zzz", "/root", "/root", fake_listdir) is None)
info = complete("", "/data", "/root", fake_listdir)
check("空词列出当前目录", info is not None and len(info["matches"]) == 5, info)
plan = replacement(info)
check("空词无公共前缀时只列候选", plan["word"] is None and plan["total"] == 5, plan)
check("目录不存在不抛异常", complete("/nope/x", "/root", "/root", fake_listdir) is None)

check("公共前缀函数", common_prefix(["abc1", "abd2", "abx"]) == "ab")
plan = replacement({"typed_dir": "/x/", "base": "", "matches": [
    {"name": f"{i}x", "is_dir": False} for i in range(500)]})
check("候选超量截断到 200", len(plan["candidates"]) == 200 and plan["total"] == 500, len(plan["candidates"]))

# ---------------------------------------------------------------- 真窗口
print("[4] 真窗口：按 Tab 触发补全")
from PySide6.QtCore import QEvent, QEventLoop, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

app = QApplication([])
app.setStyleSheet(QSS)


class StubSession:
    cwd = "/root"
    username = "root"

    def home_dir(self):
        return "/root"

    def listdir(self, path):
        if path not in FS:
            raise FileNotFoundError(path)
        return FS[path]

    def run(self, *a, **k):
        return 0, "", self.cwd

    def close(self):
        pass

    def alive(self):
        return True


class Page(SessionPage):
    def connect_server(self):
        self.session = StubSession()
        self.connected = True
        self._update_prompt()


store = ConfigStore()
page = Page(store.servers()[0] if store.servers() else {"name": "t", "host": "h", "port": 22, "username": "root"}, store)
page.resize(1000, 700)
page.show()


def press_tab():
    for typ in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        ev = QKeyEvent(typ, Qt.Key_Tab, Qt.NoModifier)
        app.sendEvent(page.cmd_input, ev)


def wait(ms=900):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def case_single():
    page.cmd_input.setText("ls /data/mod")
    page.cmd_input.setCursorPosition(len(page.cmd_input.text()))
    press_tab()
    wait()
    check("窗口内唯一命中补全为 /data/models/", page.cmd_input.text() == "ls /data/models/", repr(page.cmd_input.text()))
    check("光标停在插入内容之后",
          page.cmd_input.cursorPosition() == len("ls /data/models/"), page.cmd_input.cursorPosition())


def case_list():
    page.out.clear()
    page.cmd_input.setText("cat /root/install.")
    page.cmd_input.setCursorPosition(len(page.cmd_input.text()))
    press_tab()
    wait()
    text = page.out.toPlainText()
    check("多次命中时终端列出候选", "install.sh" in text and "install.log" in text, repr(text[-200:]))
    check("候选不破坏已输入内容", page.cmd_input.text() == "cat /root/install.", repr(page.cmd_input.text()))


def case_trailing_space():
    """截图场景：敲完命令和空格后直接按 Tab，应列出当前目录的文件。"""
    page.session.cwd = "/data"
    page.out.clear()
    page.cmd_input.setText("cat ")
    page.cmd_input.setCursorPosition(len(page.cmd_input.text()))
    press_tab()
    wait()
    text = page.out.toPlainText()
    check("命令后空格+Tab 列出当前目录文件",
          all(name in text for name in ("models/", "datasets/", "mysql/", "my.cnf", "logs/")),
          repr(text[-300:]))
    check("空词补全不破坏已输入命令", page.cmd_input.text() == "cat ", repr(page.cmd_input.text()))
    page.session.cwd = "/root"


def case_mid():
    page.cmd_input.setText("cd /data/my")
    page.cmd_input.setCursorPosition(len("cd /data/my"))
    press_tab()
    wait()
    plan_txt = page.cmd_input.text()
    check("前缀已最长时保留原文", plan_txt == "cd /data/my", repr(plan_txt))
    page.cmd_input.setText("cd /data/mysql")
    page.cmd_input.setCursorPosition(len(page.cmd_input.text()))
    press_tab()
    wait()
    check("补全后可继续补全下一层", page.cmd_input.text() == "cd /data/mysql/", repr(page.cmd_input.text()))


def case_nomatch():
    page.out.clear()
    page.cmd_input.setText("ls /data/zz")
    page.cmd_input.setCursorPosition(len(page.cmd_input.text()))
    press_tab()
    wait()
    check("无命中时输入不变", page.cmd_input.text() == "ls /data/zz", repr(page.cmd_input.text()))
    check("无命中时不打印候选", page.out.toPlainText().strip() == "", repr(page.out.toPlainText()))


def run():
    case_single()
    case_list()
    case_trailing_space()
    case_mid()
    case_nomatch()
    print()
    if FAILS:
        print(f"FAILED {len(FAILS)}: {FAILS}")
        os._exit(1)
    print("ALL PASS")
    os._exit(0)


def guarded():
    try:
        run()
    except Exception:
        import traceback
        traceback.print_exc()
        print("\n异常中止")
        os._exit(1)


QTimer.singleShot(200, guarded)
app.exec()
