"""健壮性测试：配置被改坏、探测输入异常、路径适配、共享不可用。

这些都来自真实会发生的场景 —— 文档鼓励用户手工编辑 ``servers.json``，
内网里主机名写错、端口填成文字、共享账号没权限都很常见。程序在这些情况下
必须给出人话提示，而不是抛异常或干脆起不来。

跑法：
    .venv\\Scripts\\python.exe tests\\test_robustness.py
"""
import json
import os
import socket
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from myaishell.config_store import ConfigStore, _as_bool, _as_int      # noqa: E402
import myaishell.probe as probe_mod                                    # noqa: E402
from myaishell.probe import probe, read_ssh_banner, tcp_open           # noqa: E402
from myaishell.smb import SmbShare                                     # noqa: E402
from myaishell.windows_session import WindowsSession                   # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"  -> {detail}" if not ok else ""), flush=True)
    if not ok:
        FAILS.append(name)


def write_cfg(payload, raw=None):
    path = Path(tempfile.mkdtemp(prefix="myshell_cfg_")) / "servers.json"
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


# ---------------------------------------------------------------- [1] 配置容错
print("[1] 配置文件被手工改坏也不能崩")

check("_as_int 认数字字符串", _as_int("2222", 22) == 2222)
check("_as_int 转不动用默认值", _as_int("abc", 22) == 22)
check("_as_int 空值用默认值", _as_int(None, 22) == 22)
check("_as_int 端口越界夹回默认", _as_int(70000, 22, 1, 65535) == 22)
check("_as_int 端口 0 夹回默认", _as_int(0, 22, 1, 65535) == 22)
check("_as_bool 认字符串 false", _as_bool("false") is False)
check("_as_bool 认字符串 0", _as_bool("0") is False)
check("_as_bool 认字符串 no", _as_bool("no") is False)
check("_as_bool 认字符串 true", _as_bool("true") is True)
check("_as_bool 未知值用默认", _as_bool("也许", True) is True)

st = ConfigStore(write_cfg({"servers": [{"id": "1", "name": "a", "host": "1.1.1.1", "port": "abc"}]}))
check("port 写成 abc 不崩，回落 22", st.data["servers"][0]["port"] == 22,
      st.data["servers"][0]["port"])

st = ConfigStore(write_cfg({"servers": [{"id": "1", "host": "1.1.1.1", "port": {"x": 1}}]}))
check("port 写成对象不崩", st.data["servers"][0]["port"] == 22, st.data["servers"][0]["port"])

st = ConfigStore(write_cfg({"servers": [{"id": "1", "host": "1.1.1.1", "port": -1}]}))
check("port 写 -1 回落 22", st.data["servers"][0]["port"] == 22, st.data["servers"][0]["port"])

st = ConfigStore(write_cfg({"servers": [{"id": "1", "host": "h", "remember": "false",
                                        "password": "secret"}]}))
check("remember 写 \"false\" 真的不记密码", st.data["servers"][0]["remember"] is False,
      st.data["servers"][0])

st = ConfigStore(write_cfg(None, raw="{ 这不是 JSON "))
check("JSON 语法错误 → 起得来且服务器清空", st.data["servers"] == [], st.data["servers"])
bad = st.path.with_suffix(".bad.json")
check("坏文件已备份，用户还能找回内容", bad.exists() and "这不是" in bad.read_text(encoding="utf-8"),
      str(bad))

st = ConfigStore(write_cfg({"servers": {"a": 1}, "hosts": [1, 2], "groups": "x"}))
check("servers 是字典 → 归一为空列表", st.data["servers"] == [], st.data["servers"])
check("hosts 是数组 → 归一为空字典", st.data["hosts"] == {}, st.data["hosts"])
check("groups 是字符串 → 归一为空列表", st.data["groups"] == [], st.data["groups"])

st = ConfigStore(write_cfg({"groups": ["生产", 3, ""],
                            "servers": [{"id": "1", "host": "h", "group": "测试"}]}))
check("groups 里的非字符串被剔除", st.data["groups"] == ["生产", "测试"], st.data["groups"])
check("服务器用到的分组自动补进 groups", "测试" in st.data["groups"], st.data["groups"])

st = ConfigStore(write_cfg({"hosts": {"1.1.1.1": "windows", "2.2.2.2": {"system": "Linux",
                                                                       "port": "abc",
                                                                       "rdp_port": "xyz"}}}))
check("hosts 值是字符串 → 忽略这一条", st.host_system("1.1.1.1") == "", st.host_system("1.1.1.1"))
check("hosts 里 system 大写也能认", st.host_system("2.2.2.2") == "linux", st.host_system("2.2.2.2"))
check("hosts 里端口写坏时回落默认", st.host_record("2.2.2.2")["rdp_port"] == 3389,
      st.host_record("2.2.2.2"))

st = ConfigStore(write_cfg({"ai": {"max_rounds": "abc", "temperature": "热"}}))
check("ai.max_rounds 写坏不崩", isinstance(st.data["ai"].get("max_rounds"), (int, float)),
      st.data["ai"].get("max_rounds"))

# ---------------------------------------------------------------- [2] 探测边界
print("\n[2] 探测的异常输入（空地址 / 非法端口 / 超长主机名）")

info = probe("", 22, timeout=0.4)
check("空地址不探测、不误判成本机", info.system == "unknown", info.system)
check("空地址给出人话原因", "地址为空" in info.summary(), info.summary())

info = probe("   ", 22, timeout=0.4)
check("全空格地址同样拒绝", info.system == "unknown", info.system)

info = probe("10.0.50.31", "abc", timeout=0.4)
check("端口写成文字不抛异常", info.system in ("windows", "linux", "unknown"), info.system)

# 直接让 create_connection 抛 DNS 错误：本机 DNS / 沙箱代理可能对任意地址
# 做通配解析或透明转发，靠「不存在的域名」测不稳定。
_orig_create = probe_mod.socket.create_connection


def _no_such_host(*_a, **_k):
    raise socket.gaierror("no such host")


probe_mod.socket.create_connection = _no_such_host
try:
    info = probe("不存在的主机会.invalid", 22, timeout=0.4)
finally:
    probe_mod.socket.create_connection = _orig_create
check("解析不了的主机名 → unknown", info.system == "unknown", info.system)

check("超长主机名不抛异常", tcp_open("a" * 300, 22, 0.3) is False)
check("超长主机名读 banner 不抛异常", read_ssh_banner("a" * 300, 22, 0.3) == "")
check("端口 0 直接判不通", tcp_open("10.0.50.31", 0, 0.3) is False)
check("负数端口直接判不通", tcp_open("10.0.50.31", -1, 0.3) is False)
check("空地址读 banner 返回空", read_ssh_banner("", 22, 0.3) == "")

# ---------------------------------------------------------------- [3] 路径适配
print("\n[3] Windows 路径适配（UNC / 盘符 / 中文空格 / 上级）")

share = SmbShare("10.0.50.31", "administrator", "x")
share.root = "\\\\10.0.50.31\\C$"
share.unc = share.root

check("空路径 → 共享根", share.to_unc("") == share.root, share.to_unc(""))
check("盘符路径 → UNC", share.to_unc("C:\\Users\\administrator")
      == "\\\\10.0.50.31\\C$\\Users\\administrator", share.to_unc("C:\\Users\\administrator"))
check("正斜杠路径 → UNC", share.to_unc("/Windows/Temp")
      == "\\\\10.0.50.31\\C$\\Windows\\Temp", share.to_unc("/Windows/Temp"))
check("相对路径 → 挂在根下", share.to_unc("Users\\administrator")
      == "\\\\10.0.50.31\\C$\\Users\\administrator", share.to_unc("Users\\administrator"))
check("已是 UNC 时原样返回", share.to_unc("\\\\10.0.50.31\\C$\\Users")
      == "\\\\10.0.50.31\\C$\\Users", share.to_unc("\\\\10.0.50.31\\C$\\Users"))
check("中文 + 空格路径不丢字符", share.to_unc("C:\\Program Files\\报表 2026")
      == "\\\\10.0.50.31\\C$\\Program Files\\报表 2026", share.to_unc("C:\\Program Files\\报表 2026"))
check("别的盘自动换成对应共享", share.to_unc("D:\\data")
      == "\\\\10.0.50.31\\D$\\data", share.to_unc("D:\\data"))

check("第一层目录的上级就是共享根", share.dirname(share.root + "\\Users") == share.root,
      share.dirname(share.root + "\\Users"))
check("共享根的上级还是自己（不会跑出共享）", share.dirname(share.root) == share.root,
      share.dirname(share.root))
check("带尾随反斜杠的根也归一", share.dirname(share.root + "\\\\") == share.root,
      share.dirname(share.root + "\\\\"))
check(".. 不会让路径越出共享根", share.to_unc("..\\..\\..") == share.root,
      share.to_unc("..\\..\\.."))
check("join 中文文件名正确", share.join(share.root + "\\Users", "张 三", "桌面")
      == "\\\\10.0.50.31\\C$\\Users\\张 三\\桌面", share.join(share.root + "\\Users", "张 三", "桌面"))
check("basename 取文件名", share.basename("C:\\a\\b.txt") == "b.txt", share.basename("C:\\a\\b.txt"))


# ---------------------------------------------------------------- [4] 共享不可用
print("\n[4] 共享连不上时：文件操作给人话，不抛内部异常")


class NoShare:
    root = ""

    def __getattr__(self, item):
        raise AssertionError(f"共享不可用时不该调用 {item}")


sess = WindowsSession("10.0.50.31", "administrator", "x")
sess.share = NoShare()
sess.root = ""
sess.file_error = "账号不是管理员，访问不了 C$"

for label, call in [
    ("列目录", lambda: sess.listdir("")),
    ("新建目录", lambda: sess.mkdir("x")),
    ("改名", lambda: sess.rename("a", "b")),
    ("删除", lambda: sess.remove("a", False)),
    ("读文本", lambda: sess.read_text("a")),
    ("上传", lambda: sess.upload(__file__, "")),
    ("下载", lambda: sess.download("a", str(Path(tempfile.mkdtemp()) / "a"))),
]:
    try:
        call()
        check(f"共享不可用时{label}应报错", False, "没有报错")
    except OSError as exc:
        check(f"共享不可用时{label}给人话错误", "C$" in str(exc) or "共享" in str(exc), str(exc))
    except Exception as exc:  # noqa: BLE001
        check(f"共享不可用时{label}不应抛 {type(exc).__name__}", False, str(exc))

sess.file_error = ""
try:
    sess.listdir("")
except OSError as exc:
    check("没有具体原因时也有兜底提示", "文件共享不可用" in str(exc), str(exc))

check("无共享时远程桌面仍算可用（不因文件通道失败而废）",
      sess.system == "windows" and sess.supports_dir is True, (sess.system, sess.supports_dir))
check("没有系统信息时信息行也不为空", bool(sess.info_text()), sess.info_text())

print()
if FAILS:
    print(f"失败 {len(FAILS)} 项：")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("全部通过")
