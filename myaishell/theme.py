"""界面主题 / 设计 token：暗色优先，另有亮色与护眼两套。

设计约束（见 docs/设计规范.md）：

* 中性灰为主，只有一个强调色（蓝）；语义色只用于状态。
* 背景不用纯黑，暗色落在 #1a1b1e ~ #202225 区间。
* 圆角 6 / 8px，边框 1px 低对比，不用大面积渐变与阴影。
* 界面字体 Segoe UI / 微软雅黑，终端与命令用等宽字体；字号只有 12/13/14/16。
* 信息密度靠间距分组 + 字号层级 + 分隔线，不靠大留白。

``PALETTES`` 每套只给十来个基础色，其余控件色由 ``_derive()`` 推导，
三套主题共用一份 QSS 模板。模块级常量 ``ACCENT`` / ``MUTED`` 等保留给
``from .theme import ACCENT`` 的老代码，是 ``_ThemeColor``（str 子类），
放进 f-string 时按当前主题取值；已建好的控件由 ``apply_theme()`` 换色。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from string import Template

DARK = "dark"
EYE = "eye"
LIGHT = "light"
THEME_LABELS = {
    DARK: "暗色（默认）",
    EYE: "护眼（低对比）",
    LIGHT: "亮色",
}
THEME_ORDER = (DARK, EYE, LIGHT)

# ---------------------------------------------------------------- 基础色
_BASE = {
    DARK: {
        "BG": "#1a1b1e", "PANEL": "#202225", "PANEL_ALT": "#1c1e21",
        "TEXT": "#e6e8eb", "MUTED": "#8b9098", "ACCENT": "#4c8dff",
        # FinalShell 风格的蓝灰终端底色：不再是纯黑，长屏注视更柔和，ANSI 色也更立体
        "TERM_BG": "#16222b", "TERM_FG": "#d6e6e3", "PROMPT": "#7fd1c4",
        "CODE_BG": "#141619", "CODE_FG": "#e6c07b",
    },
    EYE: {
        "BG": "#eef2e9", "PANEL": "#f5f8f1", "PANEL_ALT": "#fafcf7",
        "TEXT": "#29322c", "MUTED": "#6b776e", "ACCENT": "#2f6fd0",
        "TERM_BG": "#f7faf4", "TERM_FG": "#2b332d", "PROMPT": "#2563a8",
        "CODE_BG": "#eef3ea", "CODE_FG": "#8a5a12",
    },
    LIGHT: {
        "BG": "#ffffff", "PANEL": "#f7f8fa", "PANEL_ALT": "#fbfcfd",
        "TEXT": "#1f2328", "MUTED": "#697586", "ACCENT": "#2563eb",
        "TERM_BG": "#fbfcfd", "TERM_FG": "#24292f", "PROMPT": "#1b6d88",
        "CODE_BG": "#f2f4f7", "CODE_FG": "#8a4b12",
    },
}

# 文件类型着色：暗色用亮色，浅色用压暗的柔和色，白底不刺眼
_FILE_PALETTES = {
    DARK: {
        "dir": "#79a9ff", "exec": "#68c98d", "archive": "#e06b5c",
        "link": "#5bc4cf", "media": "#b79ae8", "image": "#bb8ee0",
        "doc": "#d9b26a", "code": "#95c97a", "device": "#e8c060",
        "other": "#8b9098",
    },
    EYE: {
        "dir": "#2f6fa8", "exec": "#2e7d4f", "archive": "#c0402f",
        "link": "#18747c", "media": "#6f4a9c", "image": "#7c4a95",
        "doc": "#8a6417", "code": "#3d7136", "device": "#9a7415",
        "other": "#6b776e",
    },
    LIGHT: {
        "dir": "#1f5fa8", "exec": "#1e7a3c", "archive": "#c62f28",
        "link": "#13737f", "media": "#7042a0", "image": "#7a459c",
        "doc": "#8a5a10", "code": "#2f6f2f", "device": "#9a7415",
        "other": "#697586",
    },
}

# ANSI 前景色：浅色主题整体压暗，否则亮黄/亮绿在白底上看不清
_ANSI_LIGHT = {
    30: "#4b5563", 31: "#c0392b", 32: "#237a3b", 33: "#8a6410",
    34: "#1f5fa8", 35: "#7a3fa0", 36: "#13737f", 37: "#3c4652",
    90: "#697586", 91: "#d0453a", 92: "#2f8a48", 93: "#9a7415",
    94: "#3776bd", 95: "#8b52b0", 96: "#1c8b96", 97: "#1b2430",
}
_ANSI_DARK = {
    30: "#555b63", 31: "#e5706a", 32: "#68c98d", 33: "#d9b26a",
    34: "#79a9ff", 35: "#b79ae8", 36: "#5bc4cf", 37: "#d7dbe0",
    90: "#767d87", 91: "#f08a84", 92: "#95c97a", 93: "#e8cb8a",
    94: "#9dc2ff", 95: "#cfb6f2", 96: "#79d8e0", 97: "#ffffff",
}

_HEX_RE = re.compile(r"#[0-9a-fA-F]{6}")


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _hex(rgb) -> str:
    return "#" + "".join(f"{max(0, min(255, int(v))):02x}" for v in rgb)


def _mix(a: str, b: str, t: float) -> str:
    x, y = _rgb(a), _rgb(b)
    return _hex(x[i] + (y[i] - x[i]) * t for i in range(3))


def _is_dark(color: str) -> bool:
    r, g, b = _rgb(color)
    return (r * 299 + g * 587 + b * 114) / 1000 < 128


def _derive(base: dict) -> dict:
    """从基础色推一整套控件色；暗色向白推，亮色向黑推。"""
    p = dict(base)
    dark = _is_dark(p["BG"])
    white, black = "#ffffff", "#000000"
    target = white if dark else black

    def shade(color: str, t: float) -> str:
        return _mix(color, target, t)

    def toward(color: str, other: str, t: float) -> str:
        return _mix(color, other, t)

    p["TITLE_TEXT"] = p["TEXT"]
    p["ACCENT_TEXT"] = white
    p["ACCENT_HOVER"] = shade(p["ACCENT"], 0.16) if dark else _mix(p["ACCENT"], black, 0.12)
    p["ACCENT_SOFT"] = toward(p["BG"], p["ACCENT"], 0.16 if dark else 0.09)
    p["ACCENT_BORDER"] = toward(p["BG"], p["ACCENT"], 0.55 if dark else 0.40)

    p["SURFACE"] = shade(p["PANEL"], 0.045)
    p["SURFACE_ALT"] = shade(p["PANEL"], 0.015)
    p["TOOLBAR_BG"] = p["PANEL"]
    p["STATUSBAR_BG"] = shade(p["BG"], 0.025)
    p["NAV_BG"] = p["PANEL_ALT"]
    p["NAV_HOVER"] = shade(p["PANEL_ALT"], 0.055)
    p["NAV_SEL"] = toward(p["PANEL_ALT"], p["ACCENT"], 0.12 if dark else 0.08)

    p["BORDER"] = shade(p["BG"], 0.115) if dark else _mix(p["BG"], black, 0.105)
    p["BORDER_HOVER"] = shade(p["BG"], 0.20) if dark else _mix(p["BG"], black, 0.19)
    p["HOVER_BG"] = shade(p["BG"], 0.065)
    p["PRESSED_BG"] = shade(p["BG"], 0.035)
    p["BTN"] = shade(p["BG"], 0.075)
    p["BTN_HOVER"] = shade(p["BG"], 0.115)
    p["BTN_PRESSED"] = shade(p["BG"], 0.04)
    p["BTN_DISABLED_BG"] = shade(p["BG"], 0.045)
    p["DISABLED_TEXT"] = p["MUTED"] if dark else _mix(p["TEXT"], p["BG"], 0.58)
    p["DISABLED_BORDER"] = shade(p["BG"], 0.085)
    p["SEL"] = toward(p["BG"], p["ACCENT"], 0.36 if dark else 0.18)
    p["SEL_TEXT"] = p["TEXT"]
    p["TAB_SELECTED_TEXT"] = p["TEXT"]
    p["SPLIT"] = shade(p["BG"], 0.05)
    p["SPLIT_BORDER"] = p["BORDER"]
    p["SPLIT_HOVER"] = shade(p["BG"], 0.12)
    p["SCROLL"] = shade(p["BG"], 0.22)
    p["SCROLL_HOVER"] = shade(p["BG"], 0.32)
    p["CARD_BG"] = p["PANEL"]
    p["CARD_ALT_BG"] = shade(p["BG"], 0.03 if dark else 0.018)
    p["NOTICE_BG"] = shade(p["BG"], 0.04)
    p["BLOCKED_BG"] = shade(p["BG"], 0.025)
    p["INTER_BAR_BG"] = toward(p["BG"], p["ACCENT"], 0.10)
    p["INTER_BAR_BORDER"] = toward(p["BG"], p["ACCENT"], 0.30)
    p["TERM_BORDER"] = shade(p["TERM_BG"], 0.13) if dark else _mix(p["TERM_BG"], black, 0.10)
    p["TERM_DISABLED_BG"] = shade(p["TERM_BG"], 0.04)
    p["TERM_DISABLED_TEXT"] = p["MUTED"]

    p["OK"] = "#3fb27f" if dark else "#1a7f52"
    p["WARN"] = "#d9a441" if dark else "#9a6a08"
    p["DANGER"] = "#e5534b" if dark else "#c62f28"
    p["DANGER_BG"] = toward(p["BG"], "#e5534b", 0.16 if dark else 0.09)
    p["DANGER_BORDER"] = toward(p["BG"], "#e5534b", 0.55 if dark else 0.45)
    p["DANGER_SOFT"] = "#3a2224" if dark else "#fdeceb"
    p["DANGER_HOVER"] = toward(p["DANGER_BG"], "#e5534b", 0.18)
    p["DANGER_TEXT"] = "#ffd9d6" if dark else "#9c2d25"
    p["OK_SOFT"] = "#1d332b" if dark else "#e5f4ec"
    p["WARN_SOFT"] = "#35301f" if dark else "#fbf3df"
    p["DONE_BG"] = "#20362d" if dark else "#e2f1e7"
    p["DONE_BORDER"] = "#35604b" if dark else "#a9d3b7"
    p["DONE_TEXT"] = "#8fd8b1" if dark else "#1e6b41"

    p["RISK_LOW_BG"] = shade(p["BG"], 0.10)
    p["RISK_LOW_TEXT"] = p["MUTED"]
    p["RISK_MID_BG"] = p["WARN_SOFT"]
    p["RISK_MID_TEXT"] = p["WARN"]
    p["RISK_HIGH_BG"] = p["DANGER_SOFT"]
    p["RISK_HIGH_TEXT"] = p["DANGER"]

    p["LINK_HOVER_BG"] = p["HOVER_BG"]
    p["LINK_HOVER_TEXT"] = p["ACCENT_HOVER"]
    p["LINK_PRESSED_BG"] = p["PRESSED_BG"]
    p["LINK_DISABLED"] = p["DISABLED_TEXT"]
    p["PROMPT_TEXT"] = p["PROMPT"]
    p["CHAT_TEXT"] = p["TEXT"]
    p["ASSISTANT_TEXT"] = p["TEXT"]
    return p


PALETTES = {name: _derive(base) for name, base in _BASE.items()}
for _name in THEME_ORDER:
    PALETTES[_name]["FILE"] = dict(_FILE_PALETTES[_name])
    PALETTES[_name]["ANSI"] = dict(_ANSI_LIGHT if _name in (EYE, LIGHT) else _ANSI_DARK)

_current = DARK


class _ThemeColor(str):
    """str 子类：放进 f-string 时按当前主题取值。"""

    def __new__(cls, key: str):
        obj = str.__new__(cls, PALETTES[DARK][key])
        obj.key = key
        return obj

    def __format__(self, spec: str) -> str:
        return format(str(self.value()), spec)

    def __str__(self) -> str:
        return self.value()

    def __add__(self, other):
        return str(self) + other

    def __radd__(self, other):
        return other + str(self)

    def value(self) -> str:
        return str(PALETTES[_current].get(self.key, "#000000"))


# 向后兼容的模块级常量
BG = _ThemeColor("BG")
PANEL = _ThemeColor("PANEL")
PANEL_ALT = _ThemeColor("PANEL_ALT")
BORDER = _ThemeColor("BORDER")
TEXT = _ThemeColor("TEXT")
MUTED = _ThemeColor("MUTED")
ACCENT = _ThemeColor("ACCENT")
TERM_BG = _ThemeColor("TERM_BG")
TERM_FG = _ThemeColor("TERM_FG")
OK = _ThemeColor("OK")
WARN = _ThemeColor("WARN")
DANGER = _ThemeColor("DANGER")


def asset_dir() -> Path:
    """资源目录：打包后取 PyInstaller 解包目录，源码运行取项目根。"""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "assets"


def _asset_url(name: str) -> str:
    return (asset_dir() / name).as_posix()


CHECK_ICON = _asset_url("check.png")
CLOSE_ICON = _asset_url("close.png")
CLOSE_ICON_HOVER = _asset_url("close-hover.png")


def current_name() -> str:
    return _current


def current() -> dict:
    return PALETTES[_current]


def normalize(name) -> str:
    key = str(name or "").strip().lower()
    if key in THEME_LABELS:
        return key
    for k, label in THEME_LABELS.items():
        if key == label or key in label:
            return k
    # 兼容旧配置里写过的中文标签
    legacy = {"默认（黑色背景）": DARK, "护眼模式（淡绿背景）": EYE,
              "白色背景": LIGHT, "护眼（低对比）": EYE, "亮色": LIGHT}
    return legacy.get(str(name or "").strip(), DARK)


def theme_label(name: str | None = None) -> str:
    return THEME_LABELS[normalize(name or _current)]


def file_colors() -> dict:
    return dict(PALETTES[_current]["FILE"])


def file_color(kind: str) -> str:
    colors = file_colors()
    return colors.get(kind) or PALETTES[_current]["TERM_FG"]


def ansi_fg() -> dict:
    return dict(PALETTES[_current]["ANSI"])


# ---------------------------------------------------------------- QSS
# 圆角只有 6 / 8 两档；1px 低对比边框；无渐变、无大阴影。
# 字号只出现 12 / 13 / 14 / 16 四档。
QSS_TEMPLATE = """
* {
    font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
    font-size: 13px;
}
QWidget { background-color: $BG; color: $TEXT; }
QMainWindow, QDialog { background-color: $BG; }
QLabel { background: transparent; }
QLabel[role="hint"], QLabel#shortcutHint { color: $MUTED; font-size: 12px; }
QLabel[role="title"] { color: $TITLE_TEXT; font-size: 14px; font-weight: 600; }
QLabel[role="pageTitle"] { color: $TITLE_TEXT; font-size: 16px; font-weight: 600; }
QLabel[role="section"] { color: $MUTED; font-size: 12px; font-weight: 600; }

/* ---------- 四区骨架 ---------- */
QWidget#topToolbar {
    background: $TOOLBAR_BG;
    border-bottom: 1px solid $BORDER;
}
QWidget#leftNav { background: $NAV_BG; border-right: 1px solid $BORDER; }
QWidget#statusStrip { background: $STATUSBAR_BG; border-top: 1px solid $BORDER; }
QStatusBar {
    background: $STATUSBAR_BG;
    color: $MUTED;
    border-top: 1px solid $BORDER;
    font-size: 12px;
    min-height: 26px;
    max-height: 26px;
}
QStatusBar::item { border: none; }
QStatusBar QLabel { color: $MUTED; font-size: 12px; background: transparent; }
QFrame[role="vsep"] { background: $BORDER; max-width: 1px; border: none; }
QFrame[role="hsep"] { background: $BORDER; max-height: 1px; border: none; }

QWidget#sessionBar {
    background: $SURFACE_ALT;
    border-bottom: 1px solid $BORDER;
}
QWidget#sessionBar QLabel { background: transparent; font-size: 12px; color: $MUTED; }
QWidget#sessionBar QLabel#sessionHost { color: $TEXT; font-weight: 600; }
QWidget#sessionBar QLabel#sessionState { color: $OK; }

QSplitter::handle { background: $BORDER; }
QSplitter::handle:horizontal { width: 4px; }
QSplitter::handle:vertical { height: 4px; }
QSplitter::handle:hover { background: $ACCENT_BORDER; }
QSplitter::handle:pressed { background: $ACCENT; }
QSplitter#mainsplit::handle:horizontal {
    width: 6px;
    background: $SPLIT;
    border-left: 1px solid $SPLIT_BORDER;
    border-right: 1px solid $SPLIT_BORDER;
}
QSplitter#vsplit::handle:vertical {
    height: 6px;
    background: $SPLIT;
    border-top: 1px solid $SPLIT_BORDER;
    border-bottom: 1px solid $SPLIT_BORDER;
}
QWidget#interBar {
    background: $INTER_BAR_BG;
    border: 1px solid $INTER_BAR_BORDER;
    border-radius: 6px;
}
QWidget#interBar QLabel { background: transparent; }

/* ---------- 卡片 ---------- */
QFrame#card, QFrame#commandCard, QFrame#rdpCard, QFrame#rdpLog,
QFrame#sponsorCard, QFrame#emptyCard, QFrame#helpCard {
    background: $CARD_BG;
    border: 1px solid $BORDER;
    border-radius: 6px;
}
QFrame#card QLabel, QFrame#commandCard QLabel, QFrame#rdpCard QLabel,
QFrame#rdpLog QLabel, QFrame#sponsorCard QLabel, QFrame#emptyCard QLabel {
    background: transparent;
}
QFrame#dangerBar {
    background: $DANGER_SOFT;
    border: 1px solid $DANGER_BORDER;
    border-radius: 6px;
}
QFrame#dangerBar QLabel { background: transparent; color: $DANGER_TEXT; }
QDialog#dangerDialog { border: 1px solid $DANGER_BORDER; }
QWidget#aiBlocked { background: $BLOCKED_BG; border: 1px solid $BORDER; border-radius: 6px; }

QLabel[risk="low"] {
    background: $RISK_LOW_BG; color: $RISK_LOW_TEXT;
    border: 1px solid $BORDER; border-radius: 6px; padding: 2px 8px; font-size: 12px;
}
QLabel[risk="mid"] {
    background: $RISK_MID_BG; color: $RISK_MID_TEXT;
    border: 1px solid $WARN; border-radius: 6px; padding: 2px 8px; font-size: 12px;
}
QLabel[risk="high"] {
    background: $RISK_HIGH_BG; color: $RISK_HIGH_TEXT;
    border: 1px solid $DANGER; border-radius: 6px; padding: 2px 8px; font-size: 12px;
}

/* ---------- 列表 / 导航 ---------- */
QTreeWidget, QListWidget, QTableWidget, QTreeView {
    background: $NAV_BG;
    border: 1px solid $BORDER;
    border-radius: 6px;
    outline: none;
    alternate-background-color: $SURFACE_ALT;
}
QTreeWidget::item, QListWidget::item {
    height: 28px;
    padding-left: 4px;
    border-left: 3px solid transparent;
    border-radius: 0px;
}
QTreeWidget::item:hover, QListWidget::item:hover { background: $NAV_HOVER; }
QTreeWidget::item:selected, QListWidget::item:selected, QTableWidget::item:selected {
    background: $NAV_SEL;
    color: $TEXT;
    border-left: 3px solid $ACCENT;
}
QTreeWidget::item:selected:!active { background: $NAV_SEL; color: $TEXT; }
QHeaderView::section {
    background: $TOOLBAR_BG;
    color: $MUTED;
    font-size: 12px;
    border: none;
    border-right: 1px solid $BORDER;
    border-bottom: 1px solid $BORDER;
    padding: 5px 6px;
}

/* ---------- 输入 ---------- */
QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QComboBox {
    background: $SURFACE;
    border: 1px solid $BORDER;
    border-radius: 6px;
    padding: 5px 8px;
    selection-background-color: $SEL;
    min-height: 20px;
}
QLineEdit:hover, QTextEdit:hover, QPlainTextEdit:hover, QComboBox:hover { border-color: $BORDER_HOVER; }
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QComboBox:focus {
    border: 1px solid $ACCENT;
}
QComboBox QAbstractItemView {
    background: $PANEL;
    border: 1px solid $BORDER;
    selection-background-color: $SEL;
    border-radius: 6px;
}
/* 顶部工具栏常驻的自然语言入口：8px 圆角，聚焦时强调色描边 */
QLineEdit#nlInput {
    background: $SURFACE;
    border: 1px solid $ACCENT_BORDER;
    border-radius: 8px;
    padding: 5px 10px 5px 30px;
    min-height: 22px;
}
QLineEdit#nlInput:focus { border: 1px solid $ACCENT; background: $ACCENT_SOFT; }
QLabel#nlIcon { color: $ACCENT; font-size: 14px; background: transparent; }

/* ---------- 按钮 ---------- */
QPushButton {
    background: $BTN;
    border: 1px solid $BORDER;
    border-radius: 6px;
    padding: 5px 12px;
    min-height: 20px;
    color: $TEXT;
}
QPushButton:hover { background: $BTN_HOVER; border-color: $BORDER_HOVER; }
QPushButton:pressed { background: $BTN_PRESSED; }
QPushButton:disabled { color: $DISABLED_TEXT; background: $BTN_DISABLED_BG; border-color: $DISABLED_BORDER; }
QPushButton[accent="true"] {
    background: $ACCENT;
    border: 1px solid $ACCENT;
    color: $ACCENT_TEXT;
    font-weight: 600;
}
QPushButton[accent="true"]:hover { background: $ACCENT_HOVER; border-color: $ACCENT_HOVER; }
QPushButton[accent="true"]:disabled {
    background: $BTN_DISABLED_BG; border: 1px solid $DISABLED_BORDER; color: $DISABLED_TEXT;
}
/* 批量执行：和普通按钮同一套外观，右侧留出下拉箭头的位置 */
QToolButton#batchButton {
    background: $BTN;
    border: 1px solid $BORDER;
    border-radius: 6px;
    padding: 5px 10px;
    color: $TEXT;
}
QToolButton#batchButton:hover { background: $BTN_HOVER; border-color: $BORDER_HOVER; }
QToolButton#batchButton:pressed { background: $BTN_PRESSED; }
QToolButton#batchButton:disabled {
    color: $DISABLED_TEXT; background: $BTN_DISABLED_BG; border-color: $DISABLED_BORDER;
}
QToolButton#batchButton::menu-button {
    border: none; border-left: 1px solid $BORDER; width: 18px;
}
QPushButton[danger="true"] {
    background: $DANGER_BG; border: 1px solid $DANGER_BORDER; color: $DANGER_TEXT;
}
QPushButton[danger="true"]:hover { background: $DANGER_HOVER; }
QPushButton[danger="true"]:disabled {
    background: $BTN_DISABLED_BG; border: 1px solid $DISABLED_BORDER; color: $DISABLED_TEXT;
}
QPushButton[done="true"], QPushButton[done="true"]:disabled {
    background: $DONE_BG; border: 1px solid $DONE_BORDER; color: $DONE_TEXT;
}
QPushButton[flat="true"] {
    background: transparent; border: 1px solid transparent;
    padding: 4px 8px; color: $MUTED;
}
QPushButton[flat="true"]:hover { background: $HOVER_BG; color: $TEXT; }
QPushButton[link="true"] {
    background: transparent; border: 1px solid transparent;
    padding: 4px 8px; color: $ACCENT; min-height: 20px;
}
QPushButton[link="true"]:hover { background: $LINK_HOVER_BG; color: $LINK_HOVER_TEXT; }
QPushButton[link="true"]:pressed { background: $LINK_PRESSED_BG; color: $ACCENT; }
QPushButton[link="true"]:disabled { background: transparent; color: $LINK_DISABLED; }
QPushButton[dim="true"], QPushButton[dim="true"]:disabled {
    background: $BTN_DISABLED_BG; border: 1px solid $DISABLED_BORDER; color: $DISABLED_TEXT;
}
QToolButton#toolBtn {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    min-width: 28px; max-width: 28px;
    min-height: 28px; max-height: 28px;
    padding: 0px;
    color: $MUTED;
}
QToolButton#toolBtn:hover { background: $HOVER_BG; color: $TEXT; border-color: $BORDER; }
QToolButton#toolBtn:pressed { background: $PRESSED_BG; }

/* 全屏时从顶边滑出的「退出全屏」按钮：只圆下面两角，像贴边拉下来的把手 */
QPushButton#fullscreenExit {
    background: $ACCENT;
    border: 1px solid $ACCENT;
    border-top: none;
    border-radius: 0px 0px 8px 8px;
    color: $ACCENT_TEXT;
    font-weight: 600;
    padding: 0px;
}
QPushButton#fullscreenExit:hover { background: $ACCENT_HOVER; border-color: $ACCENT_HOVER; }
QPushButton#fullscreenExit:pressed { background: $ACCENT_HOVER; }

/* ---------- 标签页：当前页底部 2px 强调线 ---------- */
QTabWidget::pane { border: none; top: 0px; }
QTabWidget::tab-bar { left: 0px; }
QTabBar::tab {
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    padding: 0px 12px;
    min-height: 32px;
    min-width: 84px;
    margin-right: 0px;
    color: $MUTED;
    font-size: 13px;
}
QTabBar::tab:selected { background: $ACCENT_SOFT; color: $TEXT; border-bottom: 2px solid $ACCENT; }
QTabBar::tab:hover { color: $TEXT; background: $HOVER_BG; }
QTabBar::close-button { image: url("$CLOSE_ICON"); width: 14px; height: 14px;
    subcontrol-position: right; subcontrol-origin: padding; padding-left: 4px; }
QTabBar::close-button:hover { image: url("$CLOSE_ICON_HOVER"); }
QTabWidget#sessionTabs::pane { border: none; }
/* 会话页自己那排「命令行 / 文件」标签：比主标签栏再矮一点，顶部只留一条窄带 */
QTabWidget#pageTabs QTabBar::tab {
    min-height: 26px;
    min-width: 72px;
    padding: 0px 10px;
}
/* 会话页标签栏右侧的角控件（地址 / 状态 / 操作按钮），跟标签同一行 */
QWidget#sessionCorner, QWidget#sessionCorner QLabel { background: transparent; }
/* 主会话标签画在顶部工具栏，中央的内容栈只留页面 */
QTabBar#hiddenTabBar { max-height: 0px; min-height: 0px; height: 0px; }
QTabWidget#sideTabs QTabBar::tab {
    min-height: 24px; min-width: 64px; padding: 0px 8px; font-size: 12px;
}
QTabWidget#sideTabs::pane { border: 1px solid $BORDER; border-radius: 6px; }

/* ---------- 菜单 ---------- */
QMenu {
    background: $PANEL;
    border: 1px solid $BORDER;
    border-radius: 6px;
    padding: 4px;
}
QMenu::item { padding: 6px 26px 6px 14px; border-radius: 6px; min-height: 20px; }
QMenu::item:selected { background: $SEL; color: $SEL_TEXT; }
QMenu::separator { height: 1px; background: $BORDER; margin: 4px 6px; }
QMenuBar#sideMenu { background: transparent; border: none; padding: 0; margin: 0; }
QMenuBar#sideMenu::item {
    background: transparent; color: $MUTED;
    padding: 4px 8px; margin-right: 2px; border-radius: 6px; font-size: 12px;
}
QMenuBar#sideMenu::item:selected, QMenuBar#sideMenu::item:pressed {
    background: $HOVER_BG; color: $TEXT;
}

/* ---------- 滚动条 / 进度 ---------- */
QScrollBar:vertical { background: transparent; width: 8px; margin: 0; }
QScrollBar::handle:vertical { background: $SCROLL; min-height: 24px; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: $SCROLL_HOVER; }
QScrollBar:horizontal { background: transparent; height: 8px; margin: 0; }
QScrollBar::handle:horizontal { background: $SCROLL; min-width: 24px; border-radius: 4px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QProgressBar {
    border: none; border-radius: 0px; background: transparent;
    text-align: center; height: 2px; max-height: 2px;
}
QProgressBar::chunk { background: $ACCENT; }
QProgressBar#thinProgress { background: transparent; border: none; }
/* 文件传输进度条：全局 QProgressBar 被压成 2px 细线，这里恢复可读高度，让百分比文字显示出来 */
QProgressBar#fileProgress {
    border: 1px solid $BORDER;
    border-radius: 4px;
    background: $PANEL_ALT;
    color: $TEXT;
    text-align: center;
    height: 20px; max-height: 20px; min-height: 20px;
    padding: 0px 2px;
}
QProgressBar#fileProgress::chunk { background: $ACCENT; border-radius: 4px; }

QToolBar { background: $PANEL; border: none; spacing: 6px; padding: 4px; }
QCheckBox::indicator, QRadioButton::indicator {
    width: 14px; height: 14px;
    border: 1px solid $BORDER_HOVER;
    border-radius: 4px;
    background: $SURFACE;
}
QCheckBox::indicator:hover { border-color: $ACCENT; }
QCheckBox::indicator:checked {
    background: $ACCENT; border: 1px solid $ACCENT; image: url("$CHECK_ICON");
}
QCheckBox::indicator:disabled { border-color: $DISABLED_BORDER; background: $BTN_DISABLED_BG; }
QRadioButton::indicator { border-radius: 7px; }
QRadioButton::indicator:checked { background: $ACCENT; border-color: $ACCENT; }

/* ---------- 终端与命令：等宽字体 ---------- */
QTextEdit#terminal, QTextBrowser#terminal {
    background: $TERM_BG;
    color: $TERM_FG;
    border: 1px solid $TERM_BORDER;
    border-radius: 6px;
    font-family: "Cascadia Code", "Cascadia Mono", Consolas, "JetBrains Mono", monospace;
    font-size: 13px;
    padding: 8px;
}
QLineEdit#commandInput {
    background: $TERM_BG;
    color: $TERM_FG;
    border: 1px solid $TERM_BORDER;
    border-radius: 6px;
    font-family: "Cascadia Code", "Cascadia Mono", Consolas, "JetBrains Mono", monospace;
    font-size: 13px;
    padding: 7px 9px;
    min-height: 20px;
}
QLineEdit#commandInput:focus { border: 1px solid $ACCENT_BORDER; }
QLineEdit#commandInput:disabled {
    background: $TERM_DISABLED_BG; color: $TERM_DISABLED_TEXT; border: 1px solid $DISABLED_BORDER;
}

/* ---------- FinalShell 风格底部命令栏：输入框 + 快捷按钮 + 快捷键提示 ---------- */
QWidget#commandBar {
    background: $TERM_BG;
    border: 1px solid $TERM_BORDER;
    border-radius: 6px;
    padding: 4px 6px;
}
/* 命令栏里的输入框去掉自己的边框，整条作为一个整体 */
QWidget#commandBar QLineEdit#commandInput {
    background: transparent; border: none; padding: 4px 2px;
}
QWidget#commandBar QLineEdit#commandInput:focus { border: none; }
QToolButton#cmdTool {
    background: transparent; color: $MUTED; border: 1px solid transparent;
    border-radius: 4px; padding: 3px 6px; font-size: 12px;
}
QToolButton#cmdTool:hover { color: $TEXT; background: $BTN_HOVER; border-color: $BORDER; }
QToolButton#cmdTool:pressed { background: $BTN_PRESSED; }
QToolButton#cmdTool::menu-button { width: 0px; border: none; }
QLabel#cmdHint { color: $MUTED; font-size: 12px; background: transparent; }
QMenu#historyMenu { background: $PANEL; border: 1px solid $BORDER; }
QMenu#historyMenu::item { padding: 4px 12px; }
QMenu#historyMenu::item:selected { background: $SEL; color: $SEL_TEXT; }
QLineEdit#findInput {
    background: $PANEL_ALT; color: $TEXT; border: 1px solid $ACCENT_BORDER;
    border-radius: 4px; padding: 3px 6px; font-size: 12px;
}
QTextBrowser#chat {
    background: $SURFACE_ALT; border: 1px solid $BORDER;
    border-radius: 6px; color: $CHAT_TEXT; padding: 4px;
}
QLabel#aiNotice {
    color: $MUTED; background: $NOTICE_BG;
    border: 1px solid $BORDER; border-radius: 6px; padding: 8px 10px;
}
QLabel#promptLabel {
    color: $PROMPT_TEXT;
    font-family: "Cascadia Code", "Cascadia Mono", Consolas, monospace;
    font-size: 13px;
}
QPlainTextEdit#explainBox, QPlainTextEdit#commandCode {
    background: $CODE_BG;
    color: $CODE_FG;
    border: 1px solid $BORDER;
    border-radius: 6px;
    font-family: "Cascadia Code", "Cascadia Mono", Consolas, monospace;
    font-size: 13px;
    padding: 8px;
}
QTextBrowser#helpDoc { background: $BG; border: none; }

/* ---------- 轻量提示气泡（替代底部状态栏的瞬时反馈） ---------- */
QLabel#statusLine {
    background: $PANEL; color: $MUTED; border-top: 1px solid $BORDER;
    padding: 0 12px; font-size: 12px;
}
QLabel#statusLine[role="error"] { color: $DANGER_TEXT; }

/* ---------- 起始页（使用说明）标题条 ---------- */
QWidget#welcomePage QLabel[role="pageTitle"] { font-size: 16px; color: $TEXT; }
QWidget#welcomePage QLabel[role="hint"] { font-size: 12px; color: $MUTED; }
"""


def build_qss(name: str | None = None) -> str:
    p = dict(PALETTES[normalize(name or _current)])
    p["CHECK_ICON"] = CHECK_ICON
    p["CLOSE_ICON"] = CLOSE_ICON
    p["CLOSE_ICON_HOVER"] = CLOSE_ICON_HOVER
    return Template(QSS_TEMPLATE).substitute(p)


QSS = build_qss(DARK)


def _flat_colors() -> dict[str, str]:
    """所有主题出现过的色值 -> 它在当前主题下对应的色值。"""
    cur = PALETTES[_current]
    mapping: dict[str, str] = {}

    def walk(src: dict, dst: dict) -> None:
        for key, val in src.items():
            if isinstance(val, dict):
                walk(val, dst.get(key, {}))
            elif isinstance(val, str) and _HEX_RE.fullmatch(val):
                target = dst.get(key) if isinstance(dst, dict) else None
                if isinstance(target, str) and _HEX_RE.fullmatch(target):
                    mapping.setdefault(val.lower(), target.lower())

    for other in THEME_ORDER:
        walk(PALETTES[other], cur)
    # 老代码里内联写死的颜色
    aliases = {
        "#ffffff": "TITLE_TEXT", "#d8dee6": "TEXT", "#6b7480": "DISABLED_TEXT",
        "#7fd1c4": "PROMPT_TEXT", "#1a1d21": "CODE_BG", "#ffd9a0": "CODE_FG",
        "#ef5350": "DANGER", "#e8b339": "WARN", "#4cc38a": "OK",
        "#5aa8ff": "ACCENT", "#3a4048": "BORDER", "#1e262e": "CARD_ALT_BG",
        "#aab4c2": "TEXT", "#d8e2ec": "TEXT", "#6e7885": "MUTED",
        "#3f4b57": "BORDER", "#7a8290": "MUTED", "#23272c": "BG",
        "#2a2f35": "PANEL", "#1f2328": "TEXT", "#4a9eff": "ACCENT",
        "#0f2f38": "TERM_BG", "#d6e6e3": "TERM_FG",
    }
    for value, key in aliases.items():
        mapping.setdefault(value.lower(), str(cur.get(key, value)).lower())
    return mapping


def recolor(text: str) -> str:
    if not text or "#" not in text:
        return text
    mapping = _flat_colors()
    return _HEX_RE.sub(lambda m: mapping.get(m.group(0).lower(), m.group(0)), text)


def _recolor_documents(app, mapping: dict[str, str]) -> None:
    """把已写进终端 / 聊天区的历史文字也换成新主题的颜色。"""
    from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor

    for widget in app.allWidgets():
        if not hasattr(widget, "document"):
            continue
        docs = set()
        try:
            docs.add(widget.document())
        except Exception:
            continue
        log = getattr(widget, "_myshell_log", None)
        if log is not None:
            docs.add(getattr(log, "full", None))
            docs.add(getattr(log, "brief", None))
        for doc in docs:
            if doc is None:
                continue
            changes: list[tuple[int, int, str]] = []
            try:
                block = doc.begin()
                while block.isValid():
                    it = block.begin()
                    while not it.atEnd():
                        frag = it.fragment()
                        if frag.isValid():
                            old = frag.charFormat().foreground().color().name().lower()
                            new = mapping.get(old)
                            if new and new != old:
                                changes.append((frag.position(), frag.length(), new))
                        it += 1
                    block = block.next()
                for pos, length, color in reversed(changes):
                    cursor = QTextCursor(doc)
                    cursor.setPosition(pos)
                    cursor.setPosition(pos + length, QTextCursor.KeepAnchor)
                    fmt = QTextCharFormat()
                    fmt.setForeground(QColor(color))
                    cursor.mergeCharFormat(fmt)
            except Exception:
                pass


def apply_theme(app, name: str | None = None) -> str:
    """切换全局主题：重建 QSS，并把已有控件的内联样式表、历史文字一起换色。"""
    global _current
    _current = normalize(name or _current)
    app.setStyleSheet(build_qss())
    mapping = _flat_colors()
    for widget in app.allWidgets():
        try:
            sheet = widget.styleSheet()
            if sheet and "#" in sheet:
                new = _HEX_RE.sub(lambda m: mapping.get(m.group(0).lower(), m.group(0)), sheet)
                if new != sheet:
                    widget.setStyleSheet(new)
        except Exception:
            pass
    _recolor_documents(app, mapping)
    return _current
