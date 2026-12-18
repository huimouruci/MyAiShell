"""回归测试：提示符实时显示 conda 环境，切到 root 后自动消失。

背景：FinalShell 登录后在提示符前显示 ``(base)``，切到未执行 conda init 的 root
后该标识消失。MyAIShell 原来清空了远端 PS1、提示符本地拼接，conda 状态从未回传，
所以登录后看不到 ``(base)``，conda activate / deactivate 也完全没有界面反馈。

跑法：.venv\\Scripts\\python.exe -u tests\\test_conda_prompt.py
"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["MYSHELL_HOME"] = tempfile.mkdtemp(prefix="myshell_conda_")

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.ssh_session import SSHSession, _marker_echo  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


print("[1] 结束标记确实带回 conda 状态")
echo = _marker_echo("NS_END_abc:")
check("带上 CONDA_DEFAULT_ENV", "${CONDA_DEFAULT_ENV:-}" in echo, echo)
check("带上 conda 类型判定", "type -t conda" in echo, echo)
check("带上目录", "$PWD" in echo, echo)
check("带上真实用户", "$(id -un)" in echo, echo)
check("su/sudo 收尾用保存的退出码", "$__ns_rc" in _marker_echo("NS_END_abc:", "$__ns_rc"))

print("\n[2] 标记解析：环境与用户切换")
sess = SSHSession("127.0.0.1", 22, "xuexinkeji", "x")
marker = "NS_END_abc:"


def parse(tail):
    return sess._cut_marker(f"{marker}{tail}\n", marker, None, 0)


out, code, cwd = parse("0:xuexinkeji:base:function:/home/xuexinkeji")
check("登录后读到 base", sess.conda_env == "base", sess.conda_env)
check("退出码没被新字段带偏", code == 0, code)
check("目录没被新字段带偏", cwd == "/home/xuexinkeji", cwd)
check("用户没被新字段带偏", sess.user == "xuexinkeji", sess.user)

out, code, cwd = parse("0:xuexinkeji:omniedu:function:/home/xuexinkeji")
check("conda activate 后实时变成 omniedu", sess.conda_env == "omniedu", sess.conda_env)

out, code, cwd = parse("0:xuexinkeji::function:/home/xuexinkeji")
check("conda deactivate 后清空", sess.conda_env == "", sess.conda_env)

out, code, cwd = parse("0:root:base:file:/root")
check("root 继承 base 变量但没跑 conda init，不显示", sess.conda_env == "", sess.conda_env)
check("切到 root 后用户仍正确更新", sess.user == "root", sess.user)

out, code, cwd = parse("0:root:::/root")
check("root 无 conda 时不显示", sess.conda_env == "", (sess.conda_env, cwd, code))
check("三段空字段仍能解析目录", cwd == "/root", cwd)

out, code, cwd = parse("0:root:base:function:/tmp/a:b")
check("目录里带冒号不被截断", cwd == "/tmp/a:b", cwd)

out, code, cwd = parse("\x1b[?25h0:root:base:function:/root")
check("全屏程序退出补的 ANSI 不干扰环境解析", sess.conda_env == "base" and code == 0,
      (sess.conda_env, code))

print("\n[3] 兼容老版本标记")
sess.conda_env = "base"          # 先制造一个旧状态，确保老格式会把它清掉
out, code, cwd = parse("0:root:/root")
check("老格式仍能拿到退出码", code == 0, code)
check("老格式仍能拿到目录", cwd == "/root", cwd)
check("老格式不带环境时清空旧状态", sess.conda_env == "", sess.conda_env)

print("\n[4] 界面提示符")
app = QApplication([])
app.setStyleSheet(QSS)


class _Stub:
    def __init__(self):
        self.cwd = "/home/xuexinkeji"
        self.user = "xuexinkeji"
        self.conda_env = ""
        self.busy = False

    def home_dir(self):
        return "/home/xuexinkeji"

    def listdir(self, p):
        return []

    def run(self, cmd, timeout=60, on_chunk=None):
        return 0, "", self.cwd

    def close(self):
        pass


class _Page(SessionPage):
    def connect_server(self):
        self.session = _Stub()
        self.connected = True
        self._update_prompt()


srv = {"id": "t", "name": "测试", "host": "10.0.50.130", "port": 22, "username": "xuexinkeji"}
page = _Page(srv, ConfigStore(), None)
page.resize(880, 560)
page.show()
page.session = _Stub()
page.connected = True

page._update_prompt()
check("无 conda 时提示符和原来一致", page.prompt_label.text() == "xuexinkeji@10.0.50.130:/home/xuexinkeji$",
      page.prompt_label.text())

page.session.conda_env = "base"
page._update_prompt()
check("登录后显示 (base)", page.prompt_label.text() == "(base) xuexinkeji@10.0.50.130:/home/xuexinkeji$",
      page.prompt_label.text())

page.session.conda_env = "omniedu"
page._update_prompt()
check("切换环境后实时更新", page.prompt_label.text() == "(omniedu) xuexinkeji@10.0.50.130:/home/xuexinkeji$",
      page.prompt_label.text())

page.session.conda_env = ""
page._update_prompt()
check("退出环境后标识消失", page.prompt_label.text() == "xuexinkeji@10.0.50.130:/home/xuexinkeji$",
      page.prompt_label.text())

# _after_exec 是每条命令结束后的统一刷新点
page.session.conda_env = "vllm_env"
page._after_exec((0, "", "/home/xuexinkeji"))
check("命令结束后自动重绘提示符", page.prompt_label.text().startswith("(vllm_env) "),
      page.prompt_label.text())

page.session.user = "root"
page.session.conda_env = ""
page._after_exec((0, "", "/root"))
check("切到 root 后是 # 且没有 conda 标识",
      page.prompt_label.text() == "root@10.0.50.130:/home/xuexinkeji#",
      page.prompt_label.text())

# 没有 conda_env 属性的老 stub 也不能崩
class _LegacyStub(_Stub):
    pass


legacy = _LegacyStub()
del legacy.conda_env
page.session = legacy
page._update_prompt()
check("老会话对象缺少 conda_env 时不报错", "xuexinkeji@" in page.prompt_label.text(),
      page.prompt_label.text())

print()
if FAILS:
    print(f"FAILED：{len(FAILS)} 项未通过 -> {FAILS}")
    sys.exit(1)
print("ALL PASS（0 失败）")
os._exit(0)
