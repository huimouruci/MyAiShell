"""新建服务器「类型」与底部提示行的锁定测试。

覆盖：
1. 类型下拉在最上面，Linux / Windows 两类；
2. Linux：名称/主机/端口必填（红色星号），用户名与密码可留空（首次登录时输入）；
3. Windows：端口与备注非必填，端口留空显示「自动（RDP 3389）」，用户名默认 Administrator；
4. 连接时用户选的类型优先于端口猜测，端口留空自动用 3389；
5. 提示改成窗口底部一条细行，不再浮在右下角挡按钮。

运行：.venv\\Scripts\\python.exe -u tests\\test_server_type.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = Path(tempfile.mkdtemp(prefix="myshell_type_"))
os.environ["MYSHELL_HOME"] = str(HOME)
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from myaishell import dialogs, theme, ui_session as ui
from myaishell.config_store import ConfigStore
from myaishell.dialogs import ServerDialog
from myaishell.main_window import MainWindow
from myaishell.ui_session import SessionPage

DANGER = theme.DANGER


def _app():
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.build_qss(theme.DARK))
    return app


def check(name: str, ok: bool, extra: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  {extra}" if extra and not ok else ""))
    assert ok, f"{name} -> {extra}"


class FakeWarnings:
    def __init__(self):
        self.calls: list[str] = []

    def warning(self, _parent, _title, text, *a):
        self.calls.append(text)

    def information(self, _parent, _title, text, *a):
        self.calls.append(text)


def _dialog(kind_windows=False) -> tuple[ServerDialog, FakeWarnings]:
    warns = FakeWarnings()
    dialogs.QMessageBox = warns
    dlg = ServerDialog(None, None, ["默认"], None)
    if kind_windows:
        dlg.kind_combo.setCurrentIndex(1)
    return dlg, warns


def _fill(dlg: ServerDialog, name="web-01", host="10.0.0.5", pwd="secret",
          user=None, port=None) -> None:
    dlg.name_edit.setText(name)
    dlg.host_edit.setText(host)
    dlg.pwd_edit.setText(pwd)
    if user is not None:
        dlg.user_edit.setText(user)
    if port is not None:
        dlg.port_spin.setValue(port)


# ------------------------------------------------------------------ 对话框
def test_dialog_kind() -> None:
    dlg, _ = _dialog()
    try:
        items = [dlg.kind_combo.itemText(i) for i in range(dlg.kind_combo.count())]
        check("类型下拉有两项", len(items) == 2, str(items))
        check("包含 Linux / Unix 服务器", any("Linux" in x and "Unix" in x for x in items), str(items))
        check("包含 Windows 服务器", any("Windows" in x for x in items), str(items))
        check("默认是 Linux", dlg.current_kind() == "linux", dlg.current_kind())
        row0 = dlg.layout().itemAt(0).layout()
        first_label = row0.itemAt(0).widget()
        first_field = row0.itemAt(1).widget()
        check("类型排在最上面一行", "类型" in first_label.text() and first_field is dlg.kind_combo,
              f"{first_label.text()} / {type(first_field).__name__}")
    finally:
        dlg.close()
        dlg.deleteLater()
        QTest.qWait(10)


def test_required_marks() -> None:
    dlg, _ = _dialog()
    try:
        for key in ("kind", "name", "host", "port"):
            lbl, _text = dlg._lbl[key]
            check(f"Linux 下「{key}」前面有红色星号", DANGER in lbl.text(), lbl.text())
        for key in ("group", "note"):
            lbl, _text = dlg._lbl[key]
            check(f"「{key}」不是必填，没有星号", DANGER not in lbl.text(), lbl.text())

        dlg.kind_combo.setCurrentIndex(1)
        lbl, _ = dlg._lbl["port"]
        check("Windows 下端口去掉星号", DANGER not in lbl.text(), lbl.text())
        check("Windows 下端口默认显示自动 3389", "3389" in dlg.port_spin.specialValueText(),
              dlg.port_spin.specialValueText())
        check("Windows 下端口可以留空（最小值 0）", dlg.port_spin.minimum() == 0,
              str(dlg.port_spin.minimum()))
        check("Windows 下用户名默认 Administrator", dlg.user_edit.text() == "Administrator",
              dlg.user_edit.text())
        lbl, _ = dlg._lbl["note"]
        check("备注始终非必填", DANGER not in lbl.text(), lbl.text())
    finally:
        dlg.close()
        dlg.deleteLater()
        QTest.qWait(10)


def test_linux_requires_all_but_note() -> None:
    dlg, warns = _dialog()
    try:
        dlg.name_edit.setText("")
        dlg.host_edit.setText("10.0.0.5")
        dlg.pwd_edit.setText("")
        check("Linux 缺名称时不允许保存", dlg._collect() is None)
        text = warns.calls[-1] if warns.calls else ""
        check("提示里点名缺失项，且不再要求密码",
              "名称" in text and "密码" not in text.split("请填写：")[-1][:20], text)

        warns.calls.clear()
        _fill(dlg, name="web-01", host="10.0.0.5", user="", pwd="")
        blank = dlg._collect()
        check("用户名和密码都留空也能保存",
              blank is not None and blank.get("username") == "" and blank.get("password") == "",
              repr(blank))
        _fill(dlg, name="web-01", pwd="secret")
        data = dlg._collect()
        check("填齐后可以保存", isinstance(data, dict), str(data))
        check("保存类型为 linux", data and data.get("system") == "linux", str(data))
        check("备注留空不影响保存", data and data.get("note") == "", str(data))
        check("Linux 端口默认 22", data and data.get("port") == 22, str(data))
    finally:
        dlg.close()
        dlg.deleteLater()
        QTest.qWait(10)


def test_windows_port_optional() -> None:
    dlg, warns = _dialog(kind_windows=True)
    try:
        _fill(dlg, name="win-01", host="10.0.0.9", pwd="pwd", user="Administrator")
        dlg.port_spin.setValue(0)
        data = dlg._collect()
        check("Windows 只填必填项即可保存（端口/备注可空）", not warns.calls and isinstance(data, dict),
              str(warns.calls))
        check("保存类型为 windows", data and data.get("system") == "windows", str(data))
        check("端口留空记为 0", data and data.get("port") == 0, str(data))
    finally:
        dlg.close()
        dlg.deleteLater()
        QTest.qWait(10)


# ------------------------------------------------------------------ 连接
class FakeSSH:
    system = "linux"
    calls: list[tuple] = []

    def __init__(self, host, port, user, pwd, timeout=10, **kwargs):
        FakeSSH.calls.append(("ssh", host, port))
        self.password = pwd

    def connect(self):
        return "Linux 5.10"


class FakeWin:
    system = "windows"
    calls: list[tuple] = []

    def __init__(self, host, user, pwd, rdp_port=3389, rdp_open=True, timeout=10):
        FakeWin.calls.append(("win", host, rdp_port))
        self.password = pwd
        self.rdp_port = rdp_port

    def connect(self):
        return "Windows 10"


def test_connection_prefers_kind() -> None:
    ui.SSHSession = FakeSSH
    ui.WindowsSession = FakeWin
    ui.probe = lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该探测"))
    store = ConfigStore(HOME / "type_servers.json")
    try:
        FakeSSH.calls.clear()
        FakeWin.calls.clear()
        sess, info, _host = ui.open_connection("10.9.9.9", 0, "Administrator", "x", store, "windows")
        check("端口留空的 Windows 走远程桌面", FakeWin.calls and not FakeSSH.calls, str(FakeWin.calls))
        check("自动使用 3389", FakeWin.calls == [("win", "10.9.9.9", 3389)], str(FakeWin.calls))
        check("会话系统类型为 windows", sess.system == "windows", sess.system)

        FakeSSH.calls.clear()
        FakeWin.calls.clear()
        ui.open_connection("10.9.9.8", 22, "Administrator", "x", store, "windows")
        check("选了 Windows 就不按 22 端口去猜 SSH", FakeWin.calls and not FakeSSH.calls,
              f"{FakeWin.calls} {FakeSSH.calls}")

        FakeSSH.calls.clear()
        FakeWin.calls.clear()
        ui.open_connection("10.9.9.7", 22, "root", "x", store, "linux")
        check("选了 Linux 走 SSH", FakeSSH.calls and not FakeWin.calls,
              f"{FakeWin.calls} {FakeSSH.calls}")
    finally:
        try:
            store.save()
        except Exception:
            pass


# ------------------------------------------------------------------ 提示行
def test_status_line_not_overlapping() -> None:
    win = MainWindow()
    win.show()
    page = SessionPage({"id": "st", "name": "提示", "host": "127.0.0.1", "port": 22,
                        "username": "root", "password": "x", "remember": False},
                       win.store, win)
    win.pages["st"] = page
    win.tabs.addTab(page, "提示")
    win.tabs.setCurrentWidget(page)
    QTest.qWait(80)
    try:
        win.toast("已收起 AI 输出，只显示发过的指令", 4000)
        QTest.qWait(60)
        line = win.status_line
        check("提示显示在底部细行", line.isVisible(), "not visible")
        check("不再有右下角浮动气泡", not hasattr(win, "_toast_lbl"), "still has _toast_lbl")
        line_rect = line.rect()
        line_rect.moveTopLeft(line.mapToGlobal(QPoint(0, 0)))
        send = page.btn_send
        send_rect = send.rect()
        send_rect.moveTopLeft(send.mapToGlobal(QPoint(0, 0)))
        check("提示行不会盖住「发送给 AI」按钮", not line_rect.intersects(send_rect),
              f"{line_rect} vs {send_rect}")
        check("提示行贴窗口底边", line.mapTo(win, QPoint(0, 0)).y() + line.height() == win.height(),
              f"{line.mapTo(win, QPoint(0, 0)).y()} + {line.height()} vs {win.height()}")
    finally:
        page.shutdown()
        page.deleteLater()
        win.close()
        win.deleteLater()
        QTest.qWait(20)


# ------------------------------------------------------------ 高级行隐藏
def test_advanced_rows_hidden() -> None:
    """旧设备兼容 / 私钥 / 私钥口令 / 备注四行不进表单，但原值必须保留。"""
    dlg, _ = _dialog()
    try:
        form = dlg.layout().itemAt(0).layout()
        widgets = set()
        for r in range(form.rowCount()):
            for role in (form.ItemRole.LabelRole, form.ItemRole.FieldRole):
                item = form.itemAt(r, role)
                w = item.widget() if item else None
                if w is not None:
                    widgets.add(id(w))
        for name in ("legacy_sha1_chk", "key_path_edit", "key_pass_edit", "note_edit"):
            w = getattr(dlg, name)
            check(f"「{name}」不在表单里", id(w) not in widgets)
            check(f"「{name}」未被显示", not w.isVisible())
        check("四行的标签仍登记在 _lbl 里（必填标记逻辑不受影响）",
              all(k in dlg._lbl for k in ("key", "keypass", "note")))
        check("开关默认关闭", ServerDialog.SHOW_ADVANCED_ROWS is False)
    finally:
        dlg.close()
        dlg.deleteLater()
        QTest.qWait(10)

    srv = {"id": "x", "name": "old", "host": "10.0.0.6", "port": 22, "note": "旧备注",
           "legacy_sha1": True, "key_path": "/root/.ssh/id_rsa", "key_passphrase": "pp"}
    dlg2 = ServerDialog(None, srv, ["默认"], None)
    try:
        data = dlg2._collect()
        check("编辑保存后备注不丢", data and data.get("note") == "旧备注", str(data))
        check("编辑保存后旧设备兼容不丢", data and data.get("legacy_sha1") is True, str(data))
        check("编辑保存后私钥路径不丢", data and data.get("key_path") == "/root/.ssh/id_rsa", str(data))
        check("编辑保存后私钥口令不丢", data and data.get("key_passphrase") == "pp", str(data))
    finally:
        dlg2.close()
        dlg2.deleteLater()
        QTest.qWait(10)


if __name__ == "__main__":
    _app()
    test_dialog_kind()
    test_required_marks()
    test_linux_requires_all_but_note()
    test_windows_port_optional()
    test_advanced_rows_hidden()
    test_connection_prefers_kind()
    test_status_line_not_overlapping()
    print("\n全部通过")
