"""生成标签页关闭按钮的 X 图标：assets/close.png（常规灰）与 assets/close-hover.png（红）。

QSS 的 QTabBar::close-button 只能用图片，没法直接画叉，所以预先生成。
常规色取中性灰（暗/亮主题都可见），悬停色取红色（关闭属于危险操作）。

重跑：
    .venv\\Scripts\\python.exe tools\\make_close_icon.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter, QPen  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SIZE = 14
NORMAL = "#6b7280"      # 中性灰，暗/亮主题均可见
HOVER = "#e5534b"       # 红色（危险）


def paint(color: str) -> QImage:
    img = QImage(SIZE, SIZE, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor(color))
    pen.setWidthF(1.8)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    pad = 3.5
    p.drawLine(QPointF(pad, pad), QPointF(SIZE - pad, SIZE - pad))
    p.drawLine(QPointF(SIZE - pad, pad), QPointF(pad, SIZE - pad))
    p.end()
    return img


def main() -> int:
    _app = QApplication.instance() or QApplication(sys.argv)
    ok = True
    for name, color in (("close.png", NORMAL), ("close-hover.png", HOVER)):
        out = ROOT / "assets" / name
        if not paint(color).save(str(out), "PNG"):
            print("保存失败", out)
            ok = False
        else:
            print("saved", out, f"{out.stat().st_size} bytes")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
