"""生成勾选框的对勾图标 assets/check.png（14x14，透明底，主题蓝对勾）。

QSS 的 QCheckBox::indicator 只能用图片，没法直接画对勾，所以这里预先生成一张图。
改主题色后重跑本脚本即可：
    .venv\\Scripts\\python.exe tools\\make_check_icon.py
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
COLOR = "#4a9eff"          # 与 theme.ACCENT 保持一致


def main() -> int:
    _app = QApplication.instance() or QApplication(sys.argv)
    img = QImage(SIZE, SIZE, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor(COLOR))
    pen.setWidthF(2.1)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.drawPolyline([QPointF(3.3, 7.3), QPointF(5.9, 9.9), QPointF(10.7, 4.3)])
    p.end()

    out = ROOT / "assets" / "check.png"
    if not img.save(str(out), "PNG"):
        print("保存失败", out)
        return 1
    print("saved", out, f"{out.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
