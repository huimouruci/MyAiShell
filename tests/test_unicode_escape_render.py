"""回归测试：终端输出里的 \\uXXXX 符号转义还原成真实字形。

背景：本机命令行窗口用 cmd.exe /c 跑 Python 工具时，rich / logging 检测到 stdout
不是 Unicode 终端，会把 ✓/⏱/✅ 打成 \\u2713 / \\u23f1 / \\u2705 字面量，MyAIShell
原来原样显示，看起来像乱码。渲染层只还原「符号类」转义，避免改动 JSON / repr 里
刻意保留的中文转义。

跑法：.venv\\Scripts\\python.exe -u tests\\test_unicode_escape_render.py
"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["MYSHELL_HOME"] = tempfile.mkdtemp(prefix="myshell_esc_")

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell.ansi import AnsiRenderer, decode_unicode_escapes  # noqa: E402
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


print("[1] 符号类转义还原")
cases = {
    r"\u2713": "✓",
    r"\u23f1": "⏱",
    r"\u2705": "✅",
    r"\u2192": "→",
    r"\u2713 \u23f1: 3.63s": "✓ ⏱: 3.63s",
}
for src, want in cases.items():
    got = decode_unicode_escapes(src)
    check(f"{src} -> {want}", got == want, got)

print("\n[2] 不该还原的保持原样")
keep = [
    r"\u4e2d\u6587",      # 中文：JSON / repr 里是有意义的原文
    r"\u0041",            # ASCII 字母
    r"\u0000",            # 控制字符
    r"\ud83d\ude00",      # 代理项：还原会得到无效字符
    r"\\u2713",           # 双反斜杠：字面的 \u2713
    r"\u271",             # 位数不足
    r"\uZZZZ",            # 非十六进制
]
for src in keep:
    got = decode_unicode_escapes(src)
    check(f"{src} 保持字面量", got == src, got)

print("\n[3] 渲染链路")
r = AnsiRenderer()
body = r.html("[COMPLETE] " + r"\u2705 Crawling test passed!")
check("AnsiRenderer 输出真实 ✓ 类符号", "✅" in body and r"\u2705" not in body, body)

r2 = AnsiRenderer()
body2 = r2.html("中文 " + r"\u4e2d" + " 与符号 " + r"\u2713")
check("中文转义不动、符号还原", r"\u4e2d" in body2 and "✓" in body2, body2)

print("\n[4] append_output 整链路")
app = QApplication([])
app.setStyleSheet(QSS)


class _Stub:
    cwd = "/tmp"
    busy = False

    def home_dir(self):
        return "/tmp"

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


page = _Page({"id": "t", "name": "t", "host": "h", "port": 22, "username": "root"},
             ConfigStore(), None)
page.resize(880, 560)
page.show()
page.session = _Stub()
page.append_output("[SCRAPE] https://crawl4ai.com  | " + r"\u2713" + " | " + r"\u23f1" + ": 0.08s\n")
text = page.out.toPlainText()
check("终端里显示真实符号", "✓" in text and "⏱" in text and r"\u2713" not in text, text[-200:])

page.out.clear()
page.append_output('JSON: {"msg": "' + r"\u4e2d\u6587" + '"}\n')
text2 = page.out.toPlainText()
check("JSON 里的中文转义不被改动", r"\u4e2d\u6587" in text2, text2[-200:])

print()
if FAILS:
    print(f"FAILED：{len(FAILS)} 项未通过 -> {FAILS}")
    sys.exit(1)
print("ALL PASS（0 失败）")
os._exit(0)
