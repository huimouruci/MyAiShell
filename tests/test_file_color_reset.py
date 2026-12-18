"""回归：ll 输出的文件按 7 类着色，且 PS1 提示符颜色不污染文件行。

用户约定的 7 类颜色：
  蓝=目录  绿=可执行  红=压缩包/包文件  青=符号链接
  黄=设备文件  白=普通文件(文本/日志/数据)  灰=其它(套接字/管道)

覆盖两个历史 bug：
  1. ll 只带 \x1b[0m 复位码时，旧 AnsiRenderer 跳过本地补色导致全白；
  2. chunk 末尾 shell 提示符(PS1)带了颜色码，旧逻辑整块判断 has_remote_color，
     把前面所有文件行都当成「远端已着色」而跳过补色 -> 全白。
     修复为逐行判断。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

from myaishell import theme  # noqa: E402
from myaishell.ansi import AnsiRenderer  # noqa: E402
from myaishell.config_store import ConfigStore  # noqa: E402
from myaishell.file_colors import classify, is_listing_command  # noqa: E402
from myaishell.ui_session import SessionPage  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


def color_before(html, name):
    import re
    m = re.search(r'color:\s*(#[0-9a-fA-F]{6})[^>]*>' + re.escape(name) + '<', html)
    return m.group(1) if m else None


def color_of_span_containing(html, name):
    """返回包含 name 的那个 span 的前景色（name 可能不在 span 起始处）。"""
    import re
    idx = html.find(name)
    if idx < 0:
        return None
    head = html[:idx]
    opens = list(re.finditer(r'<span style="color:\s*(#[0-9a-fA-F]{6})', head))
    return opens[-1].group(1) if opens else None


app = QApplication.instance() or QApplication([])
theme.apply_theme(app, "dark")

print("[1] 命令识别与 7 类分类")
check("ll 被识别为列目录命令", is_listing_command("ll"))
check("svn list 被识别为列目录命令", is_listing_command("svn list file:///opt/svnRoot/x"))
check("蓝-目录(权限位)", classify("aishell", "drwxr-xr-x") == "dir")
check("蓝-目录(短格式 /)", classify("admin/") == "dir")
check("绿-可执行(有 x 权限)", classify("a.sh", "-rwxrwxrwx") == "exec")
check("白-无 x 的脚本", classify("startnginx.sh", "-rw-r--r--") == "normal")
check("白-短格式普通文件", classify("README") == "normal")
check("红-压缩包 tar.gz", classify("app-1.0.tar.gz", "-rw-r--r--") == "archive")
check("红-包文件 rpm", classify("pkg-1.rpm", "-rw-r--r--") == "archive")
check("青-符号链接", classify("link", "lrwxrwxrwx") == "link")
check("青-符号链接(箭头)", classify("cfg -> target") == "link")
check("黄-块设备", classify("sda", "brw-rw----") == "device")
check("黄-字符设备", classify("tty", "crw-rw-rw-") == "device")
check("灰-套接字", classify("srv.sock", "srwxrwxrwx") == "other")
check("灰-管道(FIFO)", classify("mypipe", "prw-r--r--") == "other")
check("白-文本/日志/数据", classify("data.log", "-rw-r--r--") == "normal")
check("短格式 sh 靠扩展名推断为可执行", classify("startnginx.sh") == "exec")

print("\n[2] 只有 reset 码的 ll 输出仍按 7 类补色")
lines = [
    "total 56",
    "drwxr-xr-x 4 root root 4096 xim  9 16:20 aishell",
    "-rw-r--r-- 1 root root   60 xim 18 09:54 startnginx.sh",
    "-rwxrwxrwx 1 root root   60 xim 13 13:39 a.sh",
    "-rw-r--r-- 1 root root 1024 xim 18 09:54 app-1.0.tar.gz",
    "lrwxrwxrwx 1 root root    5 xim 18 09:54 cfg -> target",
    "brw-rw---- 1 root disk 8, 0 xim 18 09:54 sda",
    "srwxrwxrwx 1 root root    0 xim 18 09:54 srv.sock",
    "prw-r--r-- 1 root root    0 xim 18 09:54 mypipe",
    "-rw-r--r-- 1 root root   12 xim 18 09:54 README",
]
reset_text = "\x1b[0m" + "\x1b[0m\r\n".join(lines) + "\x1b[0m\r\n"
r = AnsiRenderer()
r.listing_hint = True
html = r.html(reset_text)
for kind in ("dir", "exec", "archive", "link", "device", "other"):
    check(f"{kind} 颜色生效", theme.file_color(kind) in html, html[:240])
term_fg = theme.current()["TERM_FG"]
check("普通文件 README 用默认前景色(白)而非类型色",
      color_of_span_containing(html, "README") == term_fg, html[-240:])

print("\n[3] PS1 颜色码不污染文件行（逐行判断，历史全白 bug）")
r3 = AnsiRenderer()
r3.listing_hint = True
polluted = ("drwxr-xr-x 4 root root 4096 xim 9 16:20 aishell\n"
            "-rw-r--r-- 1 root root 60 xim 18 09:54 README\n"
            "\x1b[01;32m[root@host ~]#\x1b[0m ")
h3 = r3.html(polluted)
check("PS1 污染场景下目录仍是蓝色",
      color_before(h3, "aishell") == theme.file_color("dir"),
      h3[:300])
check("PS1 污染场景下普通文件仍是白色",
      color_of_span_containing(h3, "README") == theme.current()["TERM_FG"], h3[:300])

print("\n[4] append_cmd -> append_output 整条链路")
store = ConfigStore()
srv = store.servers()[0] if store.servers() else {
    "name": "t", "host": "h", "port": 22, "username": "root",
}
page = SessionPage(srv, store)
page.append_cmd("ll")
page.append_output(reset_text)
doc = page.out.toHtml()
for kind in ("dir", "exec", "archive", "link", "device", "other"):
    check(f"界面输出含 {kind} 颜色", theme.file_color(kind) in doc)

print("\n[5] 远端真带 ANSI 颜色时仍不重复补色")
r2 = AnsiRenderer()
r2.listing_hint = True
colored = r2.html("\x1b[01;34mbackup\x1b[0m\r\n")
check("只保留远端颜色，不叠加本地文件色", colored.count("color:") == 1, colored)
check("远端蓝色映射到当前主题", theme.ansi_fg()[34] in colored, colored)

print("\n[6] 远端 LS_COLORS 配色干扰时也强制 7 类着色（截图 bug）")
# 真实场景：某些服务器 ls --color 把可执行文件设成蓝色、目录却无颜色，
# 旧逻辑只要本行有真实 ANSI 颜色就信任远端，结果「目录白、脚本蓝」。
remote_ansi = (
    "\x1b[0m drwxr-xr-x 4 root root 4096 xim 9 16:20 aishell\n"
    "\x1b[34m-rwxrwxrwx 1 root root 4 xim 19 19:17 a.sh\x1b[0m\n"
    "\x1b[31m-rw-r--r-- 1 root root 1024 xim 18 09:54 app-1.0.tar.gz\x1b[0m\n"
)
r6 = AnsiRenderer()
r6.listing_hint = True
h6 = r6.html(remote_ansi)
check("远端无色的目录仍按本地 7 类显示蓝色",
      color_before(h6, "aishell") == theme.file_color("dir"), h6[:400])
check("远端给蓝色的可执行文件被纠正为绿色",
      color_before(h6, "a.sh") == theme.file_color("exec"), h6[:400])
check("远端给红色的压缩包仍按 7 类显示红(archive)",
      color_before(h6, "app-1.0.tar.gz") == theme.file_color("archive"), h6[:400])

print("\n[7] 多行批量/&& 串联命令识别")
check("批量 cd + ll 识别为列目录命令", is_listing_command("cd /study/\nll"))
check("&& 串联以 ll 结尾识别为列目录命令", is_listing_command("cd /study/ && ll"))
check("以 cd 结尾不误判为列目录命令", not is_listing_command("ll && cd /study/"))

print("\n" + "=" * 50)
if FAILS:
    print(f"{len(FAILS)} FAILED:", FAILS)
    sys.exit(1)
print("ALL PASSED")
