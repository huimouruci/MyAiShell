"""退出码文案与 pipefail 回归测试。

跑法：.venv\\Scripts\\python.exe -u tests\\test_exit_code_text.py
"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["MYSHELL_HOME"] = tempfile.mkdtemp(prefix="myshell_exit_")

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.exit_codes import explain, for_model, hint, label, result_line  # noqa: E402
from myaishell.ssh_session import _INIT_LINE, SSHSession  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


print("[1] 退出码翻译成人话")
CASES = {
    0: ("成功", ""),
    1: ("命令执行失败", "grep"),
    2: ("命令未成功", "输出"),
    126: ("没有执行权限", "chmod +x"),
    127: ("找不到这个命令", "拼写"),
    130: ("命令被中途终止", "Ctrl-C"),
    137: ("命令被中途终止", "内存"),
    255: ("SSH 层出错", "连接"),
    -1: ("没拿到退出码", "超时"),
}
for code, (title, keyword) in CASES.items():
    got_title, got_hint = explain(code)
    check(f"{code} -> {title}", title in got_title, got_title)
    check(f"{code} 的提示里有「{keyword}」", keyword in got_hint, got_hint)

check("1 不再只说「失败」而是给出常见原因", "参数" in hint(1) and "权限" in hint(1), hint(1))
check("成功没有多余提示", hint(0) == "", hint(0))
check("未知退出码也能解释", bool(explain(42)[0]), explain(42))
check("label 一行含说明", label(1) == "退出码 1 · 命令执行失败", label(1))
check("成功只说执行成功，不重复退出码 0", result_line(0) == "执行成功", result_line(0))
check("失败沿用 label", result_line(127) == label(127), result_line(127))
check("给模型的版本带含义", for_model(1) == "1（命令执行失败）", for_model(1))

print("\n[2] 会话初始化打开 pipefail")
check("初始化行含 set -o pipefail", "set -o pipefail" in _INIT_LINE, _INIT_LINE)
check("pipefail 放在关回显之前", _INIT_LINE.index("pipefail") < _INIT_LINE.index("stty -echo"), _INIT_LINE)
check("超时复位也会重开 pipefail", "set -o pipefail" in SSHSession._RESET_LINE, SSHSession._RESET_LINE)
check("初始化行仍然清空提示符", "PS1=''" in _INIT_LINE, _INIT_LINE)

print("\n[3] 界面提示")
app = QApplication([])
app.setStyleSheet(QSS)


class _Stub:
    cwd = "/root"
    busy = False

    def home_dir(self):
        return "/root"

    def listdir(self, p):
        return []

    def run(self, cmd, timeout=60, on_chunk=None):
        return 0, "", "/root"

    def close(self):
        pass


class _Page(SessionPage):
    def connect_server(self):
        self.session = _Stub()
        self.connected = True
        self._update_prompt()


page = _Page({"id": "t", "name": "测试", "host": "h", "port": 22, "username": "root"}, ConfigStore(), None)
page.resize(880, 560)
page.show()
page.session = _Stub()
page.connected = True
page._update_prompt()

page._after_exec((1, "", "/root"))
text = page.out.toPlainText()
check("终端只显示白话结论、不刷退出码数字",
      "命令执行失败" in text and "退出码" not in text, text[-200:])
check("终端补了一行常见原因", "grep" in text, text[-200:])

page.out.clear()
page._after_exec((0, "", "/root"))
check("成功时不刷退出码", "退出码" not in page.out.toPlainText(), page.out.toPlainText()[-120:])

page.out.clear()
page._after_exec((-1, "", "/root"))
check("超时(-1)不在终端重复报码", "退出码" not in page.out.toPlainText(), page.out.toPlainText()[-120:])

page.out.clear()
page._after_exec((127, "", "/root"))
check("找不到命令时说明具体原因", "找不到这个命令" in page.out.toPlainText(), page.out.toPlainText()[-200:])

# 客户端已给出明确回执时，不再叠加退出码推测（否则 ls 找不到文件会被误读成命令写错）
page.out.clear()
page._after_exec((2, "ls: cannot access '/xxdata/a.txt': No such file or directory", "/root"))
text = page.out.toPlainText()
check("有明确输出时不叠加「命令未成功」推测", "命令未成功" not in text, text[-200:])
check("有明确输出时不叠加「看输出/常见原因」推测", "└" not in text, text[-200:])

page.out.clear()
page._after_exec((1, "Permission denied", "/root"))
text = page.out.toPlainText()
check("退出码 1 有输出时同样不叠加推测", "命令执行失败" not in text and "└" not in text, text[-200:])

print()
if FAILS:
    print(f"FAILED：{len(FAILS)} 项未通过 -> {FAILS}")
    sys.exit(1)
print(f"ALL PASS（{len(FAILS)} 失败）")
os._exit(0)
