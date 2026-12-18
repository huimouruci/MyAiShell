"""帮助菜单里的赞助页：说明文字 + 两张等大、同一水平线的赞赏码。"""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .theme import asset_dir

TITLE = "MyAIShell 赞助页"

# 正文里这一行是二维码的插入位置，渲染时替换为二维码区域
QR_ANCHOR = "（这里放两张二维码）"

# 两张图统一裁到这个尺寸，保证等大、同一水平线
QR_W, QR_H = 236, 296


def _p(text: str) -> str:
    return escape(text)


def _b(text: str) -> str:
    return "<b>" + escape(text) + "</b>"


PARAGRAPHS = [
    _p("MyAIShell 免费。"),
    _b("不是试用，不是限时，就是免费。"),
    _p("如果您觉得MyAIShell帮到了您或者节省了您的时间，那么可以请我喝杯咖啡续命，这样我就更有动力啦～"),
    _p("赏钱随意，金额多少都不影响软件使用，不解锁任何功能，不改变免费承诺。"),
    QR_ANCHOR,
]

QR_CODES = [
    ("sponsor-wechat.jpg", "微信赞赏码", "qrWechat"),
    ("sponsor-alipay.jpg", "支付宝赞赏码", "qrAlipay"),
]


class SponsorDialog(QDialog):
    """赞助页对话框：可滚动，二维码固定尺寸并排居中。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        self.setMinimumSize(720, 560)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(24, 20, 24, 20)
        content_layout.setSpacing(10)

        title_label = QLabel(TITLE)
        title_label.setProperty("role", "pageTitle")
        content_layout.addWidget(title_label)

        for para in PARAGRAPHS:
            if para == QR_ANCHOR:
                content_layout.addWidget(self._build_qr_row())
                continue
            label = QLabel(para)
            label.setTextFormat(Qt.RichText)
            label.setWordWrap(True)
            content_layout.addWidget(label)

        content_layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        scroll.setFrameShape(QFrame.NoFrame)

        close_btn = QPushButton("关闭")
        close_btn.setObjectName("sponsorClose")
        close_btn.setFixedWidth(88)
        close_btn.setFixedHeight(32)
        close_btn.clicked.connect(self.accept)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)
        root.addWidget(scroll, 1)
        root.addLayout(btn_row)

    def _build_qr_row(self) -> QWidget:
        """两张赞赏码等大并列：统一裁成 QR_W × QR_H，卡片在同一水平线。"""
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(24)
        layout.addStretch(1)

        for filename, caption, object_name in QR_CODES:
            card = QFrame()
            card.setObjectName("card")
            col = QVBoxLayout(card)
            col.setContentsMargins(10, 10, 10, 10)
            col.setSpacing(8)

            img_label = QLabel()
            img_label.setObjectName(object_name)
            img_label.setAlignment(Qt.AlignCenter)
            img_label.setFixedSize(QR_W, QR_H)

            pixmap = QPixmap(str(asset_dir() / filename))
            if pixmap.isNull():
                img_label.setText("图片缺失")
            else:
                # 先等比放大铺满，再从正中裁切：两张图最终尺寸完全一致，不变形
                scaled = pixmap.scaled(QR_W, QR_H, Qt.KeepAspectRatioByExpanding,
                                       Qt.SmoothTransformation)
                x = max(0, (scaled.width() - QR_W) // 2)
                y = max(0, (scaled.height() - QR_H) // 2)
                img_label.setPixmap(scaled.copy(x, y, QR_W, QR_H))

            cap_label = QLabel(caption)
            cap_label.setAlignment(Qt.AlignCenter)
            cap_label.setProperty("role", "hint")

            col.addWidget(img_label)
            col.addWidget(cap_label)
            layout.addWidget(card)

        layout.addStretch(1)
        return row
