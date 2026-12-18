"""本地配置存储：服务器列表 + 多套 AI 参数 + 界面风格。

配置文件为纯 JSON，默认位于「exe 同目录 / config / servers.json」，可直接用记事本修改，
程序运行时会监视文件变化并自动重载（间隔 2 秒）。若程序目录不可写（例如装在
Program Files），自动回退到 %APPDATA%\\MyAIShell\\servers.json。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path

APP_NAME = "MyAIShell"
CONFIG_VERSION = 3
THEMES = ("dark", "eye", "light")

# 默认模型参数一律不内置任何地址或密钥：首次启动生成的配置里 api_key 为空，
# 由用户在「AI 设置」中自行填写。已存在的配置文件仍按原值读取。
DEFAULT_AI = {
    "base_url": "",
    "api_key": "",
    "model": "",
    "max_rounds": 16,
    "timeout": 120,
    "auto_readonly": True,
}


def _norm_profile(raw, index: int = 0) -> dict:
    """把一条模型配置归一化；手工改坏 JSON 也不会让程序起不来。"""
    raw = raw if isinstance(raw, dict) else {}
    return {
        "id": str(raw.get("id") or _new_id()),
        "name": str(raw.get("name") or f"模型 {index + 1}"),
        "base_url": str(raw.get("base_url") or ""),
        "api_key": str(raw.get("api_key") or ""),
        "model": str(raw.get("model") or ""),
        "max_rounds": _as_int(raw.get("max_rounds"), 16, 1, 60),
        "timeout": _as_int(raw.get("timeout"), 120, 10, 900),
        "auto_readonly": _as_bool(raw.get("auto_readonly", True)),
    }


def _default_profiles() -> list[dict]:
    first = _norm_profile(dict(DEFAULT_AI, name="千问（默认）"))
    return [first]


_ACL_WARNED: set[tuple[str, str]] = set()
_ACL_ACCESS_OK: set[str] = set()
_SID_CACHE = ""

# SYSTEM 与 Administrators：收紧时一并保留，避免备份 / 杀毒 / 管理员排障被挡；
# 相对默认 ACL 仍然去掉了 Users 与 Authenticated Users 的读取权限。
_SYSTEM_SID = "*S-1-5-18"
_ADMINS_SID = "*S-1-5-32-544"


def _current_sid() -> str:
    """取当前 Windows 用户的真实 SID（icacls 要求数字 SID 前加 *）。

    旧版写的是字面量 ``*SID``，icacls 报「安全 ID 结构无效」却仍返回 0，
    导致所谓「仅当前用户可读写」从未生效。这里改用 whoami /user 的真实 SID，
    并按输出文本判断成败，不能只看 returncode。结果进程内缓存，避免每条日志
    都起一次子进程。
    """
    global _SID_CACHE
    if _SID_CACHE:
        return _SID_CACHE
    import re
    import subprocess

    out = subprocess.check_output(["whoami", "/user"], timeout=5,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    text = out.decode("mbcs", errors="replace")
    match = re.search(r"S-1-\d+(?:-\d+)+", text)
    if not match:
        raise RuntimeError("无法取得当前用户 SID")
    _SID_CACHE = "*" + match.group(0)
    return _SID_CACHE


def _acl_failed(text: str) -> bool:
    """icacls 即使语法错误也可能返回 0，必须解析输出。"""
    low = text.lower()
    return (bool(re.search(r"处理\s*[1-9]\d*\s*个文件时失败", text))
            or "无效" in text or "拒绝访问" in text
            or "error" in low or "denied" in low or "invalid" in low)


def _run_icacls(path: Path, args: list[str]) -> None:
    """执行一次 icacls，失败抛 RuntimeError（附输出摘要）。"""
    if os.name != "nt" or not path.exists():
        return
    import subprocess

    proc = subprocess.run(
        ["icacls", str(path), *args],
        capture_output=True, timeout=5,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | 0x08000000,
    )
    text = (proc.stdout or b"").decode("mbcs", errors="replace") + \
           (proc.stderr or b"").decode("mbcs", errors="replace")
    if proc.returncode != 0 or _acl_failed(text):
        raise RuntimeError(text.strip()[:300] or f"icacls 返回 {proc.returncode}")


def _note_acl_failure(scope: str, path: Path, exc: Exception) -> None:
    """权限操作失败只写系统日志，每处一次；不弹模态框打断用户。

    以前这里会弹「安全提示」对话框，遇到属主是 Administrators 的旧日志文件
    （管理员身份跑过一次程序留下的）时，普通身份改不动 ACL，于是每次开程序
    都被拦一次，还把「拒绝访问」当成人身攻击式提示。日志已经脱敏，不需要
    独占；配置类失败记进 syslog 足够排查。
    """
    key = (scope, str(path))
    if key in _ACL_WARNED:
        return
    _ACL_WARNED.add(key)
    try:
        from . import syslog
        syslog.warning("acl", f"{scope}失败", f"{path}: {exc}")
    except Exception:
        pass


def _tighten(path: Path, rights: str) -> None:
    """收回继承，只给本人 + SYSTEM + Administrators 完全控制（用于含密码的配置）。"""
    if os.name != "nt" or not path.exists():
        return
    try:
        sid = _current_sid()
        _run_icacls(path, [
            "/inheritance:r",
            "/grant:r", f"{sid}:{rights}",
            "/grant:r", f"{_SYSTEM_SID}:(F)",
            "/grant:r", f"{_ADMINS_SID}:(F)",
        ])
    except Exception as exc:
        _note_acl_failure("收紧文件权限", path, exc)


def _restrict_file_acl(path: Path) -> None:
    """配置含明文密码（用户要求保留），用 ACL 收紧到仅本人与管理员可读写。"""
    _tighten(path, "F")


def _restrict_dir_acl(path: Path) -> None:
    _tighten(path, "(OI)(CI)(F)")


def _allow_dir_access(path: Path) -> None:
    """日志目录只做加法：恢复继承 + 追加本人完全控制，保证日志始终能打开。

    日志不是密码，不需要独占。旧版对 ``log\\`` 做了 /inheritance:r 且只授本人，
    结果管理员、SYSTEM、杀毒软件全被挡在外面；再遇到属主是 Administrators 的
    旧日志文件（管理员身份启动过一次就会留下），普通身份连 ACL 都改不动，
    于是报「拒绝访问」。这里不再收紧，也不会删掉任何已有的访问权。
    """
    if os.name != "nt" or not path.exists():
        return
    key = str(path)
    if key in _ACL_ACCESS_OK:
        return
    _ACL_ACCESS_OK.add(key)
    try:
        sid = _current_sid()
        _run_icacls(path, ["/inheritance:e"])
        _run_icacls(path, ["/grant", f"{sid}:(OI)(CI)(F)"])
    except Exception as exc:
        _note_acl_failure("日志目录可访问", path, exc)


def _sync_ai_mirror(data: dict) -> None:
    """``ai`` 是旧版字段：始终指向当前选中的模型，供只读的老代码使用。"""
    profiles = data.get("ai_profiles") or []
    active = str(data.get("ai_active") or "")
    chosen = next((p for p in profiles if p.get("id") == active), None)
    data["ai"] = dict(chosen if chosen is not None else (profiles[0] if profiles else DEFAULT_AI))


def base_dir() -> Path:
    """程序所在目录：打包后是 exe 同目录，源码运行时是项目根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def appdata_dir() -> Path:
    """用户级目录：程序目录不可写时的回退位置（同时也是配置备份位置）。

    兼容旧名：从 MyShell / NetShell 升上来的机器，若新目录还没有，就把老目录
    整个搬过来，避免用户升级后"服务器列表空了"。
    """
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    target = Path(base) / APP_NAME
    if not target.exists():
        for legacy in ("MyShell", "NetShell"):
            old = Path(base) / legacy
            if old.is_dir() and (old / "servers.json").exists():
                try:
                    shutil.copytree(old, target)
                except Exception:
                    pass
                break
    return target


def _writable(p: Path) -> bool:
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".write_probe"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False


_CONFIG_DIR: Path | None = None


def config_dir() -> Path:
    """优先程序目录下的 config 子目录，不可写则回退 %APPDATA%\\MyAIShell。

    注意：这里只决定「配置放哪」，不会从任何历史目录导入服务器数据。
    首次运行得到的是一份空配置，服务器一律由用户自己添加。
    """
    global _CONFIG_DIR
    if _CONFIG_DIR is not None:
        return _CONFIG_DIR
    candidates: list[Path] = []
    env = os.environ.get("MYAISHELL_HOME") or os.environ.get("MYSHELL_HOME")
    if env:
        # 便携部署 / 自动化测试可显式重定向；正式打包后不再无条件信任环境变量，
        # 否则同机恶意进程可把配置目录指到可控路径，加载伪造配置外带凭据。
        portable = ("--portable" in sys.argv
                    or (base_dir() / "portable.flag").exists())
        if not getattr(sys, "frozen", False) or portable:
            candidates.append(Path(env))
        else:
            try:
                from . import syslog
                syslog.warning("config", "忽略配置目录环境变量",
                               "正式构建需 --portable 或 portable.flag 才允许重定向")
            except Exception:
                pass
    candidates.append(base_dir() / "config")
    candidates.append(appdata_dir())
    chosen = appdata_dir()
    for c in candidates:
        if _writable(c):
            chosen = c
            break
    _CONFIG_DIR = chosen
    try:
        from . import syslog
        syslog.info("config", "实际配置目录", str(chosen))
    except Exception:
        pass
    return chosen


def config_path() -> Path:
    return config_dir() / "servers.json"


def display_path(p: Path | None = None) -> str:
    """相对程序目录的短路径，便于在界面里显示。"""
    p = Path(p) if p else config_path()
    try:
        return str(p.relative_to(base_dir()))
    except Exception:
        return str(p)


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _as_int(value, default: int, lo: int = 0, hi: int = 0) -> int:
    """把用户手写的值转成整数；转不动就用默认值（配置是手工可编辑的，不能崩）。"""
    try:
        num = int(str(value).strip()) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        return default
    if lo and num < lo:
        return default if default >= lo else lo
    if hi and num > hi:
        return default if default <= hi else hi
    return num


def _as_bool(value, default: bool = True) -> bool:
    """``"false"`` / ``"0"`` / ``"no"`` 都得认成 False（``bool("false")`` 是 True）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("false", "0", "no", "off", "n", ""):
            return False
        if text in ("true", "1", "yes", "on", "y"):
            return True
    return default


def empty_config() -> dict:
    """全新配置：没有任何服务器，一套默认模型，深色主题。"""
    profiles = _default_profiles()
    data = {
        "version": CONFIG_VERSION,
        "ai_profiles": profiles,
        "ai_active": profiles[0]["id"],
        "ui": {"theme": "dark"},
        # 帮助菜单里的「赞助」是否显示：1 显示，0 不显示（默认不显示）
        "showDonate": 0,
        "groups": [],
        "servers": [],
        "hosts": {},
        # 最近连接的服务器（sid 列表，最新在前）与可编辑快捷命令
        "recent_servers": [],
        "quick_commands": [
            {"label": "查看磁盘使用率", "cmd": "df -h"},
            {"label": "查看内存占用", "cmd": "free -h"},
            {"label": "查看系统负载", "cmd": "uptime"},
            {"label": "查看监听端口", "cmd": "ss -tlnp"},
            {"label": "查看最近登录", "cmd": "last -n 10"},
            {"label": "查看大文件", "cmd": "du -ah /var/log | sort -rh | head -20"},
        ],
    }
    _sync_ai_mirror(data)
    return data


class ConfigStore:
    """线程安全的配置读写。"""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else config_path()
        self._lock = threading.RLock()
        self.data: dict = empty_config()
        self._mtime = 0.0
        self.load()

    # ---------------- 读写 ----------------
    def load(self, preserve_on_error: bool = False) -> bool:
        """读配置；``preserve_on_error=True`` 时解析失败保留内存旧值。

        记事本是原地写入，读到半写 JSON 时如果直接清空内存，随后任何 UI 保存
        都会用空配置覆盖 servers.json。因此先重试，再决定是否重建。
        """
        with self._lock:
            if not self.path.exists():
                if preserve_on_error:
                    return False
                self.data = empty_config()
                self.save()
                return True
            data = None
            raw = ""
            for attempt in range(3):
                try:
                    raw = self.path.read_text(encoding="utf-8")
                    data = json.loads(raw) if raw.strip() else empty_config()
                    break
                except Exception:
                    data = None
                    if attempt < 2:
                        time.sleep(0.12)
            if data is None:
                if preserve_on_error:
                    try:
                        from . import syslog
                        syslog.warning("config", "配置暂不可解析，保留内存旧值", str(self.path))
                    except Exception:
                        pass
                    return False
                # 文件确实被改坏：脱敏备份后重建，避免程序起不来。
                try:
                    from .redact import mask_config_text
                    bad_path = self.path.with_suffix(".bad.json")
                    bad_path.write_text(mask_config_text(raw), encoding="utf-8")
                    _restrict_file_acl(bad_path)
                except Exception:
                    pass
                data = empty_config()
            if not isinstance(data, dict):
                data = empty_config()
            # 老配置里没有 showDonate：下面按默认 0 归一，读完再一次性补写回文件，
            # 让用户能直接在 servers.json 里看到这个开关（改成 1 即显示赞助）。
            had_donate = "showDonate" in data
            old_version = _as_int(data.get("version"), 1, 1)
            data["version"] = CONFIG_VERSION
            data.setdefault("servers", [])
            data.setdefault("groups", [])
            # ---- 多套 AI 模型：新增 ai_profiles / ai_active，旧版单套 ai 自动升级
            raw_profiles = data.get("ai_profiles")
            profiles = []
            if isinstance(raw_profiles, list):
                for i, item in enumerate(raw_profiles):
                    if isinstance(item, dict):
                        profiles.append(_norm_profile(item, i))
            if not profiles:
                old_ai = data.get("ai") if isinstance(data.get("ai"), dict) else {}
                merged = dict(DEFAULT_AI)
                # 接口地址 / 模型名 / key 允许被用户清空（清空后自然语言指令区置灰）
                optional = ("base_url", "model", "api_key")
                merged.update({
                    k: v for k, v in old_ai.items()
                    if v is not None and (v != "" or k in optional)
                })
                if old_version < 2 and _as_int(merged.get("max_rounds"), 0) < 16:
                    merged["max_rounds"] = 16
                merged["name"] = "千问（默认）"
                profiles = [_norm_profile(merged)]
            seen: set[str] = set()
            unique = []
            for p in profiles:
                if p["id"] in seen:
                    p["id"] = _new_id()
                seen.add(p["id"])
                unique.append(p)
            data["ai_profiles"] = unique
            active = str(data.get("ai_active") or "")
            if active not in seen:
                active = unique[0]["id"]
            data["ai_active"] = active
            # ---- 界面风格
            ui = data.get("ui") if isinstance(data.get("ui"), dict) else {}
            style = str(ui.get("theme") or "dark").lower()
            data["ui"] = {"theme": style if style in THEMES else "dark"}
            # 赞助入口：0=不显示（默认，含旧配置无此键的情况），1=显示
            data["showDonate"] = 1 if _as_int(data.get("showDonate"), 0, 0, 1) else 0
            _sync_ai_mirror(data)
            # 归一化每条服务器记录
            clean = []
            raw_servers = data["servers"] if isinstance(data.get("servers"), list) else []
            for s in raw_servers:
                if not isinstance(s, dict):
                    continue
                # 类型（linux / windows）必须原样保留：以前这里漏了它，重启后
                # 服务器记录里的 system 就没了，双击 Windows 主机会先按 Linux
                # 去连一遍，白等十几秒才切到远程桌面。
                kind = str(s.get("system") or "").strip().lower()
                clean.append(
                    {
                        "id": str(s.get("id") or _new_id()),
                        "name": str(s.get("name") or s.get("host") or "未命名"),
                        "system": kind if kind in ("linux", "windows") else "",
                        "group": str(s.get("group") or "默认"),
                        "host": str(s.get("host") or "").strip(),
                        "port": _as_int(s.get("port"), 22, 1, 65535),
                        "username": str(s.get("username") or "root"),
                        "password": str(s.get("password") or ""),
                        "remember": _as_bool(s.get("remember", True)),
                        "note": str(s.get("note") or ""),
                        # 旧设备 SHA-1 兼容：默认关闭，仅在服务器设置里显式勾选才启用
                        "legacy_sha1": _as_bool(s.get("legacy_sha1", False), False),
                        # 可选私钥认证：填写路径后优先用私钥，否则沿用密码认证
                        "key_path": str(s.get("key_path") or ""),
                        "key_passphrase": str(s.get("key_passphrase") or ""),
                    }
                )
            data["servers"] = clean
            # 分组：必须是字符串列表，且包含所有服务器用到的分组
            # （手工把 groups 写成字符串时，后面的 append 会炸）
            raw_groups = data.get("groups")
            groups = [g for g in raw_groups if isinstance(g, str) and g] \
                if isinstance(raw_groups, list) else []
            for s in clean:
                if s["group"] not in groups:
                    groups.append(s["group"])
            data["groups"] = groups
            # 系统类型记忆：host -> {system, port, rdp_port}，连过一次就不用再探测
            raw_hosts = data.get("hosts") if isinstance(data.get("hosts"), dict) else {}
            hosts = {}
            for key, val in raw_hosts.items():
                if not isinstance(val, dict):
                    continue
                system = str(val.get("system") or "").lower()
                if system not in ("linux", "windows"):
                    continue
                try:
                    hosts[str(key)] = {
                        "system": system,
                        "port": _as_int(val.get("port"), 22, 1, 65535),
                        "rdp_port": _as_int(val.get("rdp_port"), 3389, 1, 65535),
                        # 记住「这个端口上确实没有 SSH」，省掉每次连接再等一次超时
                        "ssh_absent_port": _as_int(val.get("ssh_absent_port"), 0, 0, 65535),
                        "ssh_absent_at": float(val.get("ssh_absent_at") or 0),
                    }
                except (TypeError, ValueError):
                    continue
            data["hosts"] = hosts
            # 最近会话：sid 字符串列表，去重、只保留仍存在的服务器
            valid_ids = {s["id"] for s in clean}
            raw_recent = data.get("recent_servers")
            recent = []
            if isinstance(raw_recent, list):
                for sid in raw_recent:
                    sid = str(sid)
                    if sid in valid_ids and sid not in recent:
                        recent.append(sid)
            data["recent_servers"] = recent[:20]
            # 快捷命令：{label, cmd} 列表
            raw_quick = data.get("quick_commands")
            quick = []
            if isinstance(raw_quick, list):
                for q in raw_quick:
                    if not isinstance(q, dict):
                        continue
                    label = str(q.get("label") or "").strip()
                    cmd = str(q.get("cmd") or "").strip()
                    if label and cmd:
                        quick.append({"label": label, "cmd": cmd})
            data["quick_commands"] = quick
            self.data = data
            try:
                self._mtime = self.path.stat().st_mtime
            except OSError:
                self._mtime = 0.0
            if not had_donate:
                # 只补这一次；写失败（目录只读等）不影响启动，下次再说
                try:
                    self.save()
                except Exception:
                    pass
            return True

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            _restrict_file_acl(tmp)
            os.replace(tmp, self.path)
            _restrict_file_acl(self.path)
            _restrict_dir_acl(self.path.parent)
            try:
                self._mtime = self.path.stat().st_mtime
            except OSError:
                self._mtime = 0.0

    def reload_if_changed(self) -> bool:
        """外部修改后自动重载，返回是否发生变化。"""
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return False
        if abs(mtime - self._mtime) < 0.01:
            return False
        # 文件可能正在被写入：load 内部重试 3 次；仍解析失败就保留内存旧配置，
        # 并且不刷新 _mtime，下一轮监视还会再试。
        return self.load(preserve_on_error=True)

    # ---------------- 查询 ----------------
    @property
    def ai(self) -> dict:
        """当前选中的模型（旧版只读接口保持不变）。"""
        with self._lock:
            return dict(self.data.get("ai") or DEFAULT_AI)

    def update_ai(self, **kwargs) -> None:
        """兼容旧调用：把参数写进当前选中的模型。"""
        with self._lock:
            profiles = self.data.get("ai_profiles") or []
            active = self.data.get("ai_active")
            target = next((p for p in profiles if p.get("id") == active), None)
            if target is None and profiles:
                target = profiles[0]
            if target is None:
                return
            for key, value in kwargs.items():
                if key in ("base_url", "api_key", "model", "name",
                           "max_rounds", "timeout", "auto_readonly"):
                    target[key] = value
            _sync_ai_mirror(self.data)
            self.save()

    # ---------------- 多模型 ----------------
    def ai_profiles(self) -> list[dict]:
        with self._lock:
            return [dict(p) for p in self.data.get("ai_profiles", [])]

    def active_ai_id(self) -> str:
        with self._lock:
            return str(self.data.get("ai_active") or "")

    def set_active_ai(self, pid: str) -> dict | None:
        """切换当前模型，返回该模型配置；id 不存在返回 None。"""
        with self._lock:
            match = next((p for p in self.data.get("ai_profiles", [])
                          if p.get("id") == str(pid)), None)
            if match is None:
                return None
            self.data["ai_active"] = match["id"]
            _sync_ai_mirror(self.data)
            self.save()
            return dict(match)

    def replace_ai_profiles(self, profiles: list[dict], active_id: str = "") -> None:
        """设置对话框一次性写回全部模型；至少保留一条，避免自然语言区无配置可用。"""
        with self._lock:
            clean = [_norm_profile(p, i) for i, p in enumerate(profiles or [])]
            if not clean:
                clean = _default_profiles()
            seen: set[str] = set()
            for p in clean:
                if p["id"] in seen:
                    p["id"] = _new_id()
                seen.add(p["id"])
            self.data["ai_profiles"] = clean
            self.data["ai_active"] = active_id if active_id in seen else clean[0]["id"]
            _sync_ai_mirror(self.data)
            self.save()

    def delete_ai_profile(self, pid: str) -> bool:
        """删除一条模型；最后一条不允许删。删的是当前模型时自动切到第一条。"""
        with self._lock:
            profiles = self.data.get("ai_profiles") or []
            if len(profiles) <= 1:
                return False
            kept = [p for p in profiles if p.get("id") != str(pid)]
            if len(kept) == len(profiles):
                return False
            self.data["ai_profiles"] = kept
            if self.data.get("ai_active") == str(pid):
                self.data["ai_active"] = kept[0]["id"]
            _sync_ai_mirror(self.data)
            self.save()
            return True

    # ---------------- 最近会话 ----------------
    def recent_sids(self) -> list[str]:
        with self._lock:
            return [str(s) for s in self.data.get("recent_servers", [])]

    def touch_recent(self, sid: str) -> None:
        """把服务器提到最近列表最前，去重并限量；本机命令行等临时会话不记录。"""
        sid = str(sid)
        if not sid or sid == "local":
            return
        with self._lock:
            recent = [str(s) for s in self.data.get("recent_servers", [])]
            recent = [s for s in recent if s != sid]
            recent.insert(0, sid)
            self.data["recent_servers"] = recent[:20]
            self.save()

    # ---------------- 快捷命令 ----------------
    def quick_commands(self) -> list[dict]:
        with self._lock:
            return [dict(q) for q in self.data.get("quick_commands", [])]

    def replace_quick_commands(self, items: list[dict]) -> None:
        with self._lock:
            clean = []
            for q in items or []:
                if not isinstance(q, dict):
                    continue
                label = str(q.get("label") or "").strip()
                cmd = str(q.get("cmd") or "").strip()
                if label and cmd:
                    clean.append({"label": label, "cmd": cmd})
            self.data["quick_commands"] = clean
            self.save()

    # ---------------- 界面风格 ----------------
    @property
    def show_donate(self) -> bool:
        """帮助菜单是否显示「赞助」：由 servers.json 的 showDonate 控制，默认 0（不显示）。"""
        with self._lock:
            return _as_int(self.data.get("showDonate"), 0, 0, 1) == 1

    @property
    def ui_theme(self) -> str:
        with self._lock:
            return str((self.data.get("ui") or {}).get("theme") or "dark")

    def set_ui_theme(self, name: str) -> str:
        style = str(name or "").lower()
        if style not in THEMES:
            style = "dark"
        with self._lock:
            ui = self.data.get("ui")
            if not isinstance(ui, dict):
                ui = {}
            ui["theme"] = style          # 保留 splitter 尺寸等其它 UI 键
            self.data["ui"] = ui
            self.save()
        return style

    def side_splitter_sizes(self) -> tuple[int, int] | None:
        """左侧「服务器树 / 最近会话与快捷命令」的垂直分隔条尺寸。"""
        with self._lock:
            ui = self.data.get("ui") or {}
            sizes = ui.get("side_splitter") if isinstance(ui, dict) else None
            if (isinstance(sizes, list) and len(sizes) == 2
                    and all(isinstance(x, (int, float)) and x > 0 for x in sizes)):
                return int(sizes[0]), int(sizes[1])
        return None

    def set_side_splitter_sizes(self, tree_h: int, panel_h: int) -> None:
        with self._lock:
            ui = self.data.get("ui")
            if not isinstance(ui, dict):
                ui = {}
            if ui.get("side_splitter") == [int(tree_h), int(panel_h)]:
                return
            ui["side_splitter"] = [max(80, int(tree_h)), max(80, int(panel_h))]
            self.data["ui"] = ui
            self.save()

    def servers(self) -> list[dict]:
        with self._lock:
            return [dict(s) for s in self.data.get("servers", [])]

    def groups(self) -> list[str]:
        with self._lock:
            gs = list(self.data.get("groups") or [])
            for s in self.data.get("servers", []):
                if s.get("group") and s["group"] not in gs:
                    gs.append(s["group"])
            return gs

    def get(self, sid: str) -> dict | None:
        with self._lock:
            for s in self.data.get("servers", []):
                if s["id"] == sid:
                    return dict(s)
        return None

    # ---------------- 增删改 ----------------
    def upsert(self, server: dict) -> dict:
        with self._lock:
            rec = dict(server)
            rec.setdefault("id", _new_id())
            rec.setdefault("group", "默认")
            rec.setdefault("port", 22)
            rec.setdefault("remember", True)
            rec.setdefault("note", "")
            rec.setdefault("legacy_sha1", False)
            rec.setdefault("key_path", "")
            rec.setdefault("key_passphrase", "")
            lst = self.data.setdefault("servers", [])
            for i, s in enumerate(lst):
                if s["id"] == rec["id"]:
                    lst[i] = rec
                    break
            else:
                lst.append(rec)
            groups = self.data.setdefault("groups", [])
            if rec["group"] not in groups:
                groups.append(rec["group"])
            self.save()
            return rec

    def delete(self, sid: str) -> None:
        with self._lock:
            self.data["servers"] = [s for s in self.data.get("servers", []) if s["id"] != sid]
            self.save()

    def save_password(self, sid: str, password: str, remember: bool) -> None:
        """登录成功后按"记住密码"开关回写。"""
        with self._lock:
            for s in self.data.get("servers", []):
                if s["id"] == sid:
                    s["password"] = password if remember else ""
                    s["remember"] = remember
                    self.save()
                    return

    def save_credentials(self, sid: str, username: str = "", password: str = "",
                         remember: bool = True) -> None:
        """登录成功后把这次实际用的用户名/密码写回。

        新建连接时用户名和密码都允许留空，第一次登录才输入；连上之后必须
        记住，否则下次双击又要重输一遍。用户名只在非空时覆盖（别把已有的
        账号抹成空串）。
        """
        with self._lock:
            for s in self.data.get("servers", []):
                if s["id"] != sid:
                    continue
                changed = False
                user = str(username or "").strip()
                if user and s.get("username") != user:
                    s["username"] = user
                    changed = True
                pwd = password if remember else ""
                if s.get("password") != pwd:
                    s["password"] = pwd
                    changed = True
                if bool(s.get("remember", True)) != bool(remember):
                    s["remember"] = remember
                    changed = True
                if changed:
                    self.save()
                return

    # ---------------- 系统类型记忆 ----------------
    def host_record(self, host: str) -> dict:
        """这台机器的完整记录：``{"system": "linux"|"windows", "port": .., "rdp_port": ..}``。"""
        key = (host or "").strip()
        with self._lock:
            item = dict((self.data.get("hosts") or {}).get(key) or {})
        if str(item.get("system") or "") not in ("linux", "windows"):
            return {}
        return item

    def host_system(self, host: str) -> str:
        """这台机器上次连的时候是什么系统；没记录过返回空串。"""
        return str(self.host_record(host).get("system") or "")

    def remember_host_system(self, host: str, system: str,
                             port: int = 22, rdp_port: int = 3389,
                             ssh_absent_port: int | None = None) -> None:
        """连上之后记住系统类型，下次省掉探测。

        ``ssh_absent_port`` 传端口号表示「这个端口上确认没有 SSH」；传 None
        表示沿用已有记录里的值（别把之前查到的结论覆盖掉）。
        """
        key = (host or "").strip()
        system = str(system or "").lower()
        if not key or system not in ("linux", "windows"):
            return
        with self._lock:
            hosts = self.data.setdefault("hosts", {})
            old = hosts.get(key) or {}
            old_absent = int(old.get("ssh_absent_port") or 0)
            old_at = float(old.get("ssh_absent_at") or 0)
            if ssh_absent_port is None:
                ssh_absent_port = old_absent
                absent_at = old_at
            else:
                # 结论变了才刷新时间戳，否则保留上次查到的时刻
                absent_at = time.time() if int(ssh_absent_port or 0) != old_absent else old_at
            if not int(ssh_absent_port or 0):
                absent_at = 0.0
            item = {"system": system, "port": int(port or 22), "rdp_port": int(rdp_port or 3389),
                    "ssh_absent_port": int(ssh_absent_port or 0),
                    "ssh_absent_at": float(absent_at)}
            if old == item:
                return
            hosts[key] = item
            self.save()

    def forget_host_system(self, host: str) -> None:
        """记录过期（例如对方关掉了 SSH）时清掉，下次重新判定。"""
        key = (host or "").strip()
        with self._lock:
            hosts = self.data.get("hosts") or {}
            if key in hosts:
                hosts.pop(key, None)
                self.save()
