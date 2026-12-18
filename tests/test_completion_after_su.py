"""su 切换用户后 Tab 补全：主 SFTP 无权读私有目录时按新用户身份回退。

运行：python tests/test_completion_after_su.py
"""
import os
import stat
import sys
from contextlib import ExitStack
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from myaishell import ssh_session as ssh_mod  # noqa: E402
from myaishell.completer import complete, replacement  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


class FakeAttr:
    def __init__(self, name, mode):
        self.filename = name
        self.st_mode = mode
        self.st_size = 100
        self.st_mtime = 1
        self.st_uid = 1000
        self.st_gid = 1000


class FakeSFTP:
    def __init__(self, names=()):
        self.names = list(names)

    def listdir_attr(self, path):
        return [FakeAttr(n, stat.S_IFREG | 0o644) if n != "scripts"
                else FakeAttr(n, stat.S_IFDIR | 0o755) for n in self.names]

    def stat(self, path):
        return FakeAttr(".", stat.S_IFDIR | 0o755)

    def normalize(self, path):
        return "/xxdata/users/lianghua"

    def close(self):
        pass


class DeniedSFTP(FakeSFTP):
    def listdir_attr(self, path):
        raise PermissionError(13, "Permission denied")


class FakeClient:
    calls = []

    def __init__(self):
        self.policy = None
        FakeClient.calls.append(self)

    def set_missing_host_key_policy(self, policy):
        self.policy = policy

    def connect(self, **kwargs):
        self.kwargs = kwargs
        # 真实 paramiko 会在握手时调用策略；假客户端在这里模拟同一步
        self.policy.missing_host_key(self, kwargs["hostname"], object())

    def open_sftp(self):
        return FakeSFTP(["main.py", "scripts", "README.md"])

    def close(self):
        pass


def make_session():
    s = ssh_mod.SSHSession("10.0.0.1", 22, "xuexinkeji", "login-secret")
    s.host = "10.0.0.1"
    s.port = 22
    s.username = "xuexinkeji"
    s.cwd = "/xxdata/users/lianghua/ai/ComfyUI"
    s.user = "xuexinkeji"
    s.login_user = "xuexinkeji"
    s.sftp = lambda: DeniedSFTP()
    return s


def accept_host(fp="SHA256:good"):
    return (
        patch.object(ssh_mod.paramiko, "SSHClient", FakeClient),
        patch.object(ssh_mod, "_load_known_hosts", lambda: {"10.0.0.1:22": "SHA256:good"}),
        patch.object(ssh_mod, "_fingerprint", lambda key: fp),
    )


print("[1] 权限失败时按 su 用户身份回退")
FakeClient.calls.clear()
s = make_session()
s.user = "lianghua"
s._switch_passwords["lianghua"] = "su-secret"
with ExitStack() as stack:
    for p in accept_host():
        stack.enter_context(p)
    entries = s.listdir(s.cwd)
names = [e["name"] for e in entries]
check("列出 lianghua 私有目录", "main.py" in names, names)
check("目录项带 is_dir", any(e["name"] == "scripts" and e["is_dir"] for e in entries))
check("用新用户凭据另开连接",
      FakeClient.calls and FakeClient.calls[0].kwargs.get("username") == "lianghua"
      and FakeClient.calls[0].kwargs.get("password") == "su-secret", FakeClient.calls)
check("客户端缓存复用", "lianghua" in s._switch_sftp)
check("~ 解析到新用户家目录", s.home_dir() == "/xxdata/users/lianghua")

print("[2] 补全链路：mai -> main.py")
info = complete("mai", s.cwd, s.home_dir(), s.listdir)
check("命中 main.py", info is not None and [m["name"] for m in info["matches"]] == ["main.py"], info)
check("补成 main.py 加空格", replacement(info)["word"] == "main.py ")

print("[3] 没有 su 密码时不回退")
FakeClient.calls.clear()
s2 = make_session()
s2.user = "lianghua"
try:
    s2.listdir(s2.cwd)
    check("权限错误照常抛出", False)
except PermissionError:
    check("权限错误照常抛出", True)
check("不新建连接", not FakeClient.calls)

print("[4] 主机指纹变更时拒绝")
FakeClient.calls.clear()
s3 = make_session()
s3.user = "lianghua"
s3._switch_passwords["lianghua"] = "su-secret"
with ExitStack() as stack:
    for p in accept_host(fp="SHA256:attacker"):
        stack.enter_context(p)
    try:
        s3.listdir(s3.cwd)
        check("拒绝中间人密钥", False)
    except PermissionError:
        check("拒绝中间人密钥", True)
check("失败后忘掉密码", "lianghua" not in s3._switch_passwords)

print("[5] 关闭连接清掉内存密码")
s4 = make_session()
s4.user = "lianghua"
s4._switch_passwords["lianghua"] = "su-secret"
s4.close()
check("密码不残留", not s4._switch_passwords and not s4._switch_sftp)

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS}")
    sys.exit(1)
print("全部通过")
