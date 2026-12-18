"""真机联调：远程桌面全屏默认 + 连上后切换全屏（会真的连 RDP）。

用法：
    set MYSHELL_WIN_HOST=10.0.50.31
    set MYSHELL_WIN_USER=administrator
    set MYSHELL_WIN_PASS=******
    python -u tests/test_rdp_fullscreen_live.py --live

依次验证：
  1. 不传任何参数直接打开（面板就是这样调的）→ 必须全屏铺满、窗口出现
  2. 点「切换全屏」等价调用 reopen_rdp(False) → 自动关旧窗、重连、变成固定尺寸窗口
  3. 再切回全屏 → 窗口重新铺满
  4. 收尾：关掉窗口，mstsc 进程与 TCP 连接都不残留
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from myaishell import rdp
from myaishell.windows_session import RdpError, WindowsSession

HOST = os.environ.get("MYSHELL_WIN_HOST", "10.0.50.31")
USER = os.environ.get("MYSHELL_WIN_USER", "administrator")
PASS = os.environ.get("MYSHELL_WIN_PASS", "bk100!!!")

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f"  {extra}"), flush=True)
    if not cond:
        FAILS.append(name)


def screen_size() -> tuple[int, int]:
    u = ctypes.WinDLL("user32.dll")
    return (u.GetSystemMetrics(0), u.GetSystemMetrics(1))


def window_rect(hwnd) -> tuple[int, int, int, int]:
    u = ctypes.WinDLL("user32.dll")
    u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    r = wt.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def wait_window(host: str = "", timeout: float = 90.0):
    """等 mstsc 的会话窗口出现。不按标题过滤主机名——标题文案会随版本变。"""
    end = time.time() + timeout
    while time.time() < end:
        wins = rdp.rdp_sessions("")
        if wins:
            return wins[0][0]
        time.sleep(0.6)
    print("      超时仍未出现会话窗口，当前 mstsc 窗口：",
          rdp.rdp_sessions("") or "无", "pid:", rdp.mstsc_pids(), flush=True)
    return None


def wait_connected(host: str, port: int = 3389, timeout: float = 60.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if rdp.is_connected(host, port):
            return True
        time.sleep(0.5)
    return False


def main() -> int:
    if "--live" not in sys.argv:
        print("这是真机联调脚本，请加 --live 运行（会真的连远程桌面）")
        return 0

    print(f"目标 {HOST} / {USER}，屏幕 {screen_size()}", flush=True)
    sess = WindowsSession(HOST, USER, PASS, rdp_open=False)
    sw, sh = screen_size()
    try:
        print("[1] 默认打开（不传参数，面板就是这么调）", flush=True)
        msg = sess.open_rdp()
        check("默认就是全屏", "全屏" in msg, msg)
        check("会话标记为全屏", sess.rdp_fullscreen is True)
        ok = wait_connected(HOST)
        check("TCP 连接已建立", ok, f"{timeout_note()}")
        hwnd = wait_window()
        check("出现远程桌面会话窗口", hwnd is not None)
        if hwnd:
            time.sleep(1.0)
            _x, _y, w, h = window_rect(hwnd)
            print(f"      窗口尺寸 {w}×{h}", flush=True)
            check("默认打开就铺满屏幕", w >= sw - 2 and h >= sh - 2, f"{w}×{h} / 屏幕 {sw}×{sh}")

        print("[2] 切到窗口模式", flush=True)
        msg = sess.reopen_rdp(False, ignore_cert=True, wait=20.0)
        check("reopen 提示窗口模式", "窗口模式" in msg, msg)
        check("会话标记为窗口", sess.rdp_fullscreen is False)
        ok2 = wait_connected(HOST)
        check("切换后 TCP 重新建立", ok2)
        hwnd2 = wait_window()
        check("切换后出现会话窗口", hwnd2 is not None)
        if hwnd2:
            time.sleep(0.6)
            _x, _y, w2, h2 = window_rect(hwnd2)
            print(f"      窗口尺寸 {w2}×{h2}", flush=True)
            check("窗口变成固定尺寸而不是铺满", w2 < sw - 40 or h2 < sh - 40,
                  f"{w2}×{h2} / 屏幕 {sw}×{sh}")

        print("[3] 再切回全屏", flush=True)
        msg = sess.reopen_rdp(True, ignore_cert=True, wait=20.0)
        check("reopen 提示全屏", "全屏" in msg, msg)
        check("会话标记为全屏", sess.rdp_fullscreen is True)
        hwnd3 = wait_window()
        check("切回后出现会话窗口", hwnd3 is not None)
        if hwnd3:
            time.sleep(1.0)
            _x, _y, w3, h3 = window_rect(hwnd3)
            print(f"      窗口尺寸 {w3}×{h3}", flush=True)
            check("窗口重新铺满", w3 >= sw - 2 and h3 >= sh - 2, f"{w3}×{h3}")
    except RdpError as exc:
        check("切换全屏成功", False, str(exc))
    finally:
        print("[4] 收尾", flush=True)
        sess.close_rdp()
        time.sleep(2.0)
        left = rdp.mstsc_pids()
        check("没有残留 mstsc 进程", not left, str(left))
        check("连接已断开", not rdp.is_connected(HOST), "仍处于 ESTABLISHED")
        check("临时凭据已删除", not rdp.credential_exists(HOST))

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("全部通过（0 失败）")
    return 0


def timeout_note() -> str:
    return "等待 60s 仍未建立"


if __name__ == "__main__":
    sys.exit(main())
