"""老服务器 SSH 兼容 + 左侧列表主机列不再截断。

背景：目标机跑 OpenSSH 5.3 时只提供 ssh-rsa / ssh-dss 主机密钥。
paramiko 4/5 删掉了 SHA-1 算法，握手直接报
``Incompatible ssh peer (no acceptable host key)``（别的客户端还能连）。
这里锁定三件事：
1. 运行时确保 ssh-rsa 可用，且只排在偏好列表末尾（能用新算法时不走 SHA-1）；
2. 握手失败时给出人话提示；
3. 左侧「主机」列宽度够放完整 IPv4，不再显示成 121.41.17....

运行：.venv\\Scripts\\python.exe -u tests\\test_ssh_legacy.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from myaishell import theme
from myaishell.main_window import MainWindow
from myaishell.ssh_session import SSHError, _handshake_hint


def _app():
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.build_qss(theme.DARK))
    return app


def check(name: str, ok: bool, extra: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  {extra}" if extra and not ok else ""))
    assert ok, f"{name} -> {extra}"


def test_legacy_algorithm_available() -> None:
    import paramiko
    from paramiko.transport import Transport

    import myaishell.ssh_session as mod

    mod._ensure_legacy_host_key()
    check("ssh-rsa 主机密钥算法可用", "ssh-rsa" in Transport._key_info)
    check("ssh-rsa 出现在客户端偏好列表里", "ssh-rsa" in Transport._preferred_keys)
    check("ssh-rsa 只排在所有新算法之后",
          Transport._preferred_keys.index("ssh-rsa") >
          Transport._preferred_keys.index("rsa-sha2-256"),
          str(Transport._preferred_keys))
    for modern in ("ssh-ed25519", "rsa-sha2-512", "rsa-sha2-256"):
        check(f"新算法 {modern} 仍然在 ssh-rsa 之前",
              Transport._preferred_keys.index(modern) < Transport._preferred_keys.index("ssh-rsa"))
    print("      paramiko", paramiko.__version__)


def test_handshake_hint() -> None:
    hint = _handshake_hint(Exception("Incompatible ssh peer (no acceptable host key)"))
    check("老服务器提示提到 OpenSSH 5.x", "OpenSSH 5.x" in hint, hint)
    check("提示说明已内置 ssh-rsa 兼容", "ssh-rsa" in hint, hint)
    kex = _handshake_hint(Exception("Incompatible ssh peer (no acceptable kex algorithm)"))
    check("kex 不匹配另有提示", "密钥交换" in kex, kex)
    check("普通错误不硬加提示", _handshake_hint(Exception("something else")) == "")
    check("SSHError 可被上层捕获", issubclass(SSHError, Exception))


def test_tree_column_fits_ipv4() -> None:
    _app()
    win = MainWindow()
    win.show()
    QTest.qWait(60)
    tree = win.tree
    fm = tree.fontMetrics()
    need = fm.horizontalAdvance("255.255.255.255")
    # 断言的是「IP 文字放得下」，不是某个具体像素值：不同 DPI / 字体下宽度会变
    check("主机列宽够放完整 IPv4", tree.columnWidth(1) >= need,
          f"col={tree.columnWidth(1)} need={need}")
    check("主机列不会无限变宽（上限 240）", tree.columnWidth(1) <= 240, tree.columnWidth(1))
    check("名称列仍占据其余宽度", tree.columnWidth(0) >= 60, tree.columnWidth(0))
    check("默认侧栏宽 300（名称 + IP 都放得下）", win.split.default_width == 300,
          win.split.default_width)
    win.close()
    win.deleteLater()


if __name__ == "__main__":
    test_legacy_algorithm_available()
    print()
    test_handshake_hint()
    print()
    test_tree_column_fits_ipv4()
    print()
    print("ALL PASS")
