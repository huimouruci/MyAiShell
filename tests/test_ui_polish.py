"""回归测试：菜单/文案改名、对勾样式、左侧列表收起手柄、AI 未配置置灰。

运行：.venv\\Scripts\\python.exe -u tests\\test_ui_polish.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_ui_"))
os.environ["MYSHELL_HOME"] = str(HOME)          # 配置隔离，别动真实配置
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication, QCheckBox  # noqa: E402

from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.dialogs import AISettingsDialog  # noqa: E402
from myaishell.main_window import DotsHandle, MainWindow  # noqa: E402
from myaishell import theme  # noqa: E402
from myaishell.theme import QSS, asset_dir  # noqa: E402
from myaishell.ui_session import AI_LOCK_TIP, SessionPage  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


class StubSession:
    cwd = "/root"
    username = "root"

    def home_dir(self):
        return "/root"

    def listdir(self, path):
        return []

    def alive(self):
        return True

    def run(self, *a, **k):
        return 0, "", self.cwd

    def close(self):
        pass


class StubPage(SessionPage):
    def connect_server(self):
        self.session = StubSession()
        self.connected = True
        self._update_prompt()


app = QApplication([])
app.setStyleSheet(QSS)
SRV = {"name": "t", "host": "h", "port": 22, "username": "root"}

print("[1] 文案：千问模型 -> AI 大模型")
check("界面样式表不再出现「千问」", "千问" not in QSS)
dlg = AISettingsDialog(None, {"base_url": "http://x/v1", "model": "m"})
check("AI 设置窗口标题为「AI 大模型设置」", dlg.windowTitle() == "AI 大模型设置", dlg.windowTitle())
check("AI 设置提示说明留空会置灰", "置灰" in dlg.hint.text(), dlg.hint.text())
win = MainWindow()
win.resize(1200, 720)
win.show()
app.processEvents()
labels = [a.text() for a in win.menu_bar.actions()]
tool = win.menus["工具"]
tool_items = [a.text() for a in tool.actions()]
check("工具菜单含「AI 大模型设置」", "AI 大模型设置" in tool_items, tool_items)
check("菜单里没有「千问」字样", not any("千问" in t for t in tool_items), tool_items)
check("菜单顺序仍是 文件/工具/视图/帮助", labels == ["文件", "工具", "视图", "帮助"], labels)
check("菜单栏挂在左侧面板内（随侧栏一起收起）", win.menu_bar.parent() is win.split.widget(0),
      type(win.menu_bar.parent()).__name__)
check("窗口顶部不再单独占一条菜单栏", len(win.menuBar().actions()) == 0)

print("[1b] 文件页跟随命令行当前目录")


class _Sess:
    cwd = "/var/log/nginx"

    def home_dir(self):
        return "/root"

    def listdir(self, path):
        return [{"name": "a.log", "is_dir": False, "is_link": False, "size": 1,
                 "mtime": 0, "perm": "-rw-r--r--", "path": path + "/a.log"}]

    def alive(self):
        return True

    def close(self):
        pass


class _Page(SessionPage):
    def connect_server(self):
        self.session = _Sess()
        self.connected = True
        self._update_prompt()
        self._sync_files_to_cwd()      # 与真实 _on_connected 尾部的动作保持一致


pg = _Page(SRV, win.store)
pg.resize(900, 600)
pg.show()
pg.connect_server()


def wait_for(pred, rounds=200):
    for _ in range(rounds):
        app.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return False


wait_for(lambda: pg.files.remote_path == "/var/log/nginx")
check("连上后文件页远程栏已同步到命令行目录", pg.files.remote_path == "/var/log/nginx", pg.files.remote_path)
pg.files._goto_remote("/tmp")
wait_for(lambda: pg.files.remote_path == "/tmp")
pg.tabs.setCurrentIndex(1)
wait_for(lambda: pg.files.remote_path == "/var/log/nginx")
check("切到文件页时回到命令行所在目录", pg.files.remote_path == "/var/log/nginx", pg.files.remote_path)

print("[2] 勾选框：打勾样式而不是整块涂蓝")
rule_start = QSS.index("QCheckBox::indicator:checked")
rule = QSS[rule_start: QSS.index("}", rule_start)]
check("勾选态使用对勾图片", "image: url(" in rule, rule.replace("\n", " "))
check("勾选态不再整块填 ACCENT 色", "background: #4a9eff" not in rule, rule.replace("\n", " "))
check("对勾图片存在", (asset_dir() / "check.png").exists(), str(asset_dir() / "check.png"))
cb = QCheckBox("记住密码")
cb.setChecked(True)
cb.show()
app.processEvents()
img = cb.grab().toImage()
shades = set()
for y in range(img.height()):
    for x in range(img.width()):
        c = img.pixelColor(x, y)
        if c.alpha() > 200:
            shades.add((c.red(), c.green(), c.blue()))
accent_hits = sum(1 for s in shades if s[0] < 100 and 130 < s[1] < 190 and s[2] > 200)
check("渲染后没有大面积纯蓝色块", accent_hits < 40, f"不同蓝色数={accent_hits}")

print("[3] 左侧列表收起 / 展开")
split = win.split
check("分隔条收窄到 6px", split.handleWidth() == 6, split.handleWidth())
handle = split.handle(1)
check("分隔条是自绘圆点手柄", isinstance(handle, DotsHandle), type(handle).__name__)
check("手柄有单击提示", "收起" in handle.toolTip(), handle.toolTip())
width_before = split.widget(0).width()
check("初始左侧列表可见且有宽度", width_before > 100, width_before)
split.toggle_sidebar()
app.processEvents()
check("单击后左侧列表收起（宽度归零）", split.widget(0).width() == 0, split.widget(0).width())
check("收起时菜单栏一起收起", win.menu_bar.width() == 0, win.menu_bar.width())
check("收起状态被记住", split.collapsed is True)
check("收起后手柄仍在，可以再点开", handle.isVisible() and split.handleWidth() == 6)
split.toggle_sidebar()
app.processEvents()
check("再次单击恢复原宽度", split.widget(0).width() == width_before, split.widget(0).width())
check("展开状态被记住", split.collapsed is False)

print("[4] AI 未配置时自然语言区置灰")
cfg_path = HOME / "servers.json"
store = ConfigStore(cfg_path)
store.update_ai(base_url="", model="")
reloaded = ConfigStore(cfg_path)
check("清空的接口地址会持久保存（不回落默认值）", reloaded.ai.get("base_url") == "", repr(reloaded.ai.get("base_url")))
page = StubPage(SRV, reloaded)
page.resize(1000, 640)
page.show()
page.connect_server()
app.processEvents()
check("未配置判定为不可用", page._ai_ready is False)
check("提示文案与需求一致", page.ai_lock_label.text() == "大模型自然语言指令需在AI里配置大模型方可使用",
      page.ai_lock_label.text())
check("灰色提示页顶替聊天区", page.chat_stack.currentWidget() is page.ai_blocked)
check("输入框被禁用", not page.nl_input.isEnabled())
check("发送按钮被禁用", not page.btn_send.isEnabled())
check("状态灯显示未配置", page.ai_state.text() == "未配置", page.ai_state.text())
check("输入框占位提示说明原因", "未配置" in page.nl_input.placeholderText(), page.nl_input.placeholderText())

store2 = ConfigStore(cfg_path)
store2.update_ai(base_url="http://10.0.0.1:8000/v1", model="my-model")
page.store = store2
page.apply_ai_state()
app.processEvents()
check("填好接口地址后恢复可用", page._ai_ready is True)
check("聊天区回到前台", page.chat_stack.currentWidget() is page.chat)
check("输入框恢复可输入", page.nl_input.isEnabled())
check("发送按钮恢复可点", page.btn_send.isEnabled())
check("空闲时状态灯隐藏（按钮已写「未启动」）",
      page.ai_state.text() == "" and not page.ai_state.isVisible(),
      repr(page.ai_state.text()))

print("[5] 会话头部按钮蓝色字 + 全屏收起左侧列表")
pg.tabs.setCurrentIndex(0)      # 上一段停在「文件」页，命令行页不可见会让可见性断言失真
win.tabs.addTab(pg, "会话")
win.tabs.setCurrentWidget(pg)
pg.show()                       # reparent 到标签页后要重新显示，否则 isVisible 全为假
app.processEvents()
for attr in ("btn_term_focus", "btn_ai_focus", "btn_clear", "btn_reconnect"):
    btn = getattr(pg, attr)
    check(f"{attr} 使用蓝色文字样式", btn.property("link") is True, btn.property("link"))
    check(f"{attr} 不再套灰色 flat 样式", btn.property("flat") in (None, False), btn.property("flat"))

link_rule = QSS[QSS.index('QPushButton[link="true"] {'):]
link_rule = link_rule[: link_rule.index("}")]
check("蓝色字样式取主题强调色", theme.current()["ACCENT"] in link_rule,
      link_rule.replace("\n", " "))

shot = pg.btn_clear.grab().toImage()
blue = 0
for y in range(shot.height()):
    for x in range(shot.width()):
        c = shot.pixelColor(x, y)
        if c.alpha() > 120 and c.blue() > 150 and c.blue() - c.red() > 50:
            blue += 1
check("清屏按钮渲染出蓝色文字像素", blue > 10, f"蓝色像素={blue}")

check("全屏前左侧列表是展开的", win.split.collapsed is False)
check("会话页本身可见（否则可见性断言会假通过）", pg.isVisible())
pg.toggle_focus("term")
app.processEvents()
check("终端全屏时左侧列表自动收起", win.split.collapsed is True)
check("终端全屏时菜单栏一起收起", win.menu_bar.width() == 0, win.menu_bar.width())
check("终端全屏只显示命令行区域", pg._ai_box.isVisible() is False)
pg.toggle_focus("ai")
app.processEvents()
check("从命令行全屏切到 AI 全屏时保持收起", win.split.collapsed is True)
check("AI 全屏只显示自然语言区域", pg._term_view.isVisible() is False)
pg.toggle_focus("ai")          # 再点一次同一按钮 = 还原
app.processEvents()
check("再次点击还原布局后左侧列表回来", win.split.collapsed is False)
check("还原后两个区域都可见", pg._term_view.isVisible() and pg._ai_box.isVisible())

win.split.collapse_sidebar()
app.processEvents()
pg.toggle_focus("term")
pg.toggle_focus("term")
app.processEvents()
check("本来就收起时，还原后不擅自展开", win.split.collapsed is True)
win.split.expand_sidebar()
app.processEvents()

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS}")
    os._exit(1)
print("ALL PASS")
os._exit(0)
