"""文件传输进度条：百分比文字必须完整可见（不被 2px 细线样式裁掉）。"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication, QProgressBar  # noqa: E402
from myaishell import theme  # noqa: E402
from myaishell.files_panel import FilePanel  # noqa: E402

app = QApplication.instance() or QApplication([])

# 1) 三套主题：普通进度条仍是 2px 细线，文件进度条必须有足够高度显示文字
for name in theme.THEME_ORDER:
    theme.apply_theme(app, name)
    thin = QProgressBar()
    thin.setRange(0, 100)
    thin.setValue(11)
    thin.setTextVisible(True)
    app.style().polish(thin)
    assert thin.sizeHint().height() <= 4, (name, "thin", thin.sizeHint().height())

    wide = QProgressBar()
    wide.setObjectName("fileProgress")
    wide.setRange(0, 100)
    wide.setValue(11)
    wide.setTextVisible(True)
    app.style().polish(wide)
    assert wide.sizeHint().height() >= 20, (name, "fileProgress", wide.sizeHint().height())

# 2) 文件面板实例：objectName / 最小宽度 / 固定 stretch / 文字可见
theme.apply_theme(app, "dark")
panel = FilePanel(lambda: None)
assert panel.progress.objectName() == "fileProgress"
assert panel.progress.minimumWidth() >= 200
assert panel.progress.isTextVisible()
bottom = panel.layout().itemAt(panel.layout().count() - 1).layout()
assert bottom.itemAt(1).widget() is panel.progress
assert bottom.stretch(1) == 0, "进度条固定宽度，不再与提示文字对半分"

# 3) 进度格式含百分比与文件序号
panel._job = {"upload": True, "name": "download", "idx": 2, "count": 3}
panel._on_file_progress((2, 3, 11, 4718592, 44998656))
fmt = panel.progress.format()
assert "%" in fmt and "2/3" in fmt, fmt

print("ALL OK - 文件传输进度条百分比文字完整可见")
