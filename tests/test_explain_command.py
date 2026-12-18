"""确认框「解释命令含义」入口自检。

覆盖：入口文案与下划线标记、未配置 AI 时的保护、展开/收起尺寸、
后台解释结果回填、失败与空返回的兜底文案、缓存不重复请求、真实模型连通（--live）。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from myaishell import dialogs
from myaishell.dialogs import ApprovalDialog, explain_messages
from myaishell.theme import QSS

FAILS: list[str] = []

CMDS = ["xz -t /xxdata/mysql-8.0.36-linux-glibc2.12-x86_64.tar.xz 2>&1 | head -5"]
REASON = ("xz -t /xxdata/mysql-8.0.36-linux-glibc2.12-x86_64.tar.xz 2>&1 | head -5\n"
          "    → 存在写入/重定向等副作用")

GOOD = ("命令作用：\n"
        "xz -t xxx.tar.xz → 测试压缩包完整性，不解压\n\n"
        "整句含义：\n"
        "xz 先试解压并校验校验和，2>&1 把错误并入标准输出，再交给 head 取前 5 行\n\n"
        "执行后果：\n"
        "只读取压缩包、不写任何文件，不会改变服务器状态，可以放心执行")


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f"  {extra}"))
    if not cond:
        FAILS.append(name)


def accent_center(label):
    """在渲染结果里找出蓝色下划线文字的重心，返回 QPoint（用于真实点击）。"""
    img = label.grab().toImage()
    xs: list[int] = []
    ys: list[int] = []
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if c.blue() > 200 and c.red() < 140 and 120 < c.green() < 215:
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    dpr = img.devicePixelRatio() or 1.0
    return QPoint(int(sum(xs) / len(xs) / dpr), int(sum(ys) / len(ys) / dpr))


def wait_until(app: QApplication, pred, timeout: float = 5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    app.processEvents()
    return pred()


def main() -> int:
    live = "--live" in sys.argv
    app = QApplication([])
    app.setStyleSheet(QSS)

    # ---------------- 1. 文案与入口 ----------------
    print("[1] 提示行文案与下划线标记")
    dlg = ApprovalDialog(None, CMDS, REASON)
    html = dlg.warn.text()
    check("提示行保留原句", "不确定时请点“拒绝”" in html, html)
    check("原句后追加「或先解释命令含义」", "或先" in html, html)
    check("可点击文字为「解释命令含义」", '>解释命令含义</a>' in html, html)
    check("该文字带下划线", "text-decoration:underline" in html, html)
    check("链接锚点为 explain", 'href="explain"' in html, html)
    check("解释面板默认隐藏", dlg.explain_box.isHidden())
    check("提示行允许鼠标点链接",
          bool(dlg.warn.textInteractionFlags() & Qt.LinksAccessibleByMouse),
          str(dlg.warn.textInteractionFlags()))
    check("链接不在外部浏览器打开", not dlg.warn.openExternalLinks())
    check("按钮仍是允许执行 / 拒绝",
          {"允许执行", "拒绝"} <= {b.text() for b in dlg.findChildren(QPushButton)},
          str([b.text() for b in dlg.findChildren(QPushButton)]))

    print("[2] 高危命令同样给解释入口")
    danger_dlg = ApprovalDialog(None, ["mkfs.ext4 /dev/sdb1"], "高危命令")
    d_html = danger_dlg.warn.text()
    check("高危提示保留原意", "该命令被判定为高危" in d_html, d_html)
    check("高危提示也带解释入口", "解释命令含义" in d_html and "underline" in d_html, d_html)

    # ---------------- 3. 未配置 AI ----------------
    print("[3] 未配置 AI 接口时不展开、给提示")
    infos: list[str] = []
    orig_info = dialogs.QMessageBox.information
    dialogs.QMessageBox.information = staticmethod(
        lambda parent, title, text, *a, **k: infos.append(f"{title}|{text}")
    )
    try:
        dlg._toggle_explain()
    finally:
        dialogs.QMessageBox.information = orig_info
    check("弹出未配置提示", bool(infos) and "未配置 AI 接口" in infos[0], str(infos))
    check("提示里说明去哪里配置", "AI 大模型设置" in (infos[0] if infos else ""), str(infos))
    check("未配置时不展开面板", dlg.explain_box.isHidden())
    check("未配置时窗口尺寸不变", dlg.height() <= 520, str(dlg.height()))

    # ---------------- 4. 正常解释流程 ----------------
    print("[4] 展开并回填 AI 解释")
    calls: list[list[str]] = []

    def fake_explain(cmds):
        calls.append(list(cmds))
        return GOOD

    box = ApprovalDialog(None, CMDS, REASON,
                         ai={"base_url": "http://stub/v1", "api_key": "k", "model": "m"},
                         explain_fn=fake_explain)
    base_h = box.height()
    box.warn.linkActivated.emit("other")
    check("无关链接不触发展开", box.explain_box.isHidden())
    box.warn.linkActivated.emit("explain")
    check("提示行链接信号接到解释入口", not box.explain_box.isHidden())
    check("点击后展开解释面板", not box.explain_box.isHidden())
    check("窗口变高给解释留位置", box.height() > base_h, f"{base_h} -> {box.height()}")
    check("展开瞬间显示请求中占位", "正在请求" in box.explain_box.toPlainText(),
          box.explain_box.toPlainText()[:40])
    check("已展开时提示改为收起", "收起命令解释" in box.warn.text(), box.warn.text())
    check("解释在后台线程跑：调用参数是当前命令", wait_until(app, lambda: calls == [CMDS]), str(calls))
    check("解释文本已回填", wait_until(app, lambda: "执行后果" in box.explain_box.toPlainText()),
          box.explain_box.toPlainText()[:80])
    check("三段结构完整",
          all(k in box.explain_box.toPlainText() for k in ("命令作用", "整句含义", "执行后果")))

    print("[5] 收起 / 再次展开走缓存")
    box._toggle_explain()
    check("再次点击收起面板", box.explain_box.isHidden())
    check("收起后高度复原", abs(box.height() - base_h) <= 2, f"{base_h} -> {box.height()}")
    check("收起后提示恢复原句", "或先" in box.warn.text() and "收起" not in box.warn.text(),
          box.warn.text())
    box._toggle_explain()
    check("重新展开仍然显示内容", not box.explain_box.isHidden()
           and "执行后果" in box.explain_box.toPlainText())
    check("缓存命中不重复请求模型", len(calls) == 1, str(len(calls)))

    # ---------------- 6. 失败与空返回 ----------------
    print("[6] 失败与空返回的兜底")
    bad = ApprovalDialog(None, CMDS, REASON, ai={"base_url": "x", "api_key": "y"},
                         explain_fn=lambda cmds: (_ for _ in ()).throw(RuntimeError("连接超时")))
    bad._toggle_explain()
    check("失败时提示原因",
          wait_until(app, lambda: "解释失败" in bad.explain_box.toPlainText()
                     and "连接超时" in bad.explain_box.toPlainText()),
          bad.explain_box.toPlainText()[:80])
    check("失败后仍可自行决定", "允许执行" in bad.explain_box.toPlainText(),
          bad.explain_box.toPlainText()[-60:])

    empty = ApprovalDialog(None, CMDS, REASON, ai={"base_url": "x", "api_key": "y"},
                           explain_fn=lambda cmds: "")
    empty._toggle_explain()
    check("空返回给出可重试提示",
          wait_until(app, lambda: "没有返回内容" in empty.explain_box.toPlainText()),
          empty.explain_box.toPlainText()[:60])
    again: list[str] = []
    empty._toggle_explain  # noqa: B018
    empty._collapse()
    empty._explain_fn = lambda cmds: (again.append("x"), "")[1]
    empty._toggle_explain()
    check("空返回不写入缓存：可再次请求", wait_until(app, lambda: bool(again)), str(again))

    # ---------------- 7. 消息构造 ----------------
    print("[7] 提问内容包含命令与三段要求")
    msgs = explain_messages(["ls -l /xxdata", "tar -tf a.tar"])
    check("system 提示要求三段",
          all(k in msgs[0]["content"] for k in ("命令作用", "整句含义", "执行后果")))
    check("system 提示禁止改写命令", "不要改写成别的命令" in msgs[0]["content"])
    check("user 消息逐条列出命令",
          "1. ls -l /xxdata" in msgs[1]["content"] and "2. tar -tf a.tar" in msgs[1]["content"],
          msgs[1]["content"])

    # ---------------- 8. 真实鼠标点击 ----------------
    print("[8] 真实鼠标点击下划线文字")
    click_dlg = ApprovalDialog(None, CMDS, REASON,
                               ai={"base_url": "x", "api_key": "y"},
                               explain_fn=lambda cmds: GOOD)
    click_dlg.resize(720, 480)
    click_dlg.show()
    app.processEvents()
    pos = accent_center(click_dlg.warn)
    check("能在提示行里定位到下划线文字", pos is not None, str(pos))
    if pos is not None:
        QTest.mouseClick(click_dlg.warn, Qt.LeftButton, Qt.NoModifier, pos)
        app.processEvents()
        check("鼠标点击后立即展开解释面板", not click_dlg.explain_box.isHidden())
        check("鼠标点击后窗口变高", click_dlg.height() > 480, str(click_dlg.height()))
        check("鼠标点击后开始请求解释",
              wait_until(app, lambda: "执行后果" in click_dlg.explain_box.toPlainText()),
              click_dlg.explain_box.toPlainText()[:60])
    click_dlg.close()

    # ---------------- 9. 真实模型 ----------------
    if live:
        print("[9] 真实模型解释（--live）")
        from myaishell.config_store import ConfigStore
        ai = ConfigStore().ai
        t0 = time.time()
        try:
            text = dialogs.explain_commands(ai, CMDS, timeout=60)
            cost = time.time() - t0
            print(f"      耗时 {cost:.1f}s，返回 {len(text)} 字")
            print("      " + text.replace("\n", "\n      ")[:600])
            check("真实模型返回非空", bool(text.strip()))
            check("覆盖三段要素",
                  all(k in text for k in ("命令作用", "整句含义", "执行后果")), text[:200])
            check("响应在 60s 内", cost < 60, f"{cost:.1f}s")
        except Exception as exc:  # noqa: BLE001
            check("真实模型调用成功", False, str(exc))

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print(f"全部通过（{len(FAILS)} 失败）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
