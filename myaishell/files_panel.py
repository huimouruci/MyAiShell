"""文件管理面板：左侧本地、右侧远程，支持上传 / 下载 / 新建 / 删除 / 重命名。

拖拽的四种走法（都在这一层收口）：

  * 资源管理器 → 远程栏 = 上传到当前远程目录（文件夹也行）
  * 本地面板 → 远程栏 = 上传
  * 远程栏 → 本地面板 = 下载
  * 远程栏 → 资源管理器 = 先下载到临时暂存目录，再把文件交给系统拖放
    （超过 64 MB 不这么做，太慢，提示改用「下载」按钮）

Windows 主机的路径是 ``\\\\主机\\C$\\Users``，Linux 是 ``/root``，所以远程路径
的拼接统一走 :class:`_Paths` 适配器，而不是到处写 posixpath。
"""
from __future__ import annotations

import os
import posixpath
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QMimeData, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import oplog
from .theme import DANGER, MUTED, OK
from .worker import BackgroundTask

REMOTE_MIME = "application/x-myshell-remote"   # 远程栏拖出的内部格式：远程路径
DRAG_OUT_LIMIT = 64 * 1024 * 1024              # 拖到资源管理器的体积上限
TRANSFER_STALL_SEC = 180                       # 进度超过此秒数无变化判定卡死，看门狗强制复位


def human_size(n: int) -> str:
    if n is None:
        return ""
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(n)
    for u in units:
        if size < 1024 or u == units[-1]:
            return f"{size:.0f} {u}" if u == "B" else f"{size:.1f} {u}"
        size /= 1024
    return f"{n} B"


def fmt_time(ts_ms: float) -> str:
    if not ts_ms:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts_ms / 1000))


def safe_local_name(name: str) -> str:
    """把远端文件名净化成可安全用作本地文件名的形式。

    远端文件名完全由服务器决定，可能是 `..\\..\\x`、`C:\\...` 或 UNC `\\\\server\\share\\x`。
    POSIX basename 不把反斜杠当分隔符，拼到本地（Windows ntpath）就会逃逸下载目录。
    这里同时按 / 与 \\ 取末段，并拒绝盘符、UNC、`.`/`..` 与控制字符。
    """
    s = str(name or "").replace("\x00", "")
    s = s.replace("\\", "/")                      # 反斜杠一律视作路径分隔符
    s = s.rsplit("/", 1)[-1]                       # 取末段，等价于同时剥离 / 与 \\
    s = s.strip().strip(".")
    s = re.sub(r'[<>:"|?*\x00-\x1f]', "_", s)      # Windows 非法字符 + 控制字符
    return s or "download"


def safe_remote_name(name: str) -> bool:
    """远程新建/重命名时的名称校验：禁止路径分隔符与相对跳转。"""
    s = str(name or "").strip()
    if not s or s in (".", "..") or "/" in s or "\\" in s or "\x00" in s:
        return False
    if "\n" in s or "\r" in s:
        return False
    return True


def safe_local_target(local_dir: str, remote_name: str) -> str:
    """生成下载目标绝对路径；解析后逃逸本地目录时直接拒绝，不再回退到未校验路径。"""
    name = safe_local_name(remote_name)
    base = os.path.realpath(local_dir)
    target = os.path.realpath(os.path.join(base, name))
    try:
        inside = os.path.commonpath([base, target]).lower() == base.lower()
    except ValueError:       # Windows 上 base / target 分属不同盘符
        inside = False
    if not inside:
        raise ValueError(f"下载目标逃逸本地目录，已拒绝：{remote_name!r}")
    return target


class _Paths:
    """远程路径风格适配：Linux 走 posixpath，Windows 用会话自带的 join/dirname。"""

    def __init__(self, sess):
        self.sess = sess

    def join(self, base: str, name: str) -> str:
        sess = self.sess
        if sess is not None and hasattr(sess, "join"):
            return sess.join(base, name)
        return posixpath.join(base, name)

    def basename(self, path: str) -> str:
        sess = self.sess
        if sess is not None and hasattr(sess, "basename"):
            return sess.basename(path)
        return posixpath.basename(path)

    def dirname(self, path: str) -> str:
        sess = self.sess
        if sess is not None and hasattr(sess, "dirname"):
            return sess.dirname(path)
        return posixpath.dirname(path) or "/"

    def parent(self, path: str) -> str:
        """「上级」按钮用：到顶了就原地不动。"""
        up = self.dirname(path)
        return up or path


class _DropTree(QTreeWidget):
    """支持接收外部拖入、并把内部条目拖出去的树。"""

    files_dropped = Signal(list)      # 拖进来的本地路径
    drag_out = Signal(list)           # 拖出去的远程条目 [(path, is_dir)]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.allow_drop = False
        self.allow_drag = False
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDropIndicatorShown(True)

    # ---- 拖入 ----
    def _mime_ok(self, mime) -> bool:
        return bool(mime.hasUrls() or mime.hasFormat(REMOTE_MIME))

    def dragEnterEvent(self, event):  # noqa: N802
        if self.allow_drop and self._mime_ok(event.mimeData()):
            event.setDropAction(Qt.CopyAction)
            event.accept()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):  # noqa: N802
        if self.allow_drop and self._mime_ok(event.mimeData()):
            event.setDropAction(Qt.CopyAction)
            event.accept()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event):  # noqa: N802
        if self.allow_drop and event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if paths:
                event.setDropAction(Qt.CopyAction)
                event.accept()
                self.files_dropped.emit(paths)
                return
        event.ignore()

    # ---- 拖出 ----
    def startDrag(self, actions):  # noqa: N802
        if not self.allow_drag:
            return
        items = [(it.data(0, Qt.UserRole), bool(it.data(1, Qt.UserRole))) for it in self.selectedItems()]
        items = [(p, d) for p, d in items if p]
        if items:
            self.drag_out.emit(items)


class _Pane(QWidget):
    """一个文件列表（本地或远程）。"""

    activated = Signal(str, bool)      # path, is_dir
    double_clicked = Signal(str, bool)

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.title = QLabel(title)
        self.title.setProperty("role", "title")
        self.path_edit = QLineEdit()
        self.path_edit.returnPressed.connect(self._on_path)
        self.btn_up = QPushButton("上级")
        self.btn_up.setProperty("flat", True)
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.setProperty("flat", True)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        top.addWidget(self.title)
        top.addWidget(self.path_edit, 1)
        top.addWidget(self.btn_up)
        top.addWidget(self.btn_refresh)

        self.tree = _DropTree()
        self.tree.setHeaderLabels(["名称", "大小", "修改时间", "权限"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setUniformRowHeights(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for i, w in ((1, 80), (2, 130), (3, 90)):
            self.tree.header().setSectionResizeMode(i, QHeaderView.Fixed)
            self.tree.setColumnWidth(i, w)
        self.tree.itemDoubleClicked.connect(self._on_double)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addLayout(top)
        layout.addWidget(self.tree, 1)

        self._on_path_cb = None

    def set_path_text(self, text: str) -> None:
        self.path_edit.setText(text)

    def _on_path(self) -> None:
        if self._on_path_cb:
            self._on_path_cb(self.path_edit.text().strip())

    def bind_path(self, cb) -> None:
        self._on_path_cb = cb

    def _on_double(self, item: QTreeWidgetItem, _col: int) -> None:
        self.double_clicked.emit(item.data(0, Qt.UserRole), bool(item.data(1, Qt.UserRole)))

    def selected(self) -> list[tuple[str, bool]]:
        out = []
        for item in self.tree.selectedItems():
            out.append((item.data(0, Qt.UserRole), bool(item.data(1, Qt.UserRole))))
        return out

    def current_dir(self) -> str:
        return self.path_edit.text().strip()


class FilePanel(QWidget):
    """本地 / 远程双栏文件传输面板。"""

    status = Signal(str)
    IDLE_TIP = "双击目录进入，双击文件下载到本地当前目录；可多选后批量上传 / 下载；也可以直接把文件拖进来。"

    def __init__(self, session_getter, parent=None):
        super().__init__(parent)
        self._session = session_getter
        self._task = None
        # 传输任务单独存一份：_task 会被目录列举 / mkdir / 删除等后台任务覆盖，
        # 进度回调用的正是 self._task.bridge，切一次标签就发错对象、进度条冻结。
        self._transfer_task = None
        self._transfer_gen = 0      # 每次传输自增；旧任务的回调代次不符一律丢弃
        self.local_path = str(Path.home())
        self.remote_path = "."
        self._busy = False
        self._job: dict = {}
        self._last_emit = 0.0
        self._loaded_for = ""       # 远程栏当前已加载完成的目录，用于避免重复刷新
        # 私有随机暂存目录（0700），避免同机其他用户抢建符号链接 / 替换待上传内容
        self._staging = tempfile.mkdtemp(prefix="myshell_drag_")
        staging = self._staging
        self.destroyed.connect(lambda *_: shutil.rmtree(staging, ignore_errors=True))
        self._transfer_cooldown_until = 0.0
        # 卡死兜底：线程已结束但 _busy 没清（如 done/failed 信号没送达）时强制复位
        self._watch = QTimer(self)
        self._watch.setInterval(1000)
        self._watch.timeout.connect(self._check_transfer_health)

        self.local = _Pane("本地")
        self.remote = _Pane("远程")
        self.local.bind_path(self._goto_local)
        self.remote.bind_path(self._goto_remote)
        self.local.double_clicked.connect(self._local_open)
        self.remote.double_clicked.connect(self._remote_open)
        self.local.btn_up.clicked.connect(lambda: self._goto_local(str(Path(self.local_path).parent)))
        self.local.btn_refresh.clicked.connect(lambda: self._goto_local(self.local_path))
        self.remote.btn_up.clicked.connect(self._go_up_remote)
        self.remote.btn_refresh.clicked.connect(lambda: self._goto_remote(self.remote_path))

        self.btn_upload = QPushButton("上传 →")
        self.btn_download = QPushButton("← 下载")
        self.btn_mkdir = QPushButton("新建目录")
        self.btn_rename = QPushButton("重命名")
        self.btn_delete = QPushButton("删除")
        self.btn_upload.setProperty("accent", True)
        for b in (self.btn_upload, self.btn_download, self.btn_mkdir, self.btn_rename):
            b.setMinimumWidth(96)
        self.btn_delete.setProperty("danger", True)
        self.btn_upload.clicked.connect(self.upload_selected)
        self.btn_download.clicked.connect(self.download_selected)
        self.btn_mkdir.clicked.connect(self.mkdir_remote)
        self.btn_rename.clicked.connect(self.rename_remote)
        self.btn_delete.clicked.connect(self.delete_remote)

        mid = QVBoxLayout()
        mid.setContentsMargins(6, 0, 6, 0)
        mid.setSpacing(8)
        mid.addStretch(1)
        for b in (self.btn_upload, self.btn_download):
            mid.addWidget(b)
        mid.addSpacing(14)
        for b in (self.btn_mkdir, self.btn_rename, self.btn_delete):
            mid.addWidget(b)
        mid.addStretch(1)
        mid_host = QWidget()
        mid_host.setLayout(mid)

        split = QSplitter(Qt.Horizontal)
        split.addWidget(self.local)
        split.addWidget(mid_host)
        split.addWidget(self.remote)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(2, 1)
        split.setSizes([520, 110, 520])

        self.progress = QProgressBar()
        self.progress.setObjectName("fileProgress")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(True)
        self.progress.setMinimumWidth(240)
        self.progress.setVisible(False)
        self.tip = QLabel(self.IDLE_TIP)
        self.tip.setStyleSheet(f"color:{MUTED};")

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 2, 0, 0)
        bottom.addWidget(self.tip, 1)
        bottom.addWidget(self.progress, 0)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        layout.addWidget(split, 1)
        layout.addLayout(bottom)

        # 拖拽接线
        self.remote.tree.allow_drop = True
        self.remote.tree.allow_drag = True
        self.local.tree.allow_drop = True
        self.remote.tree.files_dropped.connect(self._on_drop_files)
        self.local.tree.files_dropped.connect(self._on_drop_on_local)
        self.remote.tree.drag_out.connect(self._start_remote_drag)
        self.setAcceptDrops(True)
        self._goto_local(self.local_path)

    # ------------------------------------------------------------ 路径适配
    def _p(self) -> _Paths:
        return _Paths(self._session())

    def _go_up_remote(self) -> None:
        self._goto_remote(self._p().parent(self.remote_path))

    # ------------------------------------------------------------ 本地列表
    def _goto_local(self, path: str) -> None:
        try:
            p = Path(path).expanduser()
            entries = sorted(
                os.scandir(p), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower())
            )
        except Exception as exc:
            self.status.emit(f"本地目录无效：{exc}")
            return
        self.local_path = str(p)
        self.local.set_path_text(self.local_path)
        tree = self.local.tree
        tree.clear()
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
                is_dir = e.is_dir(follow_symlinks=False)
                size = 0 if is_dir else st.st_size
                item = QTreeWidgetItem([("📁 " if is_dir else "📄 ") + e.name, "" if is_dir else human_size(size), fmt_time(st.st_mtime * 1000), ""])
                item.setData(0, Qt.UserRole, e.path)
                item.setData(1, Qt.UserRole, is_dir)
            except OSError:
                continue
            tree.addTopLevelItem(item)

    def _local_open(self, path: str, is_dir: bool) -> None:
        if is_dir:
            self._goto_local(path)
        else:
            self._transfer([(path, self._p().join(self.remote_path, os.path.basename(path)))], upload=True)

    # ------------------------------------------------------------ 远程列表
    def _goto_remote(self, path: str) -> None:
        sess = self._session()
        if sess is None:
            return
        path = (path or ".").strip()
        self.remote.set_path_text(path)
        task = BackgroundTask(sess.listdir, path)
        self._task = task

        def ok(entries):
            self.remote_path = path
            self._loaded_for = path
            self.remote.set_path_text(path)
            tree = self.remote.tree
            tree.clear()
            for e in entries:
                prefix = "📁 " if e["is_dir"] else ("🔗 " if e["is_link"] else "📄 ")
                item = QTreeWidgetItem(
                    [prefix + e["name"], "" if e["is_dir"] else human_size(e["size"]), fmt_time(e["mtime"]), e["perm"][1:]]
                )
                item.setData(0, Qt.UserRole, e["path"])
                item.setData(1, Qt.UserRole, e["is_dir"])
                tree.addTopLevelItem(item)
            self.status.emit(f"已加载 {path}（{len(entries)} 项）")

        def fail(msg):
            self.status.emit(f"读取远程目录失败：{msg}")

        task.done.connect(ok)
        task.failed.connect(fail)
        task.start()

    def _remote_open(self, path: str, is_dir: bool) -> None:
        if is_dir:
            self._goto_remote(path)
        else:
            self._transfer([(safe_local_target(self.local_path, self._p().basename(path)), path)], upload=False)

    def follow_shell(self, path: str = "") -> None:
        """把远程栏对齐到命令行当前目录。

        切到「文件」页时调用：进去默认就是命令行所在的文件夹，而不是家目录或上一次
        浏览过的目录。已经在该目录且目录已加载时不重复请求，避免每次切页都闪。

        传输进行中一律不切换：一来新起的 listdir 会和上传/下载抢同一把 SFTP 锁、
        把传输拖到卡死；二来切换会把传输目标目录冲掉。保持用户手动选的目录不动。
        """
        if self._busy:
            return
        target = (path or "").strip()
        if not target or target == "~":
            # 还没拿到绝对路径（刚连上 / 未连接）：交给会话自己兜底，
            # 这里不去查 home_dir，避免和后台传输抢同一把锁把界面卡住
            if not self._session():
                return
            target = "."
        if target == self.remote_path and self._loaded_for == target:
            return
        self._goto_remote(target)

    # ------------------------------------------------------------ 拖拽
    def _clean_staging(self) -> None:
        """清掉本实例私有暂存目录里的遗留文件（目录本身保留）。"""
        try:
            if os.path.isdir(self._staging):
                for name in os.listdir(self._staging):
                    path = os.path.join(self._staging, name)
                    if os.path.isdir(path) and not os.path.islink(path):
                        shutil.rmtree(path, ignore_errors=True)
                    else:
                        os.unlink(path)
        except OSError:
            pass

    def dragEnterEvent(self, event):  # noqa: N802
        if event.mimeData().hasUrls():
            event.setDropAction(Qt.CopyAction)
            event.accept()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event):  # noqa: N802
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if paths:
                event.setDropAction(Qt.CopyAction)
                event.accept()
                self._on_drop_files(paths)
                return
        super().dropEvent(event)

    def _on_drop_files(self, paths: list[str]) -> None:
        """拖进来的本地文件 / 文件夹 → 上传到当前远程目录。"""
        if not paths:
            return
        sess = self._session()
        if sess is None:
            self.status.emit("尚未连接，无法上传")
            return
        if any(os.path.isdir(p) for p in paths) and not self._dir_ok():
            self.status.emit("当前连接不支持整目录上传，请先把文件夹压缩成 zip 再拖进来")
            paths = [p for p in paths if not os.path.isdir(p)]
            if not paths:
                return
        pairs = [(p, self._p().join(self.remote_path, os.path.basename(p.rstrip("\\/")))) for p in paths]
        self._transfer(pairs, upload=True)

    def _on_drop_on_local(self, paths: list[str]) -> None:
        """把远程条目拖到本地栏（内部格式走不到这里，这里兜住外部拖入本地的情况）。"""
        self.status.emit("请把文件拖到右侧「远程」栏上传；拖到本地栏不会上传")

    def _start_remote_drag(self, items: list[tuple[str, bool]]) -> None:
        """远程条目拖出：先准备拖放数据，再交给系统。"""
        sess = self._session()
        if sess is None or not items:
            return
        mime = QMimeData()
        mime.setData(REMOTE_MIME, "\n".join(p for p, _d in items).encode("utf-8"))
        # 额外准备一份本地 URL：拖到资源管理器 / 桌面时才能落地成文件
        files = [(p, d) for p, d in items if not d]
        staged: list[str] = []
        size = self._selection_size(items)
        if files and size and size <= DRAG_OUT_LIMIT:
            os.makedirs(self._staging, exist_ok=True)
            for p, _d in files:
                target = safe_local_target(self._staging, self._p().basename(p))
                try:
                    sess.download(p, target)
                    staged.append(target)
                except Exception as exc:  # noqa: BLE001
                    self.status.emit(f"拖出前下载失败：{exc}")
        if staged:
            mime.setUrls([QUrl.fromLocalFile(p) for p in staged])
        elif files:
            self.status.emit(
                f"这批文件较大（{human_size(size)}），拖到桌面要先下载；"
                "请改用「← 下载」按钮，进度更可靠。")

        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.CopyAction)
        if not staged:
            self.status.emit("已拖出（可拖到右侧远程栏或本地栏）")

    def _selection_size(self, items: list[tuple[str, bool]]) -> int:
        sess = self._session()
        if sess is None:
            return 0
        total = 0
        cache: dict[str, list] = {}
        paths = self._p()
        for path, is_dir in items:
            if is_dir:
                return 0
            folder = paths.dirname(path)
            if folder not in cache:
                try:
                    cache[folder] = sess.listdir(folder)
                except Exception:  # noqa: BLE001
                    cache[folder] = []
            for e in cache[folder]:
                if e["path"] == path:
                    total += int(e["size"] or 0)
                    break
        return total

    # ------------------------------------------------------------ 传输
    def _log(self, action: str, detail: str = "", result: str = "") -> None:
        sess = self._session()
        host = str(getattr(sess, "host", "") or "local")
        try:
            oplog.write(host, "文件", action, detail, result)
        except Exception:
            pass

    def _set_busy(self, busy: bool, text: str = "") -> None:
        self._busy = busy
        for b in (self.btn_upload, self.btn_download, self.btn_mkdir, self.btn_rename, self.btn_delete):
            b.setEnabled(not busy)
        self.progress.setVisible(busy)
        if busy:
            self.progress.setValue(0)
            self.tip.setText(text or "传输中…")
            self.tip.setStyleSheet(f"color:{MUTED};")
        else:
            self._job = {}
            self.tip.setText(self.IDLE_TIP)
            self.tip.setStyleSheet(f"color:{MUTED};")

    def _transfer(self, pairs: list[tuple[str, str]], upload: bool) -> None:
        sess = self._session()
        if sess is None:
            return
        if self._busy:
            QMessageBox.information(self, "提示", "已有传输任务在进行，请稍候。")
            return
        if time.time() < getattr(self, "_transfer_cooldown_until", 0.0):
            QMessageBox.information(self, "提示", "上一任务刚被看门狗复位，请稍候再重试。")
            return
        if not pairs:
            QMessageBox.information(self, "提示", "请先在列表中选择文件。")
            return
        total_files = len(pairs)
        state = {"i": 0, "name": ""}
        self._job = {"upload": upload, "name": os.path.basename(pairs[0][0]), "idx": 1, "count": total_files}
        self._last_emit = 0.0
        # 每次传输一个代次。旧任务的 done/failed/progress/看门狗回调代次不符一律丢弃，
        # 杜绝「切页 / 连续双击 / 看门狗竞态」让旧回调把新任务状态冲乱而卡死或闪退。
        old_task = self._transfer_task
        if old_task is not None:
            try:
                old_task.cancel()
                old_thread = getattr(old_task, "_thread", None)
                if old_thread is not None and old_thread.is_alive() \
                        and old_thread is not threading.current_thread():
                    old_thread.join(timeout=1.0)
            except Exception:
                pass
        self._transfer_gen += 1
        gen = self._transfer_gen
        self._last_progress_ts = time.time()

        def job():
            for idx, (src, dst) in enumerate(pairs, 1):
                state["i"] = idx
                state["name"] = os.path.basename(dst.rstrip("/\\"))
                self._job.update({"name": state["name"], "idx": idx})
                # 上传前先用只读方式预检：正在运行的 exe / 被占用文件在这里就失败，
                # 给出明确原因，不让 paramiko 在深层抛出难懂异常甚至触发崩溃。
                if upload and os.path.isfile(src):
                    try:
                        with open(src, "rb"):
                            pass
                    except OSError as occ:
                        raise OSError(f"无法读取本地文件「{os.path.basename(src)}」：{occ}。若它正在运行（如本程序自身），请先关闭后再传") from occ
                try:
                    if upload:
                        sess.upload(src, dst, progress=lambda done, total: self._on_progress(done, total, idx, total_files, gen))
                    else:
                        sess.download(dst, src, progress=lambda done, total: self._on_progress(done, total, idx, total_files, gen))
                except Exception:
                    # 单个文件失败也要落盘，便于事后定位（如上传正在运行的 exe 被占用）
                    try:
                        from . import syslog
                        syslog.exception("transfer", f"文件传输异常 gen={gen} {src} -> {dst}")
                    except Exception:
                        pass
                    raise
            return f"完成 {total_files} 个文件"

        first = os.path.basename(pairs[0][0].rstrip("/\\"))
        direction = "上传" if upload else "下载"
        detail = f"{total_files} 个 · 首个 {first}"
        self._log(f"{direction}开始", detail)
        try:
            from . import syslog
            syslog.info("transfer", f"{direction}开始 gen={gen}", detail)
        except Exception:
            pass
        self._set_busy(True, ("上传中：" if upload else "下载中：") + first)
        task = BackgroundTask(job)
        self._transfer_task = task          # 独立引用，进度信号只认它，不被切页冲刷
        task.bridge.progress.connect(self._on_file_progress)

        def finish_ok(msg):
            if gen != self._transfer_gen:    # 旧任务回调，忽略
                return
            self._watch.stop()
            self._set_busy(False)
            self.status.emit(msg)
            self._log(f"{direction}完成", f"{total_files} 个", str(msg))
            try:
                from . import syslog
                syslog.info("transfer", f"{direction}完成 gen={gen}", f"{total_files} 个")
            except Exception:
                pass
            if not upload:
                self._goto_local(self.local_path)
            self._goto_remote(self.remote_path)

        def finish_fail(m):
            if gen != self._transfer_gen:
                return
            self._watch.stop()
            self._set_busy(False)
            self.status.emit(f"传输失败：{m}")
            self._log(f"{direction}失败", f"{total_files} 个", str(m))
            try:
                from . import syslog
                syslog.error("transfer", f"{direction}失败 gen={gen}", m)
            except Exception:
                pass
            QMessageBox.warning(self, "传输失败", m)

        task.done.connect(finish_ok)
        task.failed.connect(finish_fail)
        self._watch.start()
        task.start()

    def _on_progress(self, done: int, total: int, idx: int, count: int,
                     gen: int | None = None) -> None:
        # 旧代次的进度直接丢；不校验时（兼容直接调用）沿用当前任务
        if gen is not None and gen != self._transfer_gen:
            return
        pct = int(done * 100 / total) if total else 0
        # 限流：回调极密，80ms 一次足够，避免刷爆界面线程
        now = time.time()
        if pct < 100 and now - getattr(self, "_last_emit", 0.0) < 0.08:
            return
        self._last_emit = now
        self._last_progress_ts = now
        # 只发给传输任务自己；绝不能用 self._task——它会被切页的目录列举覆盖
        task = self._transfer_task
        if task is not None:
            task.bridge.progress.emit((idx, count, pct, done, total))

    def _check_transfer_health(self) -> None:
        """兜底看门狗：只盯当前代次的传输任务。

        两种情况强制复位并提示，避免永久卡在「已有传输任务」：
          1) 后台线程已结束，但 done/failed 信号没送达（忙状态没清）；
          2) 线程还活着但超过 TRANSFER_STALL_SEC 秒没有任何进度（真卡死）。
        正常完成/失败会停表，不会误伤仍在稳定推进的传输。
        """
        if not self._busy:
            self._watch.stop()
            return
        task = self._transfer_task
        thread = getattr(task, "_thread", None) if task is not None else None
        stalled = (time.time() - getattr(self, "_last_progress_ts", time.time())) > TRANSFER_STALL_SEC
        if thread is not None and thread.is_alive():
            if not stalled:
                return
            # 停滞时先取消旧任务并等它真正退出，避免旧任务仍持会话锁时放行新传输
            try:
                task.cancel()
                thread.join(timeout=1.0)
            except Exception:
                pass
            if thread.is_alive():
                return
        self._watch.stop()
        self._set_busy(False)
        self._transfer_cooldown_until = time.time() + 1.0
        reason = "进度长时间无变化" if stalled else "线程已结束"
        try:
            from . import syslog
            syslog.warning("transfer", f"看门狗复位 gen={self._transfer_gen}", reason)
        except Exception:
            pass
        self.status.emit(f"传输中断（{reason}，状态已复位），请重试")

    def _on_file_progress(self, payload) -> None:
        if not (isinstance(payload, tuple) and len(payload) == 5):
            return
        idx, count, pct, done, total = payload
        job = getattr(self, "_job", {}) or {}
        verb = "上传" if job.get("upload") else "下载"
        name = job.get("name") or ""
        self.progress.setValue(pct)
        self.progress.setFormat(f"{pct}%  ({idx}/{count})")
        if total:
            detail = f"{human_size(done)} / {human_size(total)}"
        else:
            detail = human_size(done)
        # 原地改写同一行提示，不追加新行
        self.tip.setText(f"{verb}中：{name}　{detail}　({idx}/{count})")

    def _dir_ok(self) -> bool:
        sess = self._session()
        return bool(sess is not None and getattr(sess, "supports_dir", False))

    def upload_selected(self) -> None:
        items = self.local.selected()
        if not items:
            QMessageBox.information(self, "提示", "请先在左侧选择要上传的文件。")
            return
        pairs = []
        for path, is_dir in items:
            if is_dir and not self._dir_ok():
                self.status.emit(f"暂不支持上传目录：{os.path.basename(path)}（可先在本地打包）")
                continue
            pairs.append((path, self._p().join(self.remote_path, os.path.basename(path.rstrip("\\/")))))
        self._transfer(pairs, upload=True)

    def download_selected(self) -> None:
        items = self.remote.selected()
        if not items:
            QMessageBox.information(self, "提示", "请先在右侧选择要下载的文件。")
            return
        pairs = []
        for path, is_dir in items:
            if is_dir and not self._dir_ok():
                self.status.emit(f"暂不支持下载目录：{self._p().basename(path)}")
                continue
            pairs.append((safe_local_target(self.local_path, self._p().basename(path)), path))
        self._transfer(pairs, upload=False)

    # ------------------------------------------------------------ 远程操作
    def mkdir_remote(self) -> None:
        sess = self._session()
        if sess is None:
            return
        name, ok = QInputDialog.getText(self, "新建目录", f"在 {self.remote_path} 下新建目录：")
        if not ok or not name.strip():
            return
        name = name.strip()
        if not safe_remote_name(name):
            self.status.emit("名称不合法：不能包含 / 或 \\ ，也不能是 . 或 ..")
            return
        target = self._p().join(self.remote_path, name)
        self._log("新建目录", target)
        task = BackgroundTask(sess.mkdir, target)
        self._task = task

        def done(_=None):
            self.status.emit(f"已创建目录 {target}")
            exec_cb = getattr(self, "on_remote_change", None)
            if callable(exec_cb):
                exec_cb()
            self._goto_remote(self.remote_path)

        task.done.connect(done)
        task.failed.connect(lambda m: QMessageBox.warning(self, "创建失败", m))
        task.start()

    def rename_remote(self) -> None:
        sess = self._session()
        items = self.remote.selected()
        if sess is None or not items:
            QMessageBox.information(self, "提示", "请选择一个远程文件再改名。")
            return
        old, _is_dir = items[0]
        base = self._p().basename(old)
        new_name, ok = QInputDialog.getText(self, "重命名", f"{base} 新名称：", text=base)
        if not ok or not new_name.strip():
            return
        if not safe_remote_name(new_name.strip()):
            self.status.emit("名称不合法：不能包含 / 或 \\ ，也不能是 . 或 ..")
            return
        new = self._p().join(self._p().dirname(old), new_name.strip())
        self._log("重命名", f"{old} -> {new}")
        task = BackgroundTask(sess.rename, old, new)
        self._task = task
        task.done.connect(lambda _=None: self._goto_remote(self.remote_path))
        task.failed.connect(lambda m: QMessageBox.warning(self, "重命名失败", m))
        task.start()

    def delete_remote(self) -> None:
        sess = self._session()
        items = self.remote.selected()
        if sess is None or not items:
            QMessageBox.information(self, "提示", "请先选择要删除的远程文件。")
            return
        names = "\n".join(self._p().basename(p) for p, _ in items)
        ret = QMessageBox.warning(
            self, "确认删除", f"将从服务器删除以下 {len(items)} 项：\n\n{names}\n\n此操作不可恢复。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ret != QMessageBox.Yes:
            return
        self._log("删除", " | ".join(names.splitlines())[:300])

        def job():
            for path, is_dir in items:
                sess.remove(path, is_dir)
            return "删除完成"

        task = BackgroundTask(job)
        self._task = task
        task.done.connect(lambda m: (self.status.emit(m), self._goto_remote(self.remote_path)))
        task.failed.connect(lambda m: QMessageBox.warning(self, "删除失败", m))
        task.start()

    def refresh(self) -> None:
        self._goto_local(self.local_path)
        self._goto_remote(self.remote_path)
