"""交互式命令识别。

MyAIShell 的命令执行方式是「常驻 shell + 发一行命令 + 等结束标记」。需要人机交互的
命令会把这条会话占住：``vi`` 要按键、``mysql`` 要敲 SQL、``tail -f`` 一直不返回。

同一条命令有两种处理方式：

  * **手动输入**（用户在命令行里敲）走 ``interactive_kind``：会话切进交互透传模式，
    用户的每次回车直接送进远端程序，程序退出后回到命令行。用户想用就能用。
  * **无人值守路径**（AI 代理、批量执行、兜底方案）走 ``interactive_reason``：
    没有人能敲键盘，直接跳过并给出替代写法，避免把会话卡死。

只有 ``yes`` 这种纯输出洪水例外（类型 ``flood``）：接进来也没有意义，界面会被刷死。
"""
from __future__ import annotations

import shlex

# 需要读密码 / 独占终端的命令
_EDITORS = {"vi", "vim", "nvim", "nano", "emacs", "pico", "joe", "mcedit", "ed"}
_PAGERS = {"less", "more", "most", "pg"}
_MONITORS = {"top", "htop", "atop", "btop", "gotop", "iotop", "nmon", "watch", "screen", "tmux", "byobu"}
_SHELLS = {"bash", "sh", "zsh", "ksh", "csh", "tcsh", "fish", "dash"}
_REPLS = {"python", "python2", "python3", "ipython", "node", "irb", "perl", "ruby", "lua", "php"}
_DB_CLIENTS = {"mysql", "psql", "sqlite3", "mongo", "mongosh", "redis-cli", "clickhouse-client"}
# sudo 的「切一个 shell 出来」选项
_SHELL_FLAGS = {"-i", "-s", "--login", "--shell"}

# 交互类型 -> 界面上的中文说法（"已进入交互模式"后面跟的那句）
KIND_TEXT = {
    "editor": "全屏编辑器",
    "pager": "分页器",
    "monitor": "实时监视界面",
    "repl": "交互式解释器",
    "shell": "另一个 shell",
    "db": "数据库客户端",
    "remote": "远程登录会话",
    "passwd": "改密码程序",
    "follow": "持续跟随输出",
    "ping": "持续发包",
    "read": "交互式读取",
    "sudo su": "连续两次密码",
    "flood": "无限输出",
}


def _segments(cmd: str) -> list[tuple[str, str]]:
    """按 ; && || | 换行 切分，返回 [(片段, 分隔符)]，忽略引号内的分隔符。"""
    parts: list[tuple[str, str]] = []
    buf: list[str] = []
    quote = None
    sep = ""
    i = 0
    while i < len(cmd):
        ch = cmd[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "\"'`":
            quote = ch
            buf.append(ch)
            i += 1
            continue
        two = cmd[i:i + 2]
        if two in ("&&", "||"):
            parts.append(("".join(buf), sep))
            buf, sep = [], two
            i += 2
            continue
        if ch in ";|\n":
            parts.append(("".join(buf), sep))
            buf, sep = [], ch
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append(("".join(buf), sep))
    return [(s.strip(), p) for s, p in parts if s.strip()]


def _tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment, posix=True)
    except ValueError:
        return segment.split()


def _strip_wrappers(tokens: list[str]) -> list[str]:
    """去掉 VAR=val、nohup、command、timeout N、sudo 等前缀，找到真正在跑的程序。"""
    out = list(tokens)
    while out:
        head = out[0]
        if "=" in head and not head.startswith("-") and head.split("=", 1)[0].isidentifier():
            out.pop(0)          # FOO=bar cmd
            continue
        if head in ("nohup", "command", "builtin", "exec", "time"):
            out.pop(0)
            continue
        if head == "timeout":
            out.pop(0)
            while out and out[0].startswith("-"):
                out.pop(0)
            if out:
                out.pop(0)      # timeout 10
            continue
        if head == "sudo":
            out.pop(0)
            take_next = False
            while out and out[0].startswith("-"):
                flag = out.pop(0)
                if flag in ("-u", "--user", "-g", "--group", "-p", "--prompt"):
                    take_next = True
            if take_next and out:
                out.pop(0)      # sudo -u root cmd 里的 root
            continue
        break
    return out


def interactive_reason(cmd: str) -> str:
    """命令不能交给「无人值守」的执行路径时，返回「原因 + 替代建议」，否则返回空串。

    这个判定只服务于 AI 代理和后台批量执行 —— 它们没有人可以敲键盘。
    手动输入走的是 ``interactive_kind``：会话会切进交互透传模式，用户照样能用。
    """
    return _classify(cmd)[1]


def interactive_kind(cmd: str) -> str:
    """命令需要人机交互时返回类型，否则返回空串。

    UI 拿到非空且不是 ``flood`` 的类型就切到交互透传模式：用户的每次回车直接送进
    远端程序（mysql 里敲 SQL、vi 里敲 ``:wq``），程序退出后点「结束交互」回到命令行。
    """
    return _classify(cmd)[0]


def kind_label(kind: str) -> str:
    """类型的中文说明，用于界面上那句「已进入交互模式」。"""
    return KIND_TEXT.get(kind, kind)


def _classify(cmd: str) -> tuple[str, str]:
    """返回 (交互类型, 给 AI 看的说明)。类型为空表示可以直接跑。"""
    for segment, prev_sep in _segments(cmd):
        raw = _tokens(segment)
        if raw and raw[0].rsplit("/", 1)[-1] == "sudo":
            if len(raw) > 1 and raw[1] == "su":
                return "sudo su", _fmt("sudo su", "会连续追问两次密码（先 sudo 再 su），密码框只能回答一次",
                                       "直接用 `sudo -i` 切到 root，或 `sudo -n 命令` 单条执行")
        tokens = _strip_wrappers(raw)
        if not tokens:
            continue
        name = tokens[0].rsplit("/", 1)[-1]
        args = tokens[1:]
        piped = prev_sep == "|"

        if name == "passwd":
            return "passwd", _fmt("passwd", "会连续追问旧密码、新密码、确认密码三次",
                                  "请在交互模式下手工输入；不要在命令行里写明文密码，避免进入历史与日志")

        if name in ("ssh", "telnet", "ftp", "sftp"):
            return "remote", _fmt(name, "会建立新的交互式会话并等待登录",
                                  f"在本机用 {name} 客户端连接，或改成一次性执行远端命令")

        if name in _EDITORS:
            return "editor", _fmt(name, "是全屏编辑器，会接管输入",
                                  "用 `sed -i` 或 `cat > 文件 <<'EOF'` 改写文件")

        if name in _MONITORS:
            if name == "top" and any(a in ("-b", "-n") for a in args):
                continue        # top -b -n1 是批处理模式，不卡
            return "monitor", _fmt(name, "会持续刷新界面并接管按键",
                                   "用 `ps aux --sort=-%cpu | head` 或 `top -b -n1 | head -20` 取一次快照")

        if name in _PAGERS and not piped:
            return "pager", _fmt(name, "会停在分页界面等待按键",
                                 "改用 `head -n 50 文件` 或 `cat 文件 | head`")

        if name in _SHELLS or name in _REPLS:
            if not args or all(a.startswith("-") for a in args):
                if any(a in ("-V", "-v", "--version", "-h", "--help") for a in args):
                    continue        # python -V 这类查版本命令会立即退出
                kind = "shell" if name in _SHELLS else "repl"
                return kind, _fmt(name, "不带参数时会进入交互式解释器",
                                  f"用 {name} -c '……' 或 {name} 脚本文件 一次性执行")

        if name in _DB_CLIENTS and not piped:
            if not any(a in ("-e", "--execute", "-c", "--command") or a.startswith("--eval") for a in args):
                return "db", _fmt(name, "不带 -e 时会进入交互式客户端",
                                  f"用 {name} -e 'SQL' 执行单条语句")

        if name in ("read", "visudo", "crontab") and (name != "crontab" or "-e" in args):
            return "read", _fmt(name, "需要交互式输入",
                                "crontab 用 `crontab 文件名` 直接导入；其余建议在本地终端操作")

        if name in ("tail", "journalctl") and any(
                a in ("-f", "-F", "--follow") or a.startswith("--follow=") for a in args):
            return "follow", _fmt(f"{name} -f", "会一直跟随输出，让会话被独占",
                                  f"改用 timeout 15 {name} -f 目标，到点自动结束")

        if name == "ping" and not any(a.startswith("-c") or a.startswith("-w") for a in args):
            return "ping", _fmt("ping", "不带次数会一直发包",
                                "改用 `ping -c 4 主机`")

        if name == "yes":
            return "flood", _fmt("yes", "会无限输出，把界面刷死",
                                 "用 `yes | head -n 1` 这类方式限流")

    return "", ""


def _fmt(name: str, why: str, hint: str) -> str:
    """原因和替代写法分两行，避免在终端里被横向截断。"""
    return f"{name} {why}。\n建议：{hint.replace('`', '')}"


def _sudo_flags(args: list[str]) -> set[str]:
    """把 sudo 的选项拆成集合，``-iu root`` 这种合并写法也认。"""
    flags: set[str] = set()
    for a in args:
        if not a.startswith("-") or a == "-":
            continue
        if a.startswith("--"):
            flags.add(a.split("=", 1)[0])
        else:
            flags.update("-" + c for c in a[1:])
    return flags


def _sudo_user(args: list[str]) -> str:
    """sudo -u / -iu / --user= 后面跟的目标用户，默认 root。"""
    for i, a in enumerate(args):
        if a.startswith("--user="):
            return a.split("=", 1)[1]
        if a in ("-u", "--user") and i + 1 < len(args):
            return args[i + 1]
        if a.startswith("-u") and not a.startswith("--") and len(a) > 2:
            return a[2:]
        if a.startswith("-") and not a.startswith("--") and "u" in a[1:] and i + 1 < len(args):
            return args[i + 1]
    return "root"


def password_reason(cmd: str) -> str:
    """命令会停下来等密码时返回一句说明（走密码输入框），否则返回空串。"""
    return _password_hit(cmd)[1]


def password_program(cmd: str) -> str:
    """需要密码时返回是哪个程序在要（su / sudo），否则空串。"""
    return _password_hit(cmd)[0]


def _password_hit(cmd: str) -> tuple[str, str]:
    """返回 (程序名, 说明)。只有「一问一答」的单次密码提示才算：

    ``su``、``sudo 命令``；``sudo -n`` 是免密模式，不需要人工输入。
    """
    for segment, _sep in _segments(cmd):
        raw = _tokens(segment)
        if not raw:
            continue
        if "=" in raw[0] and not raw[0].startswith("-"):
            raw = _strip_wrappers(raw) or raw    # FOO=bar sudo cmd
        if not raw:
            continue
        name = raw[0].rsplit("/", 1)[-1]
        args = raw[1:]
        if name == "su":
            return "su", "su 需要输入目标账号（通常是 root）的密码"
        if name == "sudo":
            flags = _sudo_flags(args)
            if flags & {"-n", "--non-interactive"}:
                continue                       # 免密模式，不需要密码框
            if args and args[0] == "su":
                return "sudo", "sudo su 会连续追问两次密码，密码框只能回答一次"
            if flags & _SHELL_FLAGS:
                target = _sudo_user(args)
                return "sudo", f"sudo -i 会切换到 {target} 的登录 shell，需要输入当前账号密码"
            return "sudo", "sudo 需要输入当前账号的密码"
    return "", ""


_SUDO_VALUE_OPTS = {"--user", "--group", "--prompt", "--close-from",
                    "--chdir", "--chroot", "--type", "--host"}
_SUDO_VALUE_CHARS = set("ugpCDRth")


def _sudo_command_tail(args: list[str]) -> list[str]:
    """剥掉 sudo 选项（含 ``-u deploy`` 这类带值选项），剩下真正要跑的命令。

    ``sudo -i`` 与 ``sudo -i bash`` 语义不同：前者留下登录 shell，后者只用登录
    环境跑一条命令、跑完就退回原账号。判定「是否切换 shell」必须靠这里。
    """
    out: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            out.extend(args[i + 1:])
            break
        if a.startswith("--"):
            name = a.split("=", 1)[0]
            if name in _SUDO_VALUE_OPTS and "=" not in a:
                i += 2                          # --user deploy
            else:
                i += 1                          # --login / --user=deploy
            continue
        if a.startswith("-") and a != "-":
            chars = a[1:]
            val_idx = next((k for k, ch in enumerate(chars)
                            if ch in _SUDO_VALUE_CHARS), None)
            if val_idx is None:
                i += 1                          # -i / -s / -n
            elif val_idx == len(chars) - 1:
                i += 2                          # -iu deploy / -u deploy
            else:
                i += 1                          # -uroot / -iuroot
            continue
        out.append(a)
        i += 1
    return out


def shell_entry_user(cmd: str) -> str:
    """命令会切到另一个 shell 时返回目标用户名，否则返回空串。

    ``sudo -i`` / ``sudo -s`` / ``su [用户]`` 都会留下来一个新的交互式 shell，
    之后的命令由这个新 shell 执行，提示符也要跟着换人。

    但 ``sudo -i <命令>`` / ``sudo -s <命令>`` 只是借登录环境跑一条命令，跑完就
    退回原账号，不会留下新 shell。这类命令必须返回空串，否则会被当成 shell 切换
    去空等新 shell 的标记，直到超时才报「当前仍是 xx 用户」，期间界面完全卡住。
    """
    for segment, _sep in _segments(cmd):
        raw = _tokens(segment)
        if not raw:
            continue
        if "=" in raw[0] and not raw[0].startswith("-"):
            raw = _strip_wrappers(raw) or raw
        if not raw:
            continue
        name = raw[0].rsplit("/", 1)[-1]
        args = raw[1:]
        if name == "su":
            if "-c" in args or "--command" in args:
                return ""                      # 只跑一条命令，不停留
            target = next((a for a in args if not a.startswith("-")), "root")
            return target
        if name == "sudo":
            if args and args[0] == "su":
                return ""                      # 仍按交互式拦截
            if not _sudo_flags(args) & _SHELL_FLAGS:
                return ""
            if _sudo_command_tail(args):
                return ""                      # sudo -i 后面带命令：跑完就退出
            return _sudo_user(args)
    return ""
