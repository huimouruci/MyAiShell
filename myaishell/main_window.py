"""主窗口：左侧导航 + 右侧工作区（顶部会话标签栏 + 内容栈）。

设计依据见 docs/设计规范.md。左侧导航通顶、可折叠；会话标签页画在右侧工作区
顶部的独立 QTabBar 上，内容栈里的 QTabWidget 只当容器用（自带标签栏由 QSS 隐藏），
两者通过 BoundTabWidget 自动同步，保留 addTab / removeTab / setCurrentWidget 等既有接口。
"""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
import uuid
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QPropertyAnimation, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAction, QActionGroup, QColor, QCursor, QIcon, QKeySequence, QPainter, QPixmap, QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMenuBar,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QSplitterHandle,
    QTabBar,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import __version__ as APP_VERSION
from . import oplog, theme, xts_import
from .config_store import ConfigStore
from .dialogs import AISettingsDialog, ServerDialog
from .help_doc import HelpDialog
from .mcp_backend import McpBackend
from .mcp_dialog import McpDialog
from .mcp_server import McpServer
from .sponsor import SponsorDialog
from .theme import ACCENT, MUTED, OK, WARN
from .ui_session import SessionPage

ROLE_KIND = Qt.UserRole
ROLE_DATA = Qt.UserRole + 1

_DOT_CACHE: dict[str, QIcon] = {}


def _dot_icon(color: str) -> QIcon:
    """连接状态灯：12×12 的纯色圆点，不使用字体符号，避免跨平台字形差异。"""
    key = color.lower()
    if key in _DOT_CACHE:
        return _DOT_CACHE[key]
    pm = QPixmap(12, 12)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(3, 3, 6, 6)
    p.end()
    icon = QIcon(pm)
    _DOT_CACHE[key] = icon
    return icon


def _vsep() -> QFrame:
    f = QFrame()
    f.setProperty("role", "vsep")
    f.setFrameShape(QFrame.VLine)
    f.setFixedWidth(1)
    f.setFixedHeight(20)
    return f


def _hsep() -> QFrame:
    f = QFrame()
    f.setProperty("role", "hsep")
    f.setFrameShape(QFrame.HLine)
    f.setFixedHeight(1)
    return f


class DotsHandle(QSplitterHandle):
    """分隔条手柄：单击收起 / 展开左侧导航，拖动仍可调宽度。"""

    DOTS = (-6.0, 0.0, 6.0)

    def __init__(self, orientation, parent):
        super().__init__(orientation, parent)
        self._press_pos = None
        self.setCursor(Qt.SplitHCursor)
        self.setToolTip("单击收起 / 展开左侧导航（Ctrl+B）· 左右拖动可调整宽度")

    def mousePressEvent(self, event):  # noqa: N802
        self._press_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        start = self._press_pos
        self._press_pos = None
        super().mouseReleaseEvent(event)
        if start is None or event.button() != Qt.LeftButton:
            return
        splitter = self.splitter()
        moved = (event.position().toPoint() - start).manhattanLength()
        if moved <= 3:
            splitter.toggle_sidebar()
        elif moved > 30 and getattr(splitter, "collapsed", False):
            splitter.expand_sidebar()

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.current()["ACCENT_BORDER"] if self.underMouse()
                          else theme.current()["MUTED"]))
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        for dy in self.DOTS:
            p.drawEllipse(QPointF(cx, cy + dy), 1.6, 1.6)
        p.end()


class MainSplitter(QSplitter):
    """左侧导航 + 右侧工作区，支持一键收起。"""

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.setObjectName("mainsplit")
        self.setHandleWidth(6)
        # 默认 300px：「名称 + 完整 IPv4」两列都要放得下；240px 时名称会被压成
        # 「12…」。下限仍是 220，用户可以自己拖窄，上限是窗口一半。
        self.default_width = 300
        self.collapsed = False
        self._saved_sizes: list[int] = []
        self._saved_min = 220
        self._saved_max = 260

    def createHandle(self):  # noqa: N802
        return DotsHandle(self.orientation(), self)

    def sidebar_limit(self) -> int:
        """左侧导航最大宽度 = 窗口的一半（再宽右边工作区就没法看了）。"""
        return max(220, int(self.width() * 0.5))

    def _clamp_sidebar(self) -> None:
        """把左侧宽度上限跟着窗口尺寸改：最大一半，超出就收回来。"""
        if self.count() < 2 or self.collapsed:
            return
        left = self.widget(0)
        limit = self.sidebar_limit()
        if left.maximumWidth() != limit:
            left.setMaximumWidth(limit)
        sizes = self.sizes()
        if len(sizes) == 2 and sizes[0] > limit:
            self.setSizes([limit, max(sizes[1] - (sizes[0] - limit), 200)])

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._clamp_sidebar()

    def collapse_sidebar(self) -> None:
        if self.collapsed or self.count() < 2:
            return
        left = self.widget(0)
        total = sum(self.sizes()) or 1
        sizes = list(self.sizes())
        if not sizes or sizes[0] < 120:
            sizes = [self.default_width, max(total - self.default_width, 300)]
        self._saved_sizes = sizes
        self._saved_min = left.minimumWidth()
        self._saved_max = left.maximumWidth()
        left.setMinimumWidth(0)
        left.setMaximumWidth(0)
        self.collapsed = True
        self.setSizes([0, total])

    def expand_sidebar(self) -> None:
        if not self.collapsed:
            return
        left = self.widget(0)
        left.setMinimumWidth(self._saved_min or 220)
        # 上限跟着窗口走（最大一半），不再固定 260，方便宽屏下把导航拖宽
        left.setMaximumWidth(self.sidebar_limit())
        self.collapsed = False
        sizes = self._saved_sizes if len(self._saved_sizes) == 2 else []
        if not sizes or sizes[0] < 120:
            total = max(sum(self.sizes()), 800)
            sizes = [self.default_width, max(total - self.default_width, 300)]
        self.setSizes(sizes)

    def toggle_sidebar(self) -> None:
        if self.collapsed:
            self.expand_sidebar()
        else:
            self.collapse_sidebar()


class BoundTabWidget(QTabWidget):
    """内容栈：自己的标签栏隐藏，标签镜像到顶部工具栏的 QTabBar。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sessionTabs")
        self.tabBar().setObjectName("hiddenTabBar")
        # 只是把高度设成 0 并不够：QTabWidget 仍会按标签栏的样式高度在内容上方留出
        # 一整条空带（实测 34px，正好一排字的高度）。必须真正隐藏，
        # Qt 才会让内容栈铺满整个 QTabWidget。
        self.tabBar().hide()
        self.setTabsClosable(False)
        self.setMovable(False)
        self.setDocumentMode(True)
        self._mirror: QTabBar | None = None
        self._syncing = False
        self._bulk = False
        self.welcome_widget: QWidget | None = None
        self.currentChanged.connect(self._on_current_changed)

    def bind(self, bar: QTabBar) -> None:
        self._mirror = bar
        self._sync_all()

    def _sync_all(self) -> None:
        bar = self._mirror
        if bar is None or self._bulk:
            return
        bar.blockSignals(True)
        while bar.count():
            bar.removeTab(0)
        for i in range(self.count()):
            bar.addTab(self.tabText(i))
            bar.setTabToolTip(i, self.tabToolTip(i))
            if self.widget(i) is self.welcome_widget:
                bar.setTabButton(i, QTabBar.ButtonPosition.RightSide, None)
            else:
                # 关闭叉号给一个显式图标，避免个别平台/主题下 QSS image 不生效
                btn = bar.tabButton(i, QTabBar.ButtonPosition.RightSide)
                if btn is not None:
                    btn.setIcon(QIcon(theme.CLOSE_ICON))
                    btn.setIconSize(QSize(10, 10))
                    btn.setCursor(Qt.PointingHandCursor)
        bar.setCurrentIndex(self.currentIndex())
        bar.blockSignals(False)

    def _on_current_changed(self, index: int) -> None:
        bar = self._mirror
        if bar is None or self._syncing or bar.currentIndex() == index:
            return
        self._syncing = True
        bar.blockSignals(True)
        bar.setCurrentIndex(index)
        bar.blockSignals(False)
        self._syncing = False

    def addTab(self, widget, *args, **kwargs):  # noqa: N802
        idx = super().addTab(widget, *args, **kwargs)
        self._sync_all()
        return idx

    def insertTab(self, index, widget, *args, **kwargs):  # noqa: N802
        idx = super().insertTab(index, widget, *args, **kwargs)
        self._sync_all()
        return idx

    def removeTab(self, index):  # noqa: N802
        super().removeTab(index)
        self._sync_all()

    def setTabText(self, index, text):  # noqa: N802
        super().setTabText(index, text)
        self._sync_all()

    def setTabToolTip(self, index, tip):  # noqa: N802
        super().setTabToolTip(index, tip)
        self._sync_all()

    def move_page(self, src: int, dst: int) -> None:
        """工具栏上拖动标签后，把内容栈里的页按同样顺序重排。"""
        if src == dst or not (0 <= src < self.count()) or not (0 <= dst < self.count()):
            return
        current = self.currentWidget()
        widget = self.widget(src)
        text = self.tabText(src)
        tip = self.tabToolTip(src)
        self._bulk = True
        try:
            self.removeTab(src)
            self.insertTab(dst, widget, text)
            self.setTabToolTip(dst, tip)
            self.setCurrentWidget(current)
        finally:
            self._bulk = False
        self._sync_all()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("MyAIShell服务器与网络管理系统")
        self.resize(1440, 900)
        self.store = ConfigStore()
        self.pages: dict[str, SessionPage] = {}

        self._build_ui()
        self._build_fullscreen_bar()
        self.refresh_tree()

        self._watch = QTimer(self)
        self._watch.setInterval(2000)
        self._watch.timeout.connect(self._check_external_change)
        self._watch.start()
        self.set_ui_theme(self.store.ui_theme, from_config=True)

        # MCP 服务：让外部大模型 / Agent 查询服务器并下达命令
        self.mcp_server: McpServer | None = None
        self.mcp_backend = McpBackend(self.store, lambda: self.pages)
        self._init_mcp()

    # ------------------------------------------------------------------ 左右两栏骨架
    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        left = self._build_left_nav()

        right = QWidget()
        rlay = QVBoxLayout(right)
        rlay.setContentsMargins(0, 0, 0, 0)
        rlay.setSpacing(0)

        # 会话标签页画在右侧工作区顶部（与左侧导航同高），自带关闭叉号
        self.session_bar = QTabBar()
        self.session_bar.setObjectName("sessionTabsBar")
        self.session_bar.setTabsClosable(True)
        self.session_bar.setMovable(True)
        self.session_bar.setExpanding(False)      # 标签按内容宽度，别拉满整行把叉号甩到最右
        self.session_bar.setUsesScrollButtons(True)
        self.session_bar.setElideMode(Qt.ElideRight)
        self.session_bar.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.session_bar.setContextMenuPolicy(Qt.CustomContextMenu)
        self.session_bar.customContextMenuRequested.connect(self._session_tab_menu)
        rlay.addWidget(self.session_bar)

        self.thin_progress = QProgressBar()
        self.thin_progress.setObjectName("thinProgress")
        self.thin_progress.setRange(0, 0)
        self.thin_progress.setTextVisible(False)
        self.thin_progress.setFixedHeight(2)
        self.thin_progress.setVisible(False)
        rlay.addWidget(self.thin_progress)

        self.tabs = BoundTabWidget()
        self.welcome = self._welcome_widget()
        self.tabs.welcome_widget = self.welcome
        self.tabs.addTab(self.welcome, "欢迎")

        rlay.addWidget(self.tabs, 1)

        split = MainSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([split.default_width, 1200])
        self.split = split
        root.addWidget(split, 1)

        self.setCentralWidget(central)

        # 底部一条 22px 的提示行：只在有消息时出现，占的是布局空间而不是浮在
        # 内容上，所以永远不会挡住「发送给 AI」这类按钮（右下角气泡就会）。
        self.status_line = QLabel("")
        self.status_line.setObjectName("statusLine")
        self.status_line.setFixedHeight(22)
        self.status_line.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.status_line.setVisible(False)
        root.addWidget(self.status_line)

        self.tabs.bind(self.session_bar)
        self.session_bar.currentChanged.connect(self._on_mirror_current)
        self.session_bar.tabCloseRequested.connect(self._close_tab)
        self.session_bar.tabMoved.connect(self._on_mirror_moved)
        self.tabs.currentChanged.connect(lambda _i: self._refresh_status())

        self._build_menu()
        self._refresh_side_lists()
        self._refresh_status()

        # 全局快捷键：Ctrl+K 聚焦当前会话的自然语言输入框
        sc_k = QShortcut(QKeySequence("Ctrl+K"), self)
        sc_k.activated.connect(self._focus_nl)

    def _build_left_nav(self) -> QWidget:
        left = QWidget()
        left.setObjectName("leftNav")
        left.setMinimumWidth(220)
        # 上限不在这里写死：MainSplitter 会按「窗口一半」动态设置，
        # 宽屏时可以把左侧导航拖到半屏，窄屏时自动收窄。
        lay = QVBoxLayout(left)
        lay.setContentsMargins(10, 4, 10, 8)
        lay.setSpacing(8)

        # 菜单仍是左侧面板的子控件（随导航一起收起），但压缩成一行
        self.menu_bar = QMenuBar()
        self.menu_bar.setObjectName("sideMenu")
        self.menu_bar.setNativeMenuBar(False)
        self.menu_bar.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        lay.addWidget(self.menu_bar)
        lay.addWidget(_hsep())

        # 原来这里有一行「连接 · N 台 · ≡」：整行去掉，台数并到树根节点标题里，
        # 收起 / 展开导航仍可用分隔条单击或 Ctrl+B，不占垂直空间。
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索名称 / IP")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedHeight(30)
        self.search.textChanged.connect(self.refresh_tree)
        lay.addWidget(self.search)

        row = QHBoxLayout()
        row.setSpacing(6)
        btn_new = QPushButton("新建连接")
        btn_new.setProperty("accent", True)
        btn_new.setFixedHeight(32)
        btn_new.setToolTip("新建连接（Ctrl+N）")
        btn_new.clicked.connect(self.new_server)
        btn_group = QPushButton("分组")
        btn_group.setFixedHeight(32)
        btn_group.setToolTip("新建分组")
        btn_group.clicked.connect(self.new_group)
        row.addWidget(btn_new, 1)
        row.addWidget(btn_group)
        lay.addLayout(row)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["名称", "主机"])
        self.tree.setColumnCount(2)
        self.tree.setRootIsDecorated(True)
        self.tree.setAlternatingRowColors(False)
        self.tree.setUniformRowHeights(True)
        # 支持「点一台 → Shift+点另一台」选中区间，再右键一次性全部打开。
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        self.tree.itemDoubleClicked.connect(self._tree_activated)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        # 「主机」列按实际字体算宽度：原来固定 80px，完整 IPv4 放不下，
        # 列表里会被截成「121.41.17....」，根本看不出是哪台机器。
        fm = self.tree.fontMetrics()
        host_w = fm.horizontalAdvance("255.255.255.255") + 22
        self.tree.setColumnWidth(1, max(112, min(host_w, 240)))
        self.tree.setIndentation(12)
        self.tree.setTextElideMode(Qt.ElideRight)
        header.setStretchLastSection(False)

        self.side_tabs = QTabWidget()
        self.side_tabs.setObjectName("sideTabs")
        self.recent_list = QListWidget()
        self.recent_list.itemDoubleClicked.connect(self._open_recent)
        self.recent_list.setToolTip("最近连接过的服务器，双击直接登录")
        self.quick_list = QListWidget()
        self.quick_list.itemDoubleClicked.connect(self._use_quick_command)
        self.quick_list.setToolTip("双击把命令填进当前会话的命令行输入框；在「工具 → 快捷命令管理」中增删改与排序")
        self.side_tabs.addTab(self.recent_list, "最近会话")
        self.side_tabs.addTab(self.quick_list, "快捷命令")

        # 服务器树 / 最近会话与快捷命令：垂直分隔条，可拖拽调整高度并持久化
        left_split = QSplitter(Qt.Vertical)
        left_split.setObjectName("vsplit")
        left_split.setChildrenCollapsible(False)
        left_split.setHandleWidth(9)
        left_split.addWidget(self.tree)
        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        bl.addWidget(_hsep())
        bl.addWidget(self.side_tabs, 1)
        left_split.addWidget(bottom)
        left_split.setStretchFactor(0, 3)
        left_split.setStretchFactor(1, 1)
        saved = None
        if getattr(self, "store", None) is not None:
            try:
                saved = self.store.side_splitter_sizes()
            except Exception:
                saved = None
        left_split.setSizes(list(saved) if saved else [470, 190])
        left_split.handle(1).setToolTip("上下拖动可调节服务器树 / 最近会话与快捷命令的高度")
        left_split.splitterMoved.connect(self._save_side_splitter)
        self.side_splitter = left_split
        lay.addWidget(left_split, 1)
        return left

    def _save_side_splitter(self) -> None:
        if getattr(self, "store", None) is None or not hasattr(self, "side_splitter"):
            return
        try:
            sizes = self.side_splitter.sizes()
            if len(sizes) == 2:
                self.store.set_side_splitter_sizes(sizes[0], sizes[1])
        except Exception:
            pass

    # ------------------------------------------------------------------ 起始页
    def _welcome_widget(self) -> QWidget:
        """起始页直接展示「使用说明」，不再显示「还没有打开任何会话」提示。"""
        from .help_doc import build_help_widget

        w = QWidget()
        w.setObjectName("welcomePage")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head = QHBoxLayout()
        head.setContentsMargins(16, 12, 16, 12)
        title = QLabel("MyAIShell 使用说明")
        title.setProperty("role", "pageTitle")
        sub = QLabel("功能特色 + 操作手册")
        sub.setProperty("role", "hint")
        head.addWidget(title)
        head.addWidget(sub)
        head.addStretch(1)
        btn = QPushButton("新建连接")
        btn.setProperty("accent", True)
        btn.setFixedHeight(32)
        btn.setToolTip("Ctrl+N")
        btn.clicked.connect(self.new_server)
        head.addWidget(btn)
        lay.addLayout(head)

        self.welcome_browser = build_help_widget()
        lay.addWidget(self.welcome_browser, 1)
        return w

    def _refresh_welcome_theme(self) -> None:
        """切换主题时让起始页的 HTML 跟着换色。"""
        if getattr(self, "welcome_browser", None) is not None:
            from .help_doc import build_help_html
            self.welcome_browser.setHtml(build_help_html())

    # ------------------------------------------------------------------ 菜单
    def _build_menu(self) -> None:
        bar = self.menu_bar
        self.menus: dict[str, QMenu] = {}

        def add_menu(text: str) -> QMenu:
            menu = bar.addMenu(text)
            menu.setObjectName("sideMenuPopup")
            self.menus[text] = menu
            return menu

        m_file = add_menu("文件")
        a_new = QAction("新建连接", self)
        a_new.setShortcut("Ctrl+N")
        a_new.triggered.connect(self.new_server)
        m_file.addAction(a_new)
        m_file.addAction("导入 Xshell 会话（.xts）", self.import_xts)
        m_file.addAction("打开配置文件", self.open_config)
        m_file.addAction("打开配置目录", lambda: self._open_path(self.store.path.parent))
        m_file.addAction("打开日志目录", self.open_log_dir)
        m_file.addSeparator()
        m_file.addAction("退出", self.close)

        m_tool = add_menu("工具")
        m_tool.addAction("AI 大模型设置", self.ai_settings)
        m_tool.addAction("MCP 服务设置", self.open_mcp_dialog)
        m_tool.addAction("快捷命令管理", self.open_quick_manager)
        m_tool.addAction("本机命令行窗口", self.open_local_session)
        m_tool.addAction("重新加载配置", lambda: (self.store.load(), self.refresh_tree(),
                                                  self._sync_sponsor_action()))
        m_style_tool = m_tool.addMenu("风格设置")
        self._theme_actions: dict[str, QAction] = {}
        style_group = QActionGroup(self)
        for key in theme.THEME_ORDER:
            act = QAction(theme.THEME_LABELS[key], self)
            act.setCheckable(True)
            act.setChecked(key == self.store.ui_theme)
            act.triggered.connect(lambda _checked=False, k=key: self.set_ui_theme(k))
            style_group.addAction(act)
            m_style_tool.addAction(act)
            self._theme_actions[key] = act

        m_view = add_menu("视图")
        m_style = m_view.addMenu("风格设置")
        for key in theme.THEME_ORDER:
            m_style.addAction(self._theme_actions[key])
        m_view.addSeparator()
        a_full = QAction("全屏 / 还原", self)
        a_full.setShortcut("F11")
        a_full.triggered.connect(self.toggle_fullscreen)
        m_view.addAction(a_full)
        a_side = QAction("收起 / 展开左侧导航", self)
        a_side.setShortcut("Ctrl+B")
        a_side.triggered.connect(lambda: self.split.toggle_sidebar())
        m_view.addAction(a_side)
        a_term = QAction("只显示命令行区域", self)
        a_term.setShortcut("Ctrl+Shift+T")
        a_term.triggered.connect(lambda: self._focus_current("term"))
        m_view.addAction(a_term)
        a_ai = QAction("只显示自然语言区域", self)
        a_ai.setShortcut("Ctrl+Shift+M")
        a_ai.triggered.connect(lambda: self._focus_current("ai"))
        m_view.addAction(a_ai)
        a_restore = QAction("还原布局", self)
        a_restore.setShortcut("Ctrl+Shift+0")
        a_restore.triggered.connect(lambda: self._focus_current(""))
        m_view.addAction(a_restore)

        m_help = add_menu("帮助")
        m_help.addAction("使用说明", self.help_doc)
        m_help.addAction("关于", self.about)
        # 赞助入口由 servers.json 的 showDonate 控制（默认 0 = 不显示）
        self.act_sponsor = QAction("赞助", self)
        self.act_sponsor.triggered.connect(self.sponsor)
        self._sync_sponsor_action()

    def _sync_sponsor_action(self) -> None:
        """按配置里的 showDonate 动态增删帮助菜单的「赞助」入口。

        直接增删 Action（而不是 setVisible）——配置重载后菜单项要真的消失，
        不能只藏起来留个空位。
        """
        menu = getattr(self, "menus", {}).get("帮助")
        action = getattr(self, "act_sponsor", None)
        if menu is None or action is None:
            return
        want = bool(getattr(self.store, "show_donate", False))
        shown = action in menu.actions()
        if want and not shown:
            menu.addAction(action)
        elif not want and shown:
            menu.removeAction(action)

    # ------------------------------------------------------------------ 列表
    def refresh_tree(self) -> None:
        keyword = (self.search.text() or "").strip().lower()
        self.tree.clear()
        servers = self.store.servers()
        groups = self.store.groups()
        # 台数直接写在根节点上：原来那行「连接 · N 台」已从左侧面板去掉
        root = QTreeWidgetItem([f"连接 · {len(servers)} 台", ""])
        root.setData(0, ROLE_KIND, "root")
        root.setExpanded(True)
        self.tree.addTopLevelItem(root)
        pal = theme.current()

        def add_hint(text: str, tip: str = "") -> None:
            hint = QTreeWidgetItem([text, ""])
            hint.setData(0, ROLE_KIND, "empty")
            hint.setFirstColumnSpanned(True)
            hint.setForeground(0, QColor(pal["MUTED"]))
            hint.setToolTip(0, tip or text)
            root.addChild(hint)

        if not servers:
            add_hint("＋ 添加服务器", "双击这一行，或点「新建连接」添加第一台服务器")
            root.setExpanded(True)
            self._refresh_side_lists()
            return

        shown = 0
        for g in groups:
            members = [s for s in servers if s.get("group") == g]
            if keyword:
                members = [s for s in members
                           if keyword in (s.get("name") or "").lower()
                           or keyword in (s.get("host") or "").lower()]
            gitem = QTreeWidgetItem([g, ""])
            gitem.setData(0, ROLE_KIND, "group")
            gitem.setData(0, ROLE_DATA, g)
            root.addChild(gitem)
            for s in members:
                gitem.addChild(self._server_item(s))
                shown += 1
            gitem.setExpanded(True)
        for s in [x for x in servers if x.get("group") not in groups]:
            if keyword and not (keyword in (s.get("name") or "").lower()
                                or keyword in (s.get("host") or "").lower()):
                continue
            root.addChild(self._server_item(s))
            shown += 1
        if keyword and shown == 0:
            add_hint(f"没有匹配「{keyword}」的服务器", "清空上方搜索框即可看到全部")
        root.setExpanded(True)
        self._refresh_side_lists()

    def _server_item(self, s: dict) -> QTreeWidgetItem:
        it = QTreeWidgetItem([s["name"], s["host"]])
        it.setData(0, ROLE_KIND, "server")
        it.setData(0, ROLE_DATA, s["id"])
        page = self.pages.get(s["id"])
        pal = theme.current()
        if page is not None and getattr(page, "connecting", False):
            it.setIcon(0, _dot_icon(pal["WARN"]))
            state = "连接中"
        elif page is not None and page.connected:
            it.setIcon(0, _dot_icon(pal["OK"]))
            state = "在线"
        else:
            it.setIcon(0, _dot_icon(pal["MUTED"]))
            state = "离线"
        port = int(s.get("port") or 0)
        if port <= 0:
            # Windows 类型允许不填端口，提示里显示实际会用的 3389，别显示 :0
            port = 3389 if str(s.get("system") or "") == "windows" else 22
        it.setToolTip(0, f"{s['name']}  ·  {state}\n{s['username']}@{s['host']}:{port}\n{s.get('note','')}")
        return it

    def _refresh_side_lists(self) -> None:
        """左侧「最近会话 / 快捷命令」两块列表：均从配置读取，双击即可用。"""
        if not hasattr(self, "recent_list"):
            return
        # 最近会话：按 store 里记录的连接顺序展示最近连过的服务器（含已关闭的）
        cur = self.recent_list.currentRow()
        self.recent_list.blockSignals(True)
        self.recent_list.clear()
        for sid in self.store.recent_sids():
            srv = self.store.get(sid)
            if not srv:
                continue
            it = QListWidgetItem(f"{srv.get('name') or sid}  ·  {srv.get('host')}")
            it.setData(Qt.ItemDataRole.UserRole, sid)
            it.setToolTip(f"双击登录 {srv.get('username', '')}@{srv.get('host')}")
            self.recent_list.addItem(it)
        self.recent_list.blockSignals(False)
        if self.recent_list.count():
            self.recent_list.setCurrentRow(min(cur, self.recent_list.count() - 1))

        # 快捷命令：可编辑列表，顺序即展示顺序
        cur_q = self.quick_list.currentRow()
        self.quick_list.blockSignals(True)
        self.quick_list.clear()
        for q in self.store.quick_commands():
            it = QListWidgetItem(f"{q['label']}  ·  {q['cmd']}")
            it.setData(Qt.ItemDataRole.UserRole, q)
            self.quick_list.addItem(it)
        self.quick_list.blockSignals(False)
        if self.quick_list.count():
            self.quick_list.setCurrentRow(min(cur_q, self.quick_list.count() - 1))

    def _open_recent(self, item) -> None:
        """双击最近会话：直接登录（已打开则切到该标签，未打开则新建连接）。"""
        sid = item.data(Qt.ItemDataRole.UserRole)
        if not sid:
            return
        srv = self.store.get(sid)
        if not srv:
            self.toast("这台服务器已被删除，请从左侧树重新选择")
            return
        self.open_server(sid)

    def _use_quick_command(self, item) -> None:
        q = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(q, dict):
            return
        page = self.tabs.currentWidget()
        if not isinstance(page, SessionPage):
            self.toast("请先打开一个服务器会话")
            return
        page.cmd_input.setText(q.get("cmd", ""))
        page.cmd_input.setFocus()

    def open_quick_manager(self) -> None:
        """工具菜单「快捷命令管理」：新增 / 编辑 / 删除 / 调整顺序，改动即时保存。"""
        from .dialogs import QuickCommandsDialog

        dlg = QuickCommandsDialog(self, self.store.quick_commands())

        def _persist(items: list[dict]) -> None:
            self.store.replace_quick_commands(items)
            self._refresh_side_lists()

        dlg.changed.connect(_persist)
        dlg.exec()

    # ------------------------------------------------------------------ 状态栏
    def _refresh_status(self) -> None:
        if not hasattr(self, "st_conn"):
            return
        pal = theme.current()
        page = self.tabs.currentWidget()
        if not isinstance(page, SessionPage):
            self.st_conn.setText("●  未连接")
            self.st_conn.setStyleSheet(f"color:{pal['MUTED']};")
            self.st_latency.setText("延迟 —")
            self.thin_progress.setVisible(False)
        elif getattr(page, "connecting", False):
            self.st_conn.setText("◌  连接中…")
            self.st_conn.setStyleSheet(f"color:{pal['WARN']};")
            self.st_latency.setText("延迟 —")
            self.thin_progress.setVisible(True)
        elif page.connected:
            self.st_conn.setText("●  已连接")
            self.st_conn.setStyleSheet(f"color:{pal['OK']};")
            sess = getattr(page, "session", None)
            secs = float(getattr(sess, "connect_seconds", 0) or 0)
            self.st_latency.setText(f"延迟 {secs * 1000:.0f} ms" if secs > 0 else "延迟 —")
            self.thin_progress.setVisible(False)
        else:
            self.st_conn.setText("⚠  连接已断开，点击重连")
            self.st_conn.setStyleSheet(f"color:{pal['WARN']};")
            self.st_latency.setText("延迟 —")
            self.thin_progress.setVisible(False)
        ai = self.store.ai or {}
        name = str(ai.get("name") or ai.get("model") or "未配置")
        self.st_model.setText(f"AI  {name}")

    def _on_page_state(self, _state: str) -> None:
        self.refresh_tree()
        self._refresh_status()

    def _check_external_change(self) -> None:
        try:
            if self.store.reload_if_changed():
                self.refresh_tree()
                for sid, page in self.pages.items():
                    # 配置被外部改过（或本进程别处改过）：页面里的快照跟着更新
                    latest = self.store.get(sid)
                    if latest:
                        page.apply_server(latest)
                    page.refresh_ai_profiles()
                    page.apply_ai_state()
                if self.store.ui_theme != theme.current_name():
                    self.set_ui_theme(self.store.ui_theme, from_config=True)
                self._sync_sponsor_action()
                self.toast("检测到配置文件被外部修改，已重新加载")
        except Exception as exc:
            self.toast(f"配置重载失败：{exc}")
        self._refresh_status()

    # ------------------------------------------------------------------ 工具栏交互
    def _focus_nl(self) -> None:
        """Ctrl+K：聚焦当前会话的自然语言输入框（无顶栏全局框了）。"""
        page = self.tabs.currentWidget()
        if isinstance(page, SessionPage) and getattr(page, "nl_input", None) is not None:
            page.nl_input.setFocus()
            page.nl_input.selectAll()
        else:
            self.toast("请先打开一个服务器会话，再用自然语言下达任务")

    # ------------------------------------------------------------------ 底部提示行
    def toast(self, msg: str, ms: int = 4000, error: bool = False) -> None:
        """瞬时反馈：窗口底部一条细行，不浮在内容上，不会挡住任何按钮。"""
        lbl = getattr(self, "status_line", None)
        if lbl is None:
            return
        if not hasattr(self, "_toast_timer") or self._toast_timer is None:
            self._toast_timer = QTimer(self)
            self._toast_timer.setSingleShot(True)
            self._toast_timer.timeout.connect(lambda: self.status_line.hide())
        lbl.setProperty("role", "error" if error else "")
        lbl.style().unpolish(lbl)
        lbl.style().polish(lbl)
        lbl.setText(msg)
        lbl.setVisible(True)
        self._toast_timer.start(ms)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        btn = getattr(self, "_fs_btn", None)
        if btn is not None and not (self._fs_shown and self._fs_anim.state()
                                    == QPropertyAnimation.Running):
            btn.move(self._fs_pos(self._fs_shown))

    def _on_mirror_current(self, index: int) -> None:
        if 0 <= index < self.tabs.count():
            self.tabs.setCurrentIndex(index)
        self._refresh_status()

    def _on_mirror_moved(self, src: int, dst: int) -> None:
        self.tabs.move_page(src, dst)

    def _popup_menu(self, menu: QMenu, global_pos) -> None:
        """弹出右键菜单；抽出来便于测试注入（不真的阻塞事件循环）。"""
        menu.exec(global_pos)

    def _session_tab_menu(self, pos) -> None:
        """会话标签右键：复制当前标签（同服务器新开会话，并进入相同目录）。"""
        index = self.session_bar.tabAt(pos)
        if index < 0 or not (0 <= index < self.tabs.count()):
            return
        page = self.tabs.widget(index)
        if not isinstance(page, SessionPage):
            return
        menu = QMenu(self)
        menu.addAction("复制标签", lambda: self._duplicate_tab(index))
        menu.addAction("关闭标签", lambda: self._close_tab(index))
        self._popup_menu(menu, self.session_bar.mapToGlobal(pos))

    # ------------------------------------------------------------------ 动作
    def new_server(self, group: str | None = None) -> None:
        dlg = ServerDialog(self, None, self.store.groups(), self.store)
        if group:
            dlg.group_combo.setCurrentText(group)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            data = getattr(dlg, "result_server", None)
            if data:
                rec = self.store.upsert(data)
                self.refresh_tree()
                self.toast(f"已保存连接：{rec['name']}")

    def new_group(self) -> None:
        name, ok = QInputDialog.getText(self, "新建分组", "分组名称：")
        name = (name or "").strip()
        if not ok or not name:
            return
        if name not in self.store.groups():
            self.store.data.setdefault("groups", []).append(name)
            self.store.save()
        self.refresh_tree()

    def ai_settings(self) -> None:
        dlg = AISettingsDialog(self, self.store.ai, self.store.ai_profiles(),
                               self.store.active_ai_id())
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.store.replace_ai_profiles(dlg.all_profiles(), dlg.active_id())
            for page in self.pages.values():
                page.refresh_ai_profiles()
                page.apply_ai_state()
            count = len(self.store.ai_profiles())
            filled = bool((self.store.ai.get("base_url") or "").strip())
            self.toast(
                f"已保存 {count} 套大模型配置" if filled
                else f"已保存 {count} 套大模型配置 · 当前模型未填写接口地址，自然语言指令区已置灰", 6000
            )
            oplog.write("local", "设置", "保存 AI 大模型配置", f"{count} 套")
            self._refresh_status()

    # ------------------------------------------------------------------ MCP 服务
    def _init_mcp(self) -> None:
        cfg = self.store.data.get("mcp") or {}
        if cfg.get("enabled"):
            self._apply_mcp(cfg)

    def _apply_mcp(self, cfg: dict) -> None:
        if self.mcp_server is not None:
            try:
                self.mcp_server.stop()
            except Exception:
                pass
            self.mcp_server = None
        if not cfg.get("enabled"):
            return
        import secrets
        host = cfg.get("host") or "127.0.0.1"
        port = int(cfg.get("port") or 18765)
        token = cfg.get("token") or ""
        # 强制令牌：留空时自动生成随机令牌并回写配置，避免无鉴权命令执行
        if not token:
            token = secrets.token_hex(24)
            cfg["token"] = token
            data = getattr(self.store, "data", None)
            if isinstance(data, dict):
                mcp_cfg = data.get("mcp")
                if not isinstance(mcp_cfg, dict):
                    mcp_cfg = {}
                    data["mcp"] = mcp_cfg
                mcp_cfg["token"] = token
                try:
                    self.store.save()
                except Exception:
                    pass
            self.toast("MCP 访问令牌原为空，已自动生成并写入配置，请在 MCP 设置中查看", 6000)
        srv = McpServer(self.mcp_backend, host, port, token,
                        permissions=set(cfg.get("permissions") or ()),
                        allow_lan_http=bool(cfg.get("allow_lan_http")))
        srv.on_security_alert = lambda text: QTimer.singleShot(
            0, lambda: self.toast(f"MCP 安全告警：{text}", 8000, error=True))
        try:
            srv.start()
            self.mcp_server = srv
        except OSError as exc:
            self.toast(f"MCP 服务启动失败：{exc}", 6000, error=True)

    def _mcp_endpoint(self) -> str:
        if self.mcp_server is not None and self.mcp_server.running:
            return self.mcp_server.url
        return ""

    def _mcp_status_text(self) -> str:
        if self.mcp_server is not None and self.mcp_server.running:
            return (f"运行中：{self.mcp_server.url}"
                    f"（{'有令牌保护' if self.mcp_server.token else '无令牌保护'}）")
        return "未运行"

    def open_mcp_dialog(self) -> None:
        cfg = self.store.data.get("mcp") or {}
        dlg = McpDialog(self, cfg, self._mcp_status_text(), self._mcp_endpoint())
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                new_cfg = dlg.config()
            except ValueError as exc:
                QMessageBox.warning(self, "MCP 设置无效", str(exc))
                return
            self.store.data["mcp"] = new_cfg
            self.store.save()
            self._apply_mcp(new_cfg)
            self.toast(f"MCP 服务配置已保存（{'已启用' if new_cfg['enabled'] else '已停用'}）")
            oplog.write("local", "设置", "MCP 服务",
                        f"enabled={new_cfg['enabled']} {new_cfg['host']}:{new_cfg['port']}")

    def import_xts(self) -> None:
        """从 Xshell 导出的 .xts / .xsh 会话导入服务器配置。"""
        path, _ = QFileDialog.getOpenFileName(
            self, "导入 Xshell 会话", "",
            "Xshell 会话备份 (*.xts);;Xshell 单个会话 (*.xsh);;所有文件 (*.*)")
        if not path:
            return
        try:
            result = xts_import.parse_xts(path)
        except Exception as exc:
            QMessageBox.warning(self, "导入失败", f"无法解析该会话文件：\n{exc}")
            return
        if not result.importable:
            QMessageBox.information(self, "导入 Xshell 会话", "文件里没有找到可用的服务器会话。")
            return
        new_count = xts_import.count_new(self.store, result.servers)
        groups_text = "、".join(result.groups[:5]) + (" 等" if len(result.groups) > 5 else "")
        detail = (
            f"文件：{Path(path).name}\n"
            f"会话：{result.total_sessions} 个，其中可导入 {result.importable} 台"
            f"（重复 {result.skipped_duplicate}，无效 {result.skipped_invalid}）\n"
            f"分组：{groups_text}\n"
            f"将新增：{new_count} 台（已有服务器不覆盖）\n\n"
        )
        if result.password_encrypted:
            detail += "Xshell 密码是加密保存的，无法还原；导入后首次登录时会提示输入，勾选记住即可。\n\n"
        detail += "确认导入？"
        answer = QMessageBox.question(self, "导入 Xshell 会话", detail,
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.Yes)
        if answer != QMessageBox.StandardButton.Yes:
            return
        added, skipped = xts_import.merge_into(self.store, result.servers)
        self.refresh_tree()
        self.toast(f"已从 {Path(path).name} 导入 {added} 台服务器"
                   + (f"，跳过 {skipped} 台已存在" if skipped else ""))
        oplog.write("local", "设置", "导入 Xshell 会话",
                    f"file={Path(path).name} added={added} skipped={skipped}")

    def open_config(self) -> None:
        self._open_path(self.store.path)

    def open_log_dir(self) -> None:
        path = oplog.log_dir()
        try:
            path.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        self._open_path(path)

    def help_doc(self) -> None:
        HelpDialog(self).exec()

    def set_ui_theme(self, name: str, from_config: bool = False) -> None:
        key = theme.normalize(name)
        if not from_config:
            self.store.set_ui_theme(key)
        theme.apply_theme(QApplication.instance(), key)
        for k, act in getattr(self, "_theme_actions", {}).items():
            act.setChecked(k == key)
        self.refresh_tree()
        self._refresh_status()
        self._refresh_welcome_theme()
        self.toast(f"界面风格：{theme.theme_label(key)}")
        oplog.write("local", "设置", "切换界面风格", theme.theme_label(key))

    def sponsor(self) -> None:
        SponsorDialog(self).exec()

    # ------------------------------------------------------------------ 视图
    def _build_fullscreen_bar(self) -> None:
        """全屏时鼠标贴到屏幕最上方，从顶边滑出「退出全屏」按钮。

        用 90ms 轮询光标位置而不是靠 mouseMoveEvent：全屏时鼠标绝大多数时间停在
        子控件（终端 / 输入框）上，主窗口收不到移动事件，轮询才不会漏掉。
        """
        self._was_maximized = False
        self._fs_shown = False
        btn = QPushButton("退出全屏", self)
        btn.setObjectName("fullscreenExit")
        btn.setFixedSize(126, 34)
        btn.setToolTip("退出全屏（也可按 Esc 或 F11）")
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(self.toggle_fullscreen)
        btn.hide()
        self._fs_btn = btn

        anim = QPropertyAnimation(btn, b"pos", self)
        anim.setDuration(150)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.finished.connect(self._on_fs_anim_finished)
        self._fs_anim = anim

        self._fs_timer = QTimer(self)
        self._fs_timer.setInterval(90)
        self._fs_timer.timeout.connect(self._watch_fullscreen_pointer)

    def _fs_pos(self, shown: bool) -> QPoint:
        """按钮停在窗口右上角：显示时贴着顶边，隐藏时整个滑到窗口外。"""
        x = max(8, self.width() - self._fs_btn.width() - 18)
        y = 0 if shown else -self._fs_btn.height() - 2
        return QPoint(x, y)

    def _show_fs_btn(self) -> None:
        if self._fs_shown:
            return
        self._fs_shown = True
        self._fs_anim.stop()
        self._fs_btn.move(self._fs_pos(False))
        self._fs_btn.show()
        self._fs_btn.raise_()
        self._fs_anim.setStartValue(self._fs_pos(False))
        self._fs_anim.setEndValue(self._fs_pos(True))
        self._fs_anim.start()

    def _hide_fs_btn(self) -> None:
        if not self._fs_shown:
            return
        self._fs_shown = False
        self._fs_anim.stop()
        self._fs_anim.setStartValue(self._fs_btn.pos())
        self._fs_anim.setEndValue(self._fs_pos(False))
        self._fs_anim.start()

    def _on_fs_anim_finished(self) -> None:
        if not self._fs_shown:
            self._fs_btn.hide()

    def _watch_fullscreen_pointer(self) -> None:
        if not self.isFullScreen():
            self._fs_timer.stop()
            self._fs_shown = False
            self._fs_anim.stop()
            self._fs_btn.hide()
            return
        p = self.mapFromGlobal(QCursor.pos())
        h = self._fs_btn.height()
        over_btn = (-4 <= p.y() <= h + 6
                    and -4 <= p.x() - self._fs_btn.x() <= self._fs_btn.width() + 4)
        if p.y() <= 6 or (self._fs_shown and over_btn):
            self._show_fs_btn()
        elif self._fs_shown and p.y() > h + 26:
            self._hide_fs_btn()

    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self._fs_timer.stop()
            self._fs_shown = False
            self._fs_anim.stop()
            self._fs_btn.hide()
            # 还原时不要走「先按全屏尺寸回到普通窗口、再最大化」那条路：
            # 中间那一帧看起来像窗口突然被放大。直接一次性切状态。
            state = self.windowState() & ~Qt.WindowFullScreen
            if self._was_maximized:
                scr = self.screen()
                if scr is not None:
                    # 先把尺寸摆到最大化应有的位置，切状态时就不会有跳变
                    self.setGeometry(scr.availableGeometry())
                state |= Qt.WindowMaximized
            self.setWindowState(state)
            self.toast("已退出全屏")
            return
        self._was_maximized = self.isMaximized()
        self.showFullScreen()
        self._fs_timer.start()
        self.toast("全屏模式 · 鼠标移到屏幕最上方可滑出「退出全屏」按钮", 4000)

    def _focus_current(self, which: str) -> None:
        page = self.tabs.currentWidget()
        if hasattr(page, "toggle_focus"):
            page.toggle_focus(which)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape and self.isFullScreen():
            self.toggle_fullscreen()
            return
        super().keyPressEvent(event)

    def _open_path(self, path) -> None:
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(path))  # noqa: S606
            else:
                subprocess.Popen(["xdg-open", str(path)])  # noqa: S603
        except Exception as exc:
            QMessageBox.warning(self, "打开失败", str(exc))

    def about(self) -> None:
        QMessageBox.information(
            self,
            "关于 MyAIShell",
            "MyAIShell 服务器与网络管理系统\n"
            f"版本 {APP_VERSION}\n\n"
            "· SSH 命令行（持久会话、Tab 路径补全、ANSI 着色）\n"
            "· AI 大模型自然语言运维代理（只读自动执行，写操作需确认）\n"
            "· SFTP 文件管理与拖拽传输、Windows 远程桌面\n\n"
            "开发者：张静思\n"
            "邮箱：JasonVibe@163.com",
        )

    # ------------------------------------------------------------------ 树交互
    def _selected_server(self) -> dict | None:
        item = self.tree.currentItem()
        if not item or item.data(0, ROLE_KIND) != "server":
            return None
        return self.store.get(item.data(0, ROLE_DATA))

    def _tree_activated(self, item: QTreeWidgetItem, _col: int) -> None:
        kind = item.data(0, ROLE_KIND)
        if kind == "server":
            self.open_server(item.data(0, ROLE_DATA))
        elif kind == "empty":
            self.new_server()
        elif kind in ("group", "root"):
            item.setExpanded(not item.isExpanded())

    def _tree_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        menu = QMenu(self)
        # Shift 多选：右键的那台在选中集合里时，按多选处理，提供「全部打开」。
        selected = [
            it for it in self.tree.selectedItems()
            if it.data(0, ROLE_KIND) == "server"
        ]
        multi = (
            item is not None
            and item.data(0, ROLE_KIND) == "server"
            and item in selected
            and len(selected) > 1
        )
        if multi:
            sids = [it.data(0, ROLE_DATA) for it in selected]
            menu.addAction(f"全部打开（{len(sids)} 台）", lambda: self._open_servers(sids))
            menu.addSeparator()
            menu.addAction("连接（仅这一台）", lambda: self.open_server(item.data(0, ROLE_DATA)))
        elif item and item.data(0, ROLE_KIND) == "server":
            sid = item.data(0, ROLE_DATA)
            menu.addAction("连接", lambda: self.open_server(sid))
            menu.addAction("编辑", lambda: self.edit_server(sid))
            menu.addAction("复制一条", lambda: self.duplicate_server(sid))
            menu.addSeparator()
            menu.addAction("删除", lambda: self.delete_server(sid))
        elif item and item.data(0, ROLE_KIND) == "group":
            g = item.data(0, ROLE_DATA)
            menu.addAction("在此分组新建连接", lambda: self.new_server(g))
        else:
            menu.addAction("新建连接", self.new_server)
            menu.addAction("新建分组", self.new_group)
            menu.addSeparator()
            menu.addAction("导入 Xshell 会话（.xts）", self.import_xts)
            menu.addAction("打开配置文件", self.open_config)
            menu.addAction("重新加载配置", lambda: (self.store.load(), self.refresh_tree()))
        self._popup_menu(menu, self.tree.viewport().mapToGlobal(pos))

    def edit_server(self, sid: str) -> None:
        srv = self.store.get(sid)
        if not srv:
            return
        dlg = ServerDialog(self, srv, self.store.groups(), self.store)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            data = getattr(dlg, "result_server", None)
            if data:
                data["id"] = sid
                saved = self.store.upsert(data)
                self.refresh_tree()
                page = self.pages.get(sid)
                if page is not None:
                    # 关键：把新配置推进已打开的页面，否则它还在用旧密码
                    page.apply_server(saved)
                    if data.get("name"):
                        idx = self.tabs.indexOf(page)
                        if idx >= 0:
                            self.tabs.setTabText(idx, data["name"])
                    if not page.connected:
                        page.connect_server()      # 没连上就立刻按新配置重连
                        self.toast("已保存，正在按新配置重连", 4000)
                    else:
                        self.toast("已保存，重新连接后生效", 5000)

    def duplicate_server(self, sid: str) -> None:
        srv = self.store.get(sid)
        if not srv:
            return
        srv = dict(srv)
        srv.pop("id", None)
        srv["name"] = srv["name"] + " 副本"
        self.store.upsert(srv)
        self.refresh_tree()

    def delete_server(self, sid: str) -> None:
        srv = self.store.get(sid)
        if not srv:
            return
        ret = QMessageBox.question(
            self, "删除连接", f"确定删除连接「{srv['name']}」？\n（只删除本地记录，不影响服务器）",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ret == QMessageBox.Yes:
            self.store.delete(sid)
            if sid in self.pages:
                self._close_by_key(sid)
            self.refresh_tree()

    # ------------------------------------------------------------------ 标签页
    def open_server(self, sid: str, server: dict | None = None) -> None:
        srv = server if server is not None else self.store.get(sid)
        if not srv:
            QMessageBox.warning(self, "提示", "连接信息不存在，可能已被外部修改，请刷新。")
            return
        # 记入最近会话（本机命令行等临时会话由 store 内部忽略）
        self.store.touch_recent(sid)
        if sid in self.pages:
            page = self.pages[sid]
            # 页面里存的是打开时的快照：编辑改过密码/端口后必须同步，
            # 否则双击只会拿旧密码重连，表现成「测试能通、登录失败」。
            if page.apply_server(srv):
                idx = self.tabs.indexOf(page)
                if idx >= 0 and srv.get("name"):
                    self.tabs.setTabText(idx, srv["name"])
                self.refresh_tree()
            self.tabs.setCurrentWidget(page)
            if not page.connected:
                page.connect_server()
            return
        page = SessionPage(srv, self.store, self)
        # 批量执行要知道当前打开了哪些会话；用回调取实时列表，不缓存
        page.batch_source = lambda: list(self.pages.values())
        page.message.connect(lambda m: self.toast(m, 5000))
        if hasattr(page, "state_changed"):
            page.state_changed.connect(self._on_page_state)
        page.closed.connect(lambda k: None)
        self.pages[sid] = page
        idx = self.tabs.addTab(page, srv["name"])
        # Windows 类型允许端口留空，此时显示实际会用的远程桌面端口，不出现 :0
        kind = str(srv.get("system") or "").lower()
        port = int(srv.get("port") or 0) or (3389 if kind == "windows" else 22)
        self.tabs.setTabToolTip(idx, f"{srv['username']}@{srv['host']}:{port}")
        self.tabs.setCurrentIndex(idx)
        if self.tabs.count() > 1 and self.tabs.widget(0) is self.welcome:
            self.tabs.removeTab(0)
        self.refresh_tree()
        self._refresh_status()

    def _open_servers(self, sids: list[str]) -> None:
        """右键「全部打开」：去重后依次连接，执行前复核服务器仍存在且未连接。"""
        if getattr(self, "_batch_open_pending", None) is None:
            self._batch_open_pending = set()
        pending = self._batch_open_pending
        ordered: list[str] = []
        for sid in sids:
            if sid not in pending:
                pending.add(sid)
                ordered.append(sid)
        if not ordered:
            return

        def open_one(sid: str):
            pending.discard(sid)
            if not self.isVisible() or self.store.get(sid) is None:
                return
            page = self.pages.get(sid)
            if page is not None and getattr(page, "connected", False):
                return
            self.open_server(sid)

        for n, sid in enumerate(ordered):
            QTimer.singleShot(n * 250, lambda s=sid: open_one(s))
        self.toast(f"正在依次打开 {len(ordered)} 台服务器…", 3000)

    def _duplicate_tab(self, index: int) -> None:
        """「复制标签」：用相同服务器再开一个独立会话，并进入源会话当前目录。

        复制出来的是临时会话（不写进服务器列表、不记最近会话），用独立 key 存进
        ``self.pages``，这样同一台服务器可以同时开多个标签、各自独立 cd。
        """
        if not (0 <= index < self.tabs.count()):
            return
        src = self.tabs.widget(index)
        if not isinstance(src, SessionPage):
            return
        srv = dict(src.server)
        cwd = ""
        sess = getattr(src, "session", None)
        if getattr(src, "connected", False) and sess is not None:
            cwd = str(getattr(sess, "cwd", "") or "")

        # 独立 key：原 id 保住 store 关联，但 pages 里必须是新键，否则会命中
        # open_server 的「已打开就切过去」而复用旧标签。
        base = str(src.key or srv.get("host") or "server")
        new_key = f"dup:{base}:{uuid.uuid4().hex[:8]}"
        srv["id"] = new_key
        # 标签标题与原会话保持一致（用户要求不带「副本」后缀）；区分靠标签顺序，
        # 临时副本的本质不变：独立 key、不写凭据、不记最近会话。
        srv["name"] = str(srv.get("name") or base)

        # 目录用 shlex.quote 转义，路径含空格/引号也能正确 cd；失败只是没切过去，
        # 不影响新会话的正常连接。
        startup = f"cd -- {shlex.quote(cwd)}" if cwd else ""

        if new_key in self.pages:
            return
        page = SessionPage(srv, self.store, self)
        page.batch_source = lambda: list(self.pages.values())
        page.message.connect(lambda m: self.toast(m, 5000))
        if hasattr(page, "state_changed"):
            page.state_changed.connect(self._on_page_state)
        page._startup_cmd = startup
        page.ephemeral = True          # 临时副本：不写凭据、不记最近会话
        self.pages[new_key] = page
        idx = self.tabs.addTab(page, srv["name"])
        kind = str(srv.get("system") or "").lower()
        port = int(srv.get("port") or 0) or (3389 if kind == "windows" else 22)
        self.tabs.setTabToolTip(idx, f"{srv.get('username', '')}@{srv.get('host', '')}:{port}")
        self.tabs.setCurrentIndex(idx)
        if self.tabs.count() > 1 and self.tabs.widget(0) is self.welcome:
            self.tabs.removeTab(0)
        page.connect_server()
        if cwd:
            self.toast(f"已复制标签，正在进入原目录 {cwd}", 3500)
        else:
            self.toast("已复制标签，正在连接", 3500)

    # ------------------------------------------------------------ 本机命令行
    def open_local_session(self) -> None:
        """工具菜单「本机命令行窗口」：像连接服务器一样，在当前窗口里直接开一个本机命令行标签页。

        不另起新窗口、也不整程序重拉。命令以本进程当前权限执行；若需要管理员权限，
        请以「以管理员身份运行」启动本程序，本会话标签页会随之获得管理员权限。
        """
        from .local_session import is_admin

        if not is_admin():
            self.toast(
                "本机命令以当前用户权限执行；如需管理员权限，请右键本程序选"
                "「以管理员身份运行」后重试本菜单项。", 6000)
        self._open_local_page()

    def _open_local_page(self) -> None:
        import getpass

        local_srv = {
            "id": "local",
            "name": "本机命令行",
            "system": "local",
            "host": os.environ.get("COMPUTERNAME", "localhost"),
            "username": getpass.getuser(),
            "port": 0,
            "password": "",
            "remember": False,
            "group": "本机",
        }
        self.open_server("local", local_srv)

    def _close_tab(self, index: int) -> None:
        w = self.tabs.widget(index)
        if isinstance(w, SessionPage):
            self._close_by_key(w.key)
        else:
            self.tabs.removeTab(index)

    def _close_by_key(self, key: str) -> None:
        page = self.pages.pop(key, None)
        if page is None:
            return
        page.shutdown()
        idx = self.tabs.indexOf(page)
        if idx >= 0:
            self.tabs.removeTab(idx)
        page.deleteLater()
        if self.tabs.count() == 0:
            self.welcome = self._welcome_widget()
            self.tabs.welcome_widget = self.welcome
            self.tabs.addTab(self.welcome, "欢迎")
        self.refresh_tree()
        self._refresh_status()

    def closeEvent(self, event):  # noqa: N802
        busy = [p for p in self.pages.values() if p.connected]
        if busy:
            ret = QMessageBox.question(
                self, "退出", f"还有 {len(busy)} 个会话处于连接状态，确定退出？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            )
            if ret != QMessageBox.Yes:
                event.ignore()
                return
        for page in list(self.pages.values()):
            try:
                page.shutdown()
            except Exception:
                pass
        if self.mcp_server is not None:
            try:
                self.mcp_server.stop()
            except Exception:
                pass
        event.accept()
