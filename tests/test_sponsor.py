"""赞助页离屏自检：标题、文案、二维码、关闭按钮。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton

from myaishell.sponsor import SponsorDialog
from myaishell.theme import asset_dir

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f"  {extra}"))
    if not cond:
        FAILS.append(name)


def main() -> int:
    app = QApplication([])

    dlg = SponsorDialog()

    check("窗口标题为 MyAIShell 赞助页", dlg.windowTitle() == "MyAIShell 赞助页", dlg.windowTitle())
    check("窗口最小尺寸 720x560",
          dlg.minimumWidth() == 720 and dlg.minimumHeight() == 560,
          f"{dlg.minimumWidth()}x{dlg.minimumHeight()}")

    # 汇总所有 QLabel 文本，检查关键文案
    texts = "\n".join(lb.text() for lb in dlg.findChildren(QLabel))
    for key in ("MyAIShell 免费", "不解锁任何功能", "喝杯咖啡续命"):
        check(f"关键文案：{key}", key in texts)
    check("不再出现「先说结论：」", "先说结论" not in texts)
    check("二维码之后的收尾文案已去掉",
          "欢迎您给我提建议" not in texts and "核动力驴" not in texts)
    check("旧版署名已移除", "打不死的小强" not in texts)

    # 两个二维码 QLabel 必须存在
    qr = {}
    for name in ("qrWechat", "qrAlipay"):
        lb = dlg.findChild(QLabel, name)
        qr[name] = lb
        check(f"二维码 QLabel 存在：{name}", lb is not None)

    # 图片文件存在性：源文件已放入 assets 时校验图片被加载；
    # 源文件缺失时校验 QLabel 显示文字占位（不伪造图片，也不误判失败）
    for name, filename in (("qrWechat", "sponsor-wechat.jpg"),
                           ("qrAlipay", "sponsor-alipay.jpg")):
        lb = qr[name]
        if lb is None:
            continue
        path = asset_dir() / filename
        if path.is_file():
            pm = lb.pixmap()
            check(f"图片文件存在且已加载：{filename}", pm is not None and not pm.isNull())
        else:
            check(f"图片缺失时显示文字占位：{filename}", bool(lb.text()))
            print(f"  提示  {filename} 不存在（源图未提供），已显示文字占位")

    # 两张图必须等大、且顶部对齐（同一水平线）
    dlg.show()
    app.processEvents()
    wechat, alipay = qr["qrWechat"], qr["qrAlipay"]
    if wechat is not None and alipay is not None:
        pw, pa = wechat.pixmap(), alipay.pixmap()
        if pw is not None and pa is not None and not pw.isNull() and not pa.isNull():
            check("两张赞赏码尺寸完全一致", pw.size() == pa.size(), f"{pw.size()} vs {pa.size()}")
            from PySide6.QtCore import QPoint
            wy = wechat.mapToGlobal(QPoint(0, 0)).y()
            ay = alipay.mapToGlobal(QPoint(0, 0)).y()
            check("两张赞赏码在同一水平线", wy == ay, f"{wy} vs {ay}")

    # 底部关闭按钮连到 accept
    btn = dlg.findChild(QPushButton, "sponsorClose")
    check("关闭按钮存在且可用",
          btn is not None and btn.isEnabled() and btn.text() == "关闭")
    if btn is not None:
        btn.click()
        check("关闭按钮连到 accept", dlg.result() == QDialog.Accepted, str(dlg.result()))

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
