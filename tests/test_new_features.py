"""本次六个新功能的自检：主题 / 文件着色 / 收起输出 / 多模型 / 日志 / 赞助页。

运行：.venv\\Scripts\\python.exe -u tests\\test_new_features.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_features_"))
os.environ["MYSHELL_HOME"] = str(HOME)
LOG_HOME = Path(tempfile.mkdtemp(prefix="myshell_logs_"))
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication, QLabel, QTextEdit  # noqa: E402

from myaishell import oplog, theme  # noqa: E402
from myaishell.ansi import AnsiRenderer  # noqa: E402
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.dialogs import AISettingsDialog  # noqa: E402
from myaishell.file_colors import colorize_line, is_listing_command  # noqa: E402
from myaishell.log_view import CollapsibleLog  # noqa: E402
from myaishell.main_window import MainWindow  # noqa: E402
from myaishell.sponsor import SponsorDialog  # noqa: E402
from myaishell.theme import QSS  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f"  {extra}"))
    if not cond:
        FAILS.append(name)


def contrast_enough(a: str, b: str) -> bool:
    def lum(h):
        r, g, bb = int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)
        return (0.299 * r + 0.587 * g + 0.114 * bb)
    return abs(lum(a) - lum(b)) > 60


def test_themes(app: QApplication) -> None:
    print("[1] 三套主题")
    check("主题顺序", theme.THEME_ORDER == ("dark", "eye", "light"), str(theme.THEME_ORDER))
    for name in theme.THEME_ORDER:
        qss = theme.build_qss(name)
        check(f"{name} QSS 无未替换占位符", "$" not in qss and "{{" not in qss)
        check(f"{name} QSS 含终端背景", theme.PALETTES[name]["TERM_BG"] in qss)
    check("白色主题背景是白色", theme.PALETTES["light"]["BG"] == "#ffffff")
    eye = theme.PALETTES["eye"]["BG"]
    check("护眼主题底色偏绿", int(eye[3:5], 16) > int(eye[1:3], 16), eye)

    label = QLabel("x")
    label.setStyleSheet(f"color:{theme.TEXT}; background:#ffffff;")
    theme.apply_theme(app, "light")
    check("切换到白色主题", theme.current_name() == "light")
    check("已有控件内联文字色跟着变深",
          theme.PALETTES["light"]["TEXT"] in label.styleSheet(), label.styleSheet())
    check("白色主题文件色与终端底色对比足够",
          contrast_enough(theme.file_color("dir"), theme.PALETTES["light"]["TERM_BG"]))
    check("白色主题 ANSI 红是深红", theme.ansi_fg()[31] == "#c0392b", theme.ansi_fg()[31])
    theme.apply_theme(app, "eye")
    check("护眼主题文件色与终端底色对比足够",
          contrast_enough(theme.file_color("dir"), theme.PALETTES["eye"]["TERM_BG"]))
    theme.apply_theme(app, "dark")
    check("可切回默认深色", theme.current_name() == "dark")
    check("默认主题 QSS 常量仍可用", "QTextEdit#terminal" in QSS)

    # 历史输出：浅色主题下不能残留深色主题的白字
    history = QTextEdit()
    dark_fg = theme.PALETTES["dark"]["TERM_FG"]
    history.setHtml(f'<span style="color:{dark_fg};">已有输出</span>')
    theme.apply_theme(app, "light")
    frag = history.document().begin().begin().fragment()
    new_fg = frag.charFormat().foreground().color().name().lower()
    check("历史富文本随主题换成深色文字",
          new_fg == theme.PALETTES["light"]["TERM_FG"].lower(), new_fg)
    theme.apply_theme(app, "dark")
    frag = history.document().begin().begin().fragment()
    check("换回深色主题历史文字跟着回亮色",
          frag.charFormat().foreground().color().name().lower() == dark_fg.lower())
    history.close()


def test_file_colors() -> None:
    print("[2] 命令行文件名颜色区分")
    rows = [
        ("-rwxr-xr-x 1 root root 801 10月 2020 yum", "exec"),
        ("drwxr-xr-x 2 root root 4096 11月 6 2016 mysql-data", "dir"),
        ("lrwxrwxrwx 1 root root 7 6月 7 2022 zsocoln -> seelin", "link"),
        ("-rw-r--r-- 1 root root 1000456 2月 17:57 mysql-8.0.36.tar.xz", "archive"),
    ]
    for line, kind in rows:
        theme.apply_theme(QApplication.instance(), "dark")
        html = colorize_line(line)
        check(f"长格式识别 {kind}", "color:" in html, html[:100])
        check(f"{kind} 用当前主题色", theme.file_color(kind) in html, html[:100])
    check("总用量行不着色", "color:" not in colorize_line("总用量 603592"))
    check("普通输出不误着色", "color:" not in colorize_line("hello   world", False))
    check("列目录命令识别", is_listing_command("ls -l /xxdata") and is_listing_command("ll"))
    check("非列目录命令不识别", not is_listing_command("cat a.txt"))
    # 新 7 类规则：只有目录(/结尾)、压缩包、可执行名等着色；普通文件(.png/.py)白色。
    short = colorize_line("a.tar.xz  admin/  start.sh", True)
    check("短格式多列按类型着色", short.count("color:") >= 3, short[:160])
    check("短格式普通文件(.png/.py)不着类型色",
          colorize_line("b.png  c.py", True).count("color:") == 0,
          colorize_line("b.png  c.py", True)[:160])

    renderer = AnsiRenderer()
    renderer.listing_hint = True
    check("渲染器在无 ANSI 时补色", "color:" in renderer.html(rows[0][0] + "\n"))
    check("有 ANSI 颜色时不重复补色",
          renderer.html("\x1b[32mhello\x1b[0m\n").count("color:") == 1)
    for name in ("eye", "light"):
        theme.apply_theme(QApplication.instance(), name)
        check(f"{name} 主题下目录色已适配",
              theme.file_color("dir") in colorize_line(rows[1][0]))
    theme.apply_theme(QApplication.instance(), "dark")


def make_page() -> SessionPage:
    store = ConfigStore(HOME / "page.json")
    page = SessionPage({"id": "p1", "name": "测试机", "host": "10.0.50.31", "port": 22,
                        "username": "root", "password": "x", "remember": False}, store)
    return page


def test_collapse(app: QApplication) -> None:
    print("[3] 收起 / 展开输出")
    from PySide6.QtWidgets import QTextEdit
    view = QTextEdit()
    log = CollapsibleLog(view)
    log.append("<span>命令一</span><br/>", True)
    log.append("<span>一大堆输出</span><br/>", False)
    check("初始显示完整内容", "命令一" in view.toPlainText() and "一大堆输出" in view.toPlainText())
    log.set_collapsed(True)
    check("收起后只剩命令", "命令一" in view.toPlainText() and "一大堆输出" not in view.toPlainText(),
          view.toPlainText())
    log.append("<span>命令二</span><br/>", True)
    check("收起期间新命令仍可见", "命令二" in view.toPlainText(), view.toPlainText())
    log.set_collapsed(False)
    check("展开后历史输出还在",
          all(x in view.toPlainText() for x in ("命令一", "一大堆输出", "命令二")), view.toPlainText())
    log.clear()
    check("清屏同时清两份文档", view.toPlainText().strip() == "")

    page = make_page()
    page.append_cmd("ls -l /xxdata")
    page.append_output("-rwxr-xr-x 1 root root 801 10月 2020 yum\n")
    page._chat_line("user", "看看 xxdata")
    page._chat_line("assistant", "已经看完了")
    check("终端默认有输出", "yum" in page.out.toPlainText())
    page._toggle_term_output()
    check("终端按钮变「展开输出」", page.btn_term_collapse.text() == "展开输出")
    check("终端收起后只留命令", "ls -l /xxdata" in page.out.toPlainText()
          and "yum" not in page.out.toPlainText(), page.out.toPlainText())
    page._toggle_chat_output()
    check("AI 按钮变「展开输出」", page.btn_ai_collapse.text() == "展开输出")
    check("聊天收起后只留我的指令", "看看 xxdata" in page.chat.toPlainText()
          and "已经看完了" not in page.chat.toPlainText(), page.chat.toPlainText())
    page._toggle_term_output()
    page._toggle_chat_output()
    check("再点一次都恢复", "yum" in page.out.toPlainText()
          and "已经看完了" in page.chat.toPlainText())
    check("恢复后按钮文字复位", page.btn_term_collapse.text() == "收起输出"
          and page.btn_ai_collapse.text() == "收起输出")
    page.close()


def test_profiles(app: QApplication) -> None:
    print("[4] 多套 AI 大模型")
    store = ConfigStore(HOME / "ai.json")
    check("全新配置有一套默认模型", len(store.ai_profiles()) == 1)
    store.replace_ai_profiles([
        {"name": "千问", "base_url": "http://q/v1", "api_key": "sk-q", "model": "qwen"},
        {"name": "DeepSeek", "base_url": "http://d/v1", "api_key": "sk-d",
         "model": "deepseek-chat"},
    ])
    ps = store.ai_profiles()
    check("保存两套模型", len(ps) == 2 and ps[1]["name"] == "DeepSeek", str(ps))
    check("默认用第一套", store.ai["model"] == "qwen", store.ai["model"])
    store.set_active_ai(ps[1]["id"])
    check("切换到 DeepSeek", store.ai["model"] == "deepseek-chat")
    check("重载后仍是 DeepSeek", ConfigStore(store.path).ai["name"] == "DeepSeek")

    dlg = AISettingsDialog(None, store.ai, store.ai_profiles(), store.active_ai_id())
    check("设置框列出两套", dlg.list.count() == 2, str(dlg.list.count()))
    dlg._add_profile()
    check("新增模型", dlg.list.count() == 3 and len(dlg.all_profiles()) == 3)
    dlg.name_edit.setText("本地模型")
    dlg.model_edit.setText("local-7b")
    check("编辑当前模型生效", dlg.all_profiles()[-1]["model"] == "local-7b")
    dlg._del_profile()
    check("删除模型", dlg.list.count() == 2)
    dlg.list.setCurrentRow(0)
    check("切回第一套时表单同步", dlg.model_edit.text() == "qwen", dlg.model_edit.text())
    dlg.close()

    page = make_page()
    page.store.replace_ai_profiles([
        {"name": "千问", "base_url": "http://q/v1", "api_key": "k", "model": "qwen"},
        {"name": "DeepSeek", "base_url": "http://d/v1", "api_key": "k", "model": "ds"},
    ])
    page.refresh_ai_profiles()
    check("自然语言区下拉有两项", page.ai_model_combo.count() == 2,
          str(page.ai_model_combo.count()))
    combo = page.ai_model_combo
    index = combo.findData(page.store.ai_profiles()[1]["id"])
    combo.setCurrentIndex(index)
    check("下拉切换后 store.ai 跟着变", page.store.ai["model"] == "ds", page.store.ai["model"])
    check("切换后自然语言区仍可用", page.ai_configured())
    page.close()


def test_logging() -> None:
    print("[5] 按 IP 写操作日志")
    oplog.log_dir = lambda: LOG_HOME
    page = make_page()
    page.append_cmd("ls -l /tmp")
    page._log("命令", "结果", "exit=0", "成功")
    path = oplog.log_path("10.0.50.31")
    check("按 IP 生成日志文件", path.exists() and path.name == "10.0.50.31.log", str(path))
    text = path.read_text(encoding="utf-8")
    check("命令执行写进日志", "命令 | 执行 | ls -l /tmp" in text, text[-200:])
    check("结果写进日志", "exit=0" in text and "成功" in text)
    text_lower = text.lower()
    check("日志里没有明文密码", "bk100!!!" not in text_lower and "password=x" not in text_lower)
    page.close()

    win = MainWindow()
    win.set_ui_theme("eye")
    check("切换风格写入配置", win.store.ui_theme == "eye")
    check("切换风格写进本地日志", (LOG_HOME / "local.log").exists())
    win.set_ui_theme("dark", from_config=False)
    check("可切回默认风格", theme.current_name() == "dark")
    win.close()


def test_sponsor() -> None:
    print("[6] 赞助页与菜单")
    check("微信赞赏码已入资源目录", (theme.asset_dir() / "sponsor-wechat.jpg").exists())
    check("支付宝赞赏码已入资源目录", (theme.asset_dir() / "sponsor-alipay.jpg").exists())
    win = MainWindow()
    help_items = [a.text() for a in win.menus["帮助"].actions()]
    check("默认不显示赞助入口（showDonate=0）", "赞助" not in help_items, str(help_items))
    win.store.data["showDonate"] = 1
    win._sync_sponsor_action()
    help_items = [a.text() for a in win.menus["帮助"].actions()]
    check("showDonate=1 时显示赞助入口", "赞助" in help_items, str(help_items))
    win.store.data["showDonate"] = 0
    win._sync_sponsor_action()
    help_items = [a.text() for a in win.menus["帮助"].actions()]
    check("改回 0 后赞助入口消失", "赞助" not in help_items, str(help_items))
    file_items = [a.text() for a in win.menus["文件"].actions()]
    tool_items = [a.text() for a in win.menus["工具"].actions()]
    check("文件菜单有打开日志目录", "打开日志目录" in file_items, str(file_items))
    check("工具菜单不再有打开日志目录", "打开日志目录" not in tool_items, str(tool_items))
    style_menu = next((a.menu() for a in win.menus["视图"].actions() if a.text() == "风格设置"), None)
    check("视图菜单有风格设置", style_menu is not None)
    tool_style = next((a.menu() for a in win.menus["工具"].actions() if a.text() == "风格设置"), None)
    check("工具菜单也有风格设置", tool_style is not None)
    if style_menu:
        check("风格设置三项", [a.text() for a in style_menu.actions()] ==
              [theme.THEME_LABELS[k] for k in theme.THEME_ORDER])
    if tool_style:
        check("两处入口共用同一批动作（勾选状态同步）",
              [id(a) for a in tool_style.actions()] == [id(a) for a in style_menu.actions()])
        tool_style.actions()[1].trigger()
        check("从工具菜单切换风格生效", theme.current_name() == "eye", theme.current_name())
        win.set_ui_theme("dark", from_config=False)
    dlg = SponsorDialog(win)
    check("赞助页标题", dlg.windowTitle() == "MyAIShell 赞助页")
    dlg.close()
    win.close()


def test_legacy_migration() -> None:
    print("[7] 旧版配置（v2 / 单个 ai）自动迁移")
    legacy = HOME / "legacy.json"
    legacy.write_text(json.dumps({
        "version": 2,
        "ai": {
            "base_url": "http://10.0.50.130:8130/v1",
            "api_key": "sk-legacy-token",
            "model": "qwen3.8-27b",
            "max_rounds": 30,
            "timeout": 90,
            "auto_readonly": False,
        },
        "groups": ["机房"],
        "servers": [
            {"id": "s1", "name": "老机器", "group": "机房", "host": "10.0.50.31",
             "port": 22, "username": "root", "password": "p", "remember": True},
        ],
        "hosts": {"10.0.50.31": {"system": "windows", "port": 3389, "rdp_port": 3389}},
    }, ensure_ascii=False), encoding="utf-8")
    store = ConfigStore(legacy)
    check("版本号升到 3", store.data.get("version") == 3, str(store.data.get("version")))
    check("服务器条目不丢", len(store.data.get("servers") or []) == 1)
    check("模型列表生成一套", len(store.ai_profiles()) == 1, str(len(store.ai_profiles())))
    p = store.ai_profiles()[0]
    check("旧接口地址保留", p["base_url"] == "http://10.0.50.130:8130/v1", p["base_url"])
    check("旧 API Key 保留", p["api_key"] == "sk-legacy-token")
    check("旧轮次 / 超时保留", p["max_rounds"] == 30 and p["timeout"] == 90)
    check("旧免确认开关保留", p["auto_readonly"] is False)
    check("旧模型设为当前选中", store.active_ai_id() == p["id"])
    check("ai 镜像与选中模型一致", store.ai["model"] == p["model"])
    check("默认风格回落深色", store.ui_theme == "dark", store.ui_theme)
    check("系统类型记忆不丢", (store.data.get("hosts") or {}).get("10.0.50.31", {}).get("system") == "windows")

    # 真实打包目录里的配置（可能是 v2）也必须能直接加载
    real = ROOT / "dist" / "config" / "servers.json"
    if real.exists():
        before = json.loads(real.read_text(encoding="utf-8"))
        real_store = ConfigStore(real)
        check("真实配置加载后服务器数量不变",
              len(real_store.data.get("servers") or []) == len(before.get("servers") or []))
        check("真实配置迁移出模型列表", len(real_store.ai_profiles()) >= 1)


def main() -> int:
    app = QApplication([])
    app.setStyleSheet(QSS)
    test_themes(app)
    test_file_colors()
    test_collapse(app)
    test_profiles(app)
    test_logging()
    test_sponsor()
    test_legacy_migration()
    theme.apply_theme(app, "dark")
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("全部通过（0 失败）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
