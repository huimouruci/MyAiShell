"""SSH 会话与 SFTP 文件操作封装。

命令执行采用「持久 shell + 结束标记」的方式：
  - invoke_shell 打开一个常驻 pty，cd / 环境变量在多次命令之间保持；
  - stty -echo 关闭回显、PS1 清空，避免提示符干扰输出解析；
  - 每条命令执行后追加 echo "NS_END_<token>:<码>:<用户>:<conda环境>:<conda类型>:<目录>"，
    用它切分输出、拿到退出码、**当前 shell 的真实用户**、conda 环境和当前目录。

带上真实用户是为了 su / sudo -i / exit 之后提示符不会再说谎：切到 mysql 就显示
mysql，退回原账号就显示原账号，不依赖「谁记得自己提过权」这种推断。

带上 conda 环境是为了界面上的提示符和远端真实状态同步：登录后 conda init 激活的
base 要显示出来，conda activate / deactivate 之后要立刻跟着变；切到没有执行 conda
init 的 root 后要自动消失。这里用 ``type -t conda`` 判断「当前 shell 是否真的装了
conda 的 shell 钩子」——只有 conda 是 shell 函数时才认 CONDA_DEFAULT_ENV，避免 su
继承变量后 root 提示符还挂着 (base) 这种假状态。
"""
from __future__ import annotations

import codecs
import json
import posixpath
import os
import re
import socket
import stat as statmod
import threading
import time
import uuid
from pathlib import Path

import paramiko

from .cmd_guard import interactive_kind, interactive_reason, password_reason, shell_entry_user


# ------------------------------------------------------------------ 主机密钥信任
# 首次连接记录指纹（TOFU），之后每次校验；指纹变化说明可能是中间人，直接拒绝。
# 存放于用户数据目录，不随程序分发；文件读写失败时退化为「本次会话内校验」。
def _known_hosts_path() -> Path:
    from .config_store import appdata_dir
    try:
        return appdata_dir() / "known_hosts.json"
    except Exception:
        return Path(os.path.expanduser("~")) / ".myshell_known_hosts.json"


class HostKeyStoreError(Exception):
    """known_hosts.json 存在但读/写失败：不能退化成「首次连接」。"""


def _load_known_hosts() -> dict:
    p = _known_hosts_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        raise HostKeyStoreError(f"主机密钥记录文件不可解析：{p}（{exc}）") from exc
    if not isinstance(data, dict):
        raise HostKeyStoreError(f"主机密钥记录文件格式错误：{p}")
    return data


def _save_known_host(entry: str, fingerprint: str) -> None:
    p = _known_hosts_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        data = _load_known_hosts() if p.exists() else {}
        data[entry] = fingerprint
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
        from .config_store import _restrict_file_acl
        _restrict_file_acl(p)
    except Exception as exc:
        raise HostKeyStoreError(f"无法保存主机密钥指纹：{p}（{exc}）") from exc


def _fingerprint(key) -> str:
    """主机密钥指纹（SHA256，Base64 去掉末尾 =），与 ssh-keygen -lf 一致。"""
    import base64
    import hashlib
    try:
        digest = hashlib.sha256(key.asbytes()).digest()
        return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")
    except Exception:
        return ""


class HostKeyChangedError(Exception):
    """主机密钥与已知记录不符，疑似中间人。"""
    pass

# 匹配「结束标记 + 退出码首字符」，允许两者之间夹任意 ANSI 转义序列。
_MARKER_ANSI = r"(?:\x1b\[[0-9;?]*[ -/]*[@-~])*"
_MARKER_OSC = r"(?:\x1b\][^\x07\x1b]*(?:\x07|\x1b\\))*"
_MARKER_TAIL_STRIP = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[ -/]*[@-~]"
)


def _marker_result_re(marker: str) -> re.Pattern:
    """生成标记结果行的匹配式。

    vim / top 退出时 pty 常补发 ``\\x1b[?25h``（显示光标）、光标复位等序列，
    这些序列会插在 ``echo`` 出的标记和退出码之间；旧式样要求标记后紧跟数字，
    一旦被插入就匹配失败，命令会一直等到 120 秒超时，期间 ``_lock`` 一直被
    持有，用户后续每条输入都被判成 busy 而取消（截图里连续两条 cat 被取消）。
    """
    return re.compile(re.escape(marker) + _MARKER_OSC + _MARKER_ANSI + r"([0-9-])")


def _marker_echo(marker: str, rc_expr: str = "$?") -> str:
    """构造结束标记的 echo 命令，统一带上退出码、真实用户、conda 状态、目录。

    ``rc_expr`` 在 su/sudo 收尾时是 ``$__ns_rc``（不能让收尾命令自己把 $? 冲掉），
    其余场景直接用 ``$?``。conda 环境必须和 ``type -t conda`` 一起回传：后者用来
    区分「当前 shell 真的初始化过 conda」和「只是从父 shell 继承了环境变量」，
    后者在 su 到 root 时很常见，却被 FinalShell 判定为没有 conda 环境。
    """
    state = "${CONDA_DEFAULT_ENV:-}:$(type -t conda 2>/dev/null):$PWD"
    return f'echo "{marker}{rc_expr}:$(id -un):{state}"'


def _ansi_safe_cut(buf: str, want: int, floor: int = 0) -> int:
    """返回不超过 ``want`` 的最大安全切点：``buf[floor:cut]`` 不含被切断的 ANSI 序列。

    输出分片原先按「末尾 N 字符」或「换行」硬切，会把 ``\\x1b[?1049h`` /
    ``\\x1b[01;34m`` / ``\\x1b[1A`` 这类转义序列切成两半：前半片 ESC 被剥掉，
    后半片变成可见文本（截图里的 ``?25l``、``,1A``），vim 全屏识别不到、ll 蓝色
    也上不了色。这里遇到未闭合的 CSI / OSC / 单字符 ESC 就把切点退到序列起点，
    留给下一批数据凑齐后再一起发出。
    """
    want = max(floor, min(int(want), len(buf)))
    i = floor
    while i < want:
        if buf[i] != "\x1b":
            i += 1
            continue
        start = i
        j = i + 1
        if j >= len(buf):
            return start
        c = buf[j]
        if c == "[":
            # CSI: ESC [ 参数... 最终字节 @-~（j 指到最终字节之后）
            j += 1
            while j < len(buf) and not ("@" <= buf[j] <= "~"):
                j += 1
            if j >= len(buf):
                return start
            j += 1
        elif c == "]":
            # OSC: ESC ] ... BEL 或 ESC \
            j += 1
            while j < len(buf) and buf[j] not in "\x07\x1b":
                j += 1
            if j >= len(buf):
                return start
            j += 2 if buf[j] == "\x1b" else 1
        else:
            # 单字符 ESC 序列（\\x1b7 保存光标、\\x1b8 恢复等）
            j += 1
        if j > want:
            return start
        i = j
    return want


def _ensure_legacy_host_key() -> None:
    """显式启用 ssh-rsa（SHA-1）兼容：默认关闭，仅老设备按需开启。

    paramiko 4/5 把 SHA-1 时代的算法删了：老服务器（OpenSSH 5.x）只提供
    ssh-rsa 时握手会失败。过去在模块加载时无条件补回，等于主动降低全局安全基线；
    现在只有服务器配置勾选「旧设备 SHA-1 兼容」的连接才调用本函数，
    且 ssh-rsa 只追加在偏好列表末尾。
    """
    try:
        from paramiko.rsakey import RSAKey
        from paramiko.transport import Transport
    except Exception:            # paramiko 结构变化时宁可不打补丁，也不要起不来
        return
    try:
        if "ssh-rsa" in getattr(Transport, "_key_info", {}):
            return
        from cryptography.hazmat.primitives import hashes
        RSAKey.HASHES.setdefault("ssh-rsa", hashes.SHA1)
        Transport._key_info["ssh-rsa"] = RSAKey
        keys = tuple(getattr(Transport, "_preferred_keys", ()))
        if "ssh-rsa" not in keys:
            Transport._preferred_keys = keys + ("ssh-rsa",)
    except Exception:
        pass


# 注意：不再在导入时启用 SHA-1 算法。由 SSHSession(legacy_sha1=True) 显式开启。

# 会话初始化：关回显、清提示符，并打开 pipefail。
# 没有 pipefail 时 `mysql ... | head -5` 这种写法即使 mysql 失败也报 0（退出码取管道最后一个命令），
# 界面和 AI 都会把失败当成功，所以这里一次性打开，让管道里任一环节失败就如实报失败。
# 注意：**不要在这里写死 `export LANG=C.UTF-8`**。很多老 CentOS 没生成 C.UTF-8，
# 一设就把 svn 这类工具逼进「拿不到 LC_CTYPE」的降级路径，把中文文件名转义成
# `\229\173\166` 打出来；locale 交给连上之后探测（见 `_setup_locale`）。
_INIT_LINE = ("set -o pipefail 2>/dev/null; stty -echo 2>/dev/null; "
              "export PS1=''; export PROMPT_COMMAND=''\n")

# 连上后问一句「你现在是什么 locale，机器上有哪些 locale」。用 printf 打标记，
# 避免提示符被清空后还要靠位置去猜哪一行是当前值。
_LOCALE_PROBE = ("printf '__MS_LOCALE__%s\\n' \"${LC_ALL:-${LANG:-}}\"; "
                 "locale -a 2>/dev/null | head -200\n")


def _choose_locale(cur: str, avail: list[str]) -> tuple[str, str]:
    """从服务器自己报的 locale 列表里挑一个能用的，返回 ``(要导出的 locale, 解码编码)``。

    ``cur`` 是当前 ``LC_ALL``/``LANG``，``avail`` 是 ``locale -a`` 的结果。

    * 当前 locale 就在列表里且是 UTF-8 → 什么都不用做（返回空串）；
    * 否则优先挑 UTF-8（``en_US.utf8`` → ``zh_CN.utf8`` → ``C.utf8`` → 任意 ``*utf8``）；
    * 一个 UTF-8 都没有（很老的中文系统只有 GB18030）→ 退回中文 locale，
      并让解码器按它的编码解，总比让 svn 把文件名转义成 ``\\229\\173\\166`` 强。

    为什么必须问一遍：写死 ``LANG=C.UTF-8`` 在没生成该 locale 的机器上会被 svn 判成
    「拿不到 LC_CTYPE」，然后用十进制转义代替中文输出，用户看到的是一串数字。
    """
    def low(s: str) -> str:
        return (s or "").strip().lower().replace("-", "")

    pools = {low(a): a for a in avail if a}
    cur_low = low(cur)
    if cur_low and "utf8" in cur_low and cur_low in pools:
        return "", "utf-8"
    utf8 = [a for a in avail if "utf8" in low(a)]
    if utf8:
        for want in ("en_us.utf8", "zh_cn.utf8", "c.utf8"):
            for name in utf8:
                if low(name) == want:
                    return name, "utf-8"
        return utf8[0], "utf-8"
    cjk = [a for a in avail if any(k in low(a) for k in ("gb18030", "gbk", "gb2312", "big5"))]
    if cjk:
        return cjk[0], cjk[0]
    return "", "utf-8"

# 密码提示：Password: / [sudo] password for root: / 密码：
PROMPT_RE = re.compile(r"(?i)(?:password|passphrase|密码)\s*(?:for\s+[\w.\-@]+)?\s*[:：]")
# 密码错误的典型回显
FAIL_RE = re.compile(
    r"(?i)(authentication failure|incorrect password|sorry[,，]?\s*(?:try again|please try again)"
    r"|try again|密码不正确|认证失败|a password is required|not in the sudoers file)"
)
# 只用于「已经确认切换成功」时抹掉那行误导性文字
AUTH_NOISE_RE = re.compile(r"(?i)(authentication failure|incorrect password|密码不正确|认证失败)")
# 会关掉当前 shell 的命令（含带退出码的写法）：发完后必须先等它退出再发结束标记
_SHELL_EXIT_RE = re.compile(r"(?i)^(?:exit|logout)(?:\s+\d+)?$")


def _strip_auth_noise(text: str) -> str:
    kept = [ln for ln in text.split("\n") if not AUTH_NOISE_RE.search(ln)]
    return "\n".join(kept)


def _strip_consumed_prompt(text: str) -> str:
    """把刚读走并交给密码框的那一行提示从回显里去掉。

    提示文本本身留在 ``buf`` 里，``_collect`` 会把它当成命令输出再回显一次，
    界面看上去就像「密码发过去之后服务器又问了一遍密码」，实际只是重放。
    只改最后一条命中行，避免误伤正常输出里恰好含有「密码:」的内容。
    """
    if not text:
        return text
    lines = text.split("\n")
    for i in range(len(lines) - 1, -1, -1):
        m = PROMPT_RE.search(lines[i])
        if m:
            lines[i] = lines[i][:m.start()].rstrip()
            break
    return "\n".join(lines)


class SSHError(Exception):
    pass


def _handshake_hint(exc: Exception) -> str:
    """把握手失败的原文补一句人话，省得用户对着英文猜。

    实测：只报 `Incompatible ssh peer (no acceptable host key)` 时，九成是目标机
    还跑着 OpenSSH 5.x，主机密钥只给 ssh-rsa / ssh-dss（SHA-1 时代的老算法）。
    """
    low = str(exc).lower()
    # 顺序有讲究：几种失败都带 "incompatible ssh peer" 前缀，先匹配更具体的
    if "no acceptable kex" in low:
        return "；对方只提供旧版密钥交换算法（sha1 系列），建议升级服务器的 SSH 服务"
    if "no acceptable cipher" in low or "no acceptable mac" in low:
        return "；双方没有共同支持的加密 / 校验算法，多半是服务器太旧，建议升级 OpenSSH"
    if "no acceptable host key" in low:
        return ("；对方服务器版本很老（常见于 OpenSSH 5.x），主机密钥只提供 "
                "ssh-rsa / ssh-dss。如需连接这类旧设备，请在服务器设置里勾选"
                "「旧设备兼容：允许 SHA-1 主机密钥」（弱算法，默认关闭）；"
                "若仍失败说明它只开了 ssh-dss（DSA），需要在服务器上换一把 RSA 主机密钥")
    if "incompatible ssh peer" in low:
        return "；双方没有共同支持的算法，多半是对方 SSH 版本太旧"
    return ""


# 整块字节的编码候选顺序：UTF-8 优先，再试中文/日韩常见编码，最后 latin-1 兜底
_CRACK_ORDER = ("utf-8", "gb18030", "big5", "shift_jis", "euc_kr")


def _decode_bytes(data: bytes) -> str:
    """把一整块字节按候选编码逐个试，返回第一个能严格解通的结果。

    ``read_text`` 读远端文件时用：文件编码未知，硬按 UTF-8 替换会把中文变问号。
    GB18030 是 GBK/GB2312 的超集，能覆盖国内绝大多数老系统的文本文件；
    latin-1 一一映射永不失败，兜底保证不丢字节。
    """
    for name in _CRACK_ORDER:
        try:
            return data.decode(name)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", "replace")


# svn 在「locale 不可用」（典型报错 `svn: warning: cannot set LC_CTYPE locale`）时，
# 会把文件名里的非 ASCII 字节按**十进制**转义打印：UTF-8 的「学」= E5 AD A6 → `\229\173\166`。
# 到达终端的因此全是 ASCII，任何解码器都救不回来，只能在字节层面把它还原。
_ESC_RE = re.compile(rb"\\([0-9]{1,3})")
# 以未还原的转义串收尾（\229\173\166 或残缺的 \229\173）
_ESC_RUN_RE = re.compile(rb"(?:\\[0-9]{1,3})+\\?[0-9]{0,2}\Z")


def _unescape_escaped(buf: bytes, final: bool = False) -> bytes:
    """把 ``\\229\\173\\166`` 这类十进制字节转义还原成原始字节。

    只在「一行里至少 2 个转义、且每个转义值都 ≥ 0x80」时才动手：svn 只会转义非 ASCII
    字节（一个汉字就是 2~3 个连续转义），而正常正文里的 ``\\123`` 这类文本转义几乎不会
    连续出现、也不会都 ≥ 0x80。还原后再验一次「必须能被 UTF-8 或 GB18030 严格解开」，
    否则原样保留，绝不改坏正文。

    **必须在 ``feed`` 里、对整块 ``_buf`` 调用**：转义串经常被 TCP 从中间切开，
    若等切完段再还原，半截 ``\\229\\173`` 会被当成完整的 GBK 双字节解成 ``瀛``。

    关键约束：**没有换行结尾、且以转义串收尾的行一律不动**。因为无法判断这一串是
    已经结束还是刚被切断——``\\231\\168`` 后面可能还跟着 ``\\139``；提前还原会造出
    残缺的多字节字符，最后被 GBK 硬解成 ``嬩``。这类行整行留给下一批（``_esc_guard``
    会把切点退到这串的开头），等换行或后续字节到了再一起还原。
    """
    if b"\\" not in buf:
        return buf
    out: list[bytes] = []
    changed = False
    lines = buf.splitlines(keepends=True)
    for idx, line in enumerate(lines):
        # 只有「缓冲区最后一行、且没有换行结尾」的尾部转义串才可能是被切断的：
        # ``\\231\\168`` 后面可能还跟着 ``\\139``。把它留到下一批，前面的完整串照常还原
        # ——不能因为尾巴不确定就把整行扣住，否则前面那些串会被当正文原样打出来。
        hold = len(line)
        if not final and idx == len(lines) - 1 and not line.endswith(b"\n"):
            m = _ESC_RUN_RE.search(line)
            if m:
                hold = m.start()
        head, tail = line[:hold], line[hold:]
        if head.count(b"\\") >= 2:
            spans: list[tuple[int, int, int]] = []
            ok = True
            for m in _ESC_RE.finditer(head):
                val = int(m.group(1))
                if val < 0x80:           # svn 只转义非 ASCII 字节，ASCII 值就别碰
                    ok = False
                    break
                spans.append((m.start(), m.end(), val))
            if ok and len(spans) >= 2:
                new = bytearray()
                pos = 0
                for start, end, val in spans:
                    new += head[pos:start]
                    new.append(val)
                    pos = end
                new += head[pos:]
                raw = bytes(new)
                for name in ("utf-8", "gb18030"):
                    try:
                        raw.decode(name)
                    except UnicodeDecodeError:
                        continue
                    head = raw
                    changed = True
                    break
        out.append(head + tail)
    return b"".join(out) if changed else buf


class StreamDecoder:
    """把 pty 收到的字节流增量解码成 str，尽量不让中文变问号。

    原先全项目都是 ``data.decode("utf-8", "replace")``。远端输出的编码并不总是
    UTF-8：SVN 仓库里文件名按 ISO-8859-1/GBK 原样存着，``svn list`` 又用
    ``file://`` 直读，输出就是那些原始字节（cp936 文件名的仓库在 CentOS 上尤其常见）；
    有的老机器 locale 干脆是 zh_CN.GB18030。这些字节按 UTF-8 硬解必然出现
    替换字符 ``�``，终端里显示成乱码，用户看到的 ``svn list`` 文件名就是这么坏的。

    这里做四件事：
      1. **还原转义**：svn 在 locale 不可用时会用 ``\\229\\173\\166`` 表示原始字节，
         先把它还原回字节，再谈解码（见 ``_unescape_escaped``）；
      2. **拼接残字节**：一次 ``recv`` 可能把一个汉字（2~3 字节）切成两半，切在半截上的
         那几个字节留在 ``_buf`` 等下一批，绝不对半截字节硬解；
      3. **择优**：先用连接上探测到的首选编码（UTF-8 为默认），一旦出现坏字节就
         整批换到 ``gb18030`` 再试（GB18030 是 GBK/GB2312 的超集，能覆盖绝大多数
         中文老系统），都失败才退回 ``latin-1``（一一映射，至少不丢字节、不出现
         ``?``/``�``）；
      4. **自适应**：某台机器一旦证明自己是 GB18030，后续数据直接优先用它，不再
         每批都重试。

    多线程安全：会话里读通道只在一个线程里 recv（另一个线程只发不读），所以不加锁。
    """

    # 候选编码，按尝试顺序。utf-8 永远第一（现代 Linux 的绝大多数输出），
    # 之后必须是中文优先：Shift-JIS / EUC-KR 的字节空间极宽，几乎所有 GBK 双字节
    # 都能被它们「合法」解成半角片假名，一旦排在西文前面就会把中文认领成 `ﾖﾐﾎﾄ`，
    # 所以它们只能排在 gb18030 / big5 之后当兜底。
    _FALLBACKS = ("gb18030", "big5", "shift_jis", "euc_kr", "latin-1")

    def __init__(self, preferred: str = "utf-8") -> None:
        self.preferred = self._norm(preferred)
        self.charset = self.preferred
        self._buf = b""          # 跨 recv 被切断的残字节暂存区，等下一批拼上再解
        self._new_decoder(self.preferred)

    @staticmethod
    def _norm(name: str) -> str:
        raw = (name or "").strip().lower()
        # locale 形态 zh_CN.UTF-8 / C / POSIX / en_US.gb18030：先取小数点后的编码部分
        tail = raw.split(".", 1)[1] if "." in raw else raw
        tail = tail.replace("-", "_").replace(" ", "")
        if not tail or tail in ("c", "posix", "utf_8", "utf8"):
            return "utf-8"
        alias = {
            "gb2312": "gb18030", "gbk": "gb18030", "cp936": "gb18030",
            "euc_cn": "gb18030", "gb_2312_80": "gb18030",
            "cp950": "big5",
            "sjis": "shift_jis", "cp932": "shift_jis",
            "eucjp": "euc_jp",
        }
        return alias.get(tail, tail)

    def _new_decoder(self, name: str) -> None:
        """记下「这台机器用什么编码」，名字不合法就退回 UTF-8。

        这里**不建增量解码器**：残字节的拼接一律由 ``_buf`` 在字节层面完成。
        增量解码器会把「看着像半截字符」的字节永久扣在内部状态里，跨批拼接反而拼不回来。
        """
        try:
            codecs.lookup(name)
            self.charset = name
        except Exception:
            self.charset = "utf-8"

    def _order(self) -> list[str]:
        """候选编码顺序：首选 → 前面自适应出的编码 → 默认候选，去重保序。"""
        seen: list[str] = []
        for name in (self.preferred, self.charset) + tuple(self._FALLBACKS):
            if name and name not in seen:
                seen.append(name)
        return seen

    # ---- 解码核心 ----
    # 设计要点（踩过的坑都在这）：
    #   1. **先还原再切分**：svn 在 locale 不可用时会输出 `\229\173\166` 这种十进制转义，
    #      必须在字节层还原，且不能切开一串转义（见 `_unescape_escaped` / `_esc_guard`）。
    #   2. **不能死等换行**：提示符、进度条、vim 重绘帧都没有换行，按换行定案会卡住画面。
    #      所以只把「末尾可能被切断的那半个字符」留在 `_buf`，其余立刻定案（见 `_tail_start`）。
    #   3. **不能逐段择优**：GBK 汉字是「高位字节 + 低位字节」，被切开后单独看哪段都解不通，
    #      会一路落到 shift_jis 把中文认成 `ﾖﾐﾎﾄ`。编码判定必须在**已定案的整批**上做。
    #   4. **不能整批换个编码硬解**：一块输出里常混着 UTF-8 提示符和 GBK 文件名，整批落到
    #      gb18030 会把 UTF-8 的中文按双字节吃掉。判定出编码后只回填「解不通的那几段」。
    #
    # 于是流程是：还原转义 → 切出已定案部分 → 按首选编码解每段（记住哪几段解不通）
    # → 有解不通的就在整批上选一个能解通它们的编码 → 只回填那几段。

    def feed(self, data: bytes, final: bool = False) -> str:
        """把一批字节解成 str；``final=True`` 表示字节流结束，把残字节也吐出来。"""
        # 先把 svn 的十进制转义还原成原始字节，再走正常的切分/解码流程：
        # 转义串被 TCP 从中间切开时，只有在字节层还原才能保证半个字符被正确留到下一批。
        self._buf = _unescape_escaped(self._buf + data, final=final)
        if final:
            buf, self._buf = self._buf, b""
            return self._decode_chunk(buf)
        out = self._take_ready()
        if not out and len(self._buf) > 320:
            # 长得不正常还没换行：多半是 vim 的重绘帧。末尾只留到最后一个完整字符
            # （找不到就留 1 字节），其余全部放行，否则全屏重绘会憋在缓冲里，画面卡住。
            cut = self._tail_start(self._buf)
            if cut <= 0:
                cut = self._mb_cut(self._buf)
            if cut <= 0 or cut >= len(self._buf):
                cut = len(self._buf) - 1
            buf, self._buf = self._buf[:cut], self._buf[cut:]
            out = self._decode_chunk(buf)
        return out

    # ---- 分段：能不能吐，取决于「后面的字节还会不会改写前面」----

    @staticmethod
    def _utf8_head(buf: bytes) -> int:
        """末尾这个字符如果是被截断的 UTF-8 字符，返回它的首字节下标；否则返回 ``len(buf)``。

        UTF-8 的续字节一律落在 0x80~0xBF，首字节看高几位就知道这个字符一共几字节
        （``110xxxxx`` 2 字节 / ``1110xxxx`` 3 字节 / ``11110xxx`` 4 字节）。
        从末尾回看最多 3 个字节，找回末尾这个字符的首字节，再看续字节够不够。
        """
        n = len(buf)
        i = n - 1
        while i >= 0 and 0x80 <= buf[i] <= 0xBF:
            i -= 1
        if i < 0:
            return n                      # 整批都是续字节形态，判断不了，保守当完整
        lead = buf[i]
        if lead < 0x80 or lead >= 0xF8:
            return n                      # 末尾落在 ASCII / 非法首字节上，不存在截断
        need = 1 if lead >= 0xF0 else 2 if lead >= 0xE0 else 3
        return i if (n - 1 - i) < need else n

    @staticmethod
    def _mb_cut(buf: bytes) -> int:
        """双字节编码（GBK / Big5 / EUC-KR）视角的切点：末尾连续高位字节若是奇数个，
        说明最后一个是被切断的「前半个字」，留到下一批。

        双字节编码不像 UTF-8 能自同步，只能靠「从上一个已定案边界算起的奇偶性」对齐；
        因为本类始终只把完整字符留在 ``_buf``，这条不变量跨批一直成立。
        """
        n = len(buf)
        i = n
        while i > 0 and buf[i - 1] >= 0x80:
            i -= 1
        gap = n - i
        if gap == 0:
            return n                     # 末尾是 ASCII，完整
        return n - 1 if gap % 2 else n   # 奇数个 → 最后一个是半个字，留 1 字节

    @classmethod
    def _tail_start(cls, buf: bytes) -> int:
        """返回「未定案尾巴」的起点；之前的字节都可以安全定案。

        唯一的判断依据是**截断**：末尾那几个字节是不是半截多字节字符。

          * UTF-8：``中`` = ``e4 b8 ad``，被切成 ``e4 b8 ad e6`` 时末尾 ``e6`` 还差 2 个续字节；
          * GBK  ：``中`` = ``d6 d0``，被切成 ``d6`` 时末尾 ``d6`` 还差 1 个字节。

        两种形态在字节层面重合（``d6`` 既是 GBK 首字节，也落在 UTF-8 首字节区间），
        所以按调用方给的「编码视角」二选一，见 ``_take_ready``：先用 UTF-8 视角算，
        发现这段按 UTF-8 根本解不通时再改用双字节视角重算。
        """
        if not buf:
            return 0
        if buf.endswith(b"\r"):
            return len(buf) - 1              # 等下一批，看它是不是 CRLF
        return cls._utf8_head(buf)

    def _take_ready(self) -> str:
        """取出缓冲里所有已定案的字节并解码，未定案的尾巴留在 ``_buf``。"""
        buf = self._buf
        if not buf:
            return ""
        cut = self._tail_start(buf)
        if cut > 0 and not self._utf8_ok(buf[:cut]):
            # 这一段按 UTF-8 解不通 → 这台机器不是 UTF-8（老系统的 GBK/Big5），
            # 改按双字节编码的奇偶性重算切点，避免把半个汉字甩进 ``_decode_chunk``
            # 被 shift_jis 认领成 ``ﾖﾐﾎ``。
            cut = self._mb_cut(buf)
        cut = self._esc_guard(buf, cut)
        if cut <= 0:
            return ""
        self._buf = buf[cut:]
        return self._decode_chunk(buf[:cut])

    @staticmethod
    def _esc_guard(buf: bytes, cut: int) -> int:
        """别把一串还没还原的转义切开：切点若落在转义串中间，整串留到下一批。

        只要 ``buf[:cut]`` 末尾还是一串 ``\\229\\173\\166\\`` 这种形态，就说明这一串
        要么没收全、要么等着和后面的字节一起还原；提前放出去就是一堆数字。
        但最多为它留 512 字节：真遇到「这串永远收不全」的怪输出，宁可显示转义原文，
        也不能把画面卡死。
        """
        if cut <= 0:
            return cut
        m = _ESC_RUN_RE.search(buf[:cut])
        if m and cut - m.start() <= 512:
            return m.start()
        return cut

    @staticmethod
    def _utf8_ok(data: bytes) -> bool:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return True

    def _split_units(self, buf: bytes) -> list[bytes]:
        """按「解码单元」切分：以 ``\\n`` 为界，每块含行尾。

        **不能动 ``\\r``**：远端的 tty 驱动会把 ``\\n`` 扩成 ``\\r\\n``，而 pyte 的
        ``linefeed`` 默认不做回车（LNM 未开），删掉 ``\\r`` 会让每一行相对上一行
        右移一个提示符宽度。原样保留，交给终端仿真器按自己的规则处理。
        """
        out: list[bytes] = []
        i = 0
        n = len(buf)
        while i < n:
            j = buf.find(b"\n", i)
            if j < 0:
                out.append(buf[i:])
                break
            out.append(buf[i:j + 1])
            i = j + 1
        return [u for u in out if u]

    def _decode_chunk(self, buf: bytes) -> str:
        """解一批已定案的字节：整批定一次编码，再逐段套用。

        为什么是「整批定一次」而不是「逐段定」：GBK 汉字是「高位字节 + 低位字节」，
        一块数据被切成几段后，前段可能以高位字节结尾、后段以高位字节开头，单独看哪段
        都解不通，于是会被 shift_jis 抢走解成 ``ﾖﾐﾎﾄ``。所以判定要在整批上做。

        为什么不能「整批换一个编码硬解」：同一块输出里常混着 UTF-8 提示符和 GBK 文件名，
        整批落到 gb18030 会把 UTF-8 的中文（3 字节）按双字节吃掉，变成新的乱码。
        所以只把「首选编码解不通的那几段」用定出来的编码回填。
        """
        units = self._split_units(buf)
        if not units:
            return ""
        head = self.preferred or self.charset or "utf-8"
        texts: list[str | None] = []
        for unit in units:
            try:
                # 这里必须用「无状态」的严格解码：残字节的拼接由 ``_buf`` 在字节层面完成
                # （``_tail_start`` 保证传进来的每一段都是完整的）。若改用增量解码器
                # ``self.decoder.decode(unit, final=False)``，它会把「看着像半截字符」的字节
                # 永久扣在内部状态里不再吐出——比如 ``b'\xe6'`` 被扣住后，下一批的
                # ``b'\x96\x87'`` 就再也拼不回来，只能按 latin-1 硬解成 ``æ\x96``。
                texts.append(unit.decode(head))
            except UnicodeDecodeError:
                texts.append(None)
        if any(t is None for t in texts):
            alt = self._pick(units, texts)
            if alt:
                if alt != self.charset:
                    # 这台机器（或这一块输出）就是这种编码，后续优先用它
                    self._new_decoder(alt)
                fixed = alt
            else:
                fixed = head
            for i, unit in enumerate(units):
                if texts[i] is None:
                    texts[i] = self._soft(unit, fixed)
        return "".join(t for t in texts if t)

    def _pick(self, units: list[bytes], texts: list[str | None]) -> str | None:
        """在整批（而不是单个段）上试候选编码，选「能把所有解不通的段都解通」的那个。

        判定顺序：首选 → 前面自适应出的编码 → 默认候选。Shift-JIS / EUC-KR 这种
        「高位字节都能解成半角假名」的编码永远只在最后兜底，只有真·日文输出才会被
        它们认领；实在一个都不通时返回 ``None``，由调用方用首选编码宽松解（坏字节变 ?）。
        """
        bad = [u for u, t in zip(units, texts) if t is None]
        if not bad:
            return None
        for name in self._order():
            try:
                for unit in bad:
                    unit.decode(name)
            except (UnicodeDecodeError, LookupError):
                continue
            return name
        return None

    def _soft(self, unit: bytes, name: str) -> str:
        """单段兜底：用 name 宽松解（坏字节变 ?），保证不丢内容、不抛异常。"""
        try:
            return unit.decode(name, "replace")
        except (LookupError, UnicodeDecodeError):
            return unit.decode("latin-1", "replace")

    def switch(self, name: str) -> None:
        """换首选编码（连上 shell 后探测到远端 locale 时调用）。缓冲里的残字节一并清掉。"""
        self.preferred = self._norm(name)
        self._buf = b""
        self._new_decoder(self.preferred)

    def flush(self) -> str:
        """把缓冲里还没吐的残字节吐出来（流结束时用，避免静默丢字）。"""
        rest, self._buf = self._buf, b""
        return self._decode_chunk(_unescape_escaped(rest, final=True)) if rest else ""


class InteractiveCommand(SSHError):
    """命令需要人机交互，发进常驻 shell 会把会话占死，直接拒绝。"""


class SSHSession:
    system = "linux"
    remote_style = "posix"
    supports_dir = True        # SSH 走 SFTP，支持整目录递归上传 / 下载

    def __init__(self, host: str, port: int, username: str, password: str, timeout: float = 10.0,
                 legacy_sha1: bool = False, key_path: str = "", key_passphrase: str = ""):
        self.host = host
        self.port = int(port or 22)
        self.username = username
        self.password = password
        self.timeout = timeout
        self.key_path = str(key_path or "").strip()
        self.key_passphrase = key_passphrase or ""
        self.legacy_sha1 = bool(legacy_sha1)     # 显式启用的旧设备 SHA-1 兼容（默认关闭）
        self.using_legacy_sha1 = False
        self.client: paramiko.SSHClient | None = None
        self.chan: paramiko.Channel | None = None
        self._sftp: paramiko.SFTPClient | None = None
        self._lock = threading.RLock()
        self._sftp_lock = threading.RLock()
        self._send_lock = threading.Lock()          # 交互模式下写 pty 要和读线程并行，单独加锁
        # 所有 pty 字节都过这个解码器：远端 locale 不一定是 UTF-8，硬解会把中文变乱码
        self._decoder = StreamDecoder()
        self._interactive = False                   # 是否正处在交互透传模式
        self._finish_evt = threading.Event()        # 用户点了「结束交互」
        # 交互程序是「自己正常退出」还是「用户手动结束」：前者（vim :wq、top q）
        # 退出码要如实取回，收尾时绝不能发 Ctrl+C——那会把 shell 的 $? 污染成 130，
        # 让正常的 :wq 存盘退出被误报成「命令被中途终止」。
        self._inter_natural_exit = False
        self._inter_cmd = ""                        # 当前交互命令，用来决定「结束交互」发什么退出键
        self._interrupt_evt = threading.Event()     # 用户请求中断当前正在执行的命令
        self._active_marker = ""                    # 当前普通命令的结束标记命令（供回答提示后补发）
        self._marker_eaten = False                  # 结束标记是否被前台程序当成确认回答吃掉了
        self.interrupt_grace = 3.0                  # 中断后最多再等结束标记几秒，之后强制收尾放锁
        self.finish_wait = 10.0                     # 发了标记后等它回来的秒数
        self.cwd = "~"
        # 当前 shell 里 conda 激活的环境名（空串表示没有）；由每条命令的结束标记刷新
        self.conda_env = ""
        self.env_info = ""
        self.connected_at = 0.0
        self._home = ""
        # 登录账号 + 当前 shell 的真实用户（每条命令结束时由 `id -un` 刷新）
        self.login_user = username or ""
        self.user = username or ""
        self.user_known = False
        # 最近一次 sudo 密码验证成功的时间戳：sudo 默认有 15 分钟 timestamp 缓存，
        # 这段时间内再次 sudo 不会再要密码，不必每次都跑一条慢的 `sudo -n true` 去探
        # （PAM/LDAP 慢的机器上那一条就能卡 8 秒，界面看起来像「第二次 sudo -i 卡死」）。
        self._sudo_ok_at = 0.0
        # su 切到别的用户后，主 SFTP 仍是登录账号，访问新用户的私有目录会被
        # 拒绝（例如 xuexinkeji 读 lianghua 的 750 家目录）。这里只在内存里记住
        # 用户输入的 su 密码，供 Tab 补全临时以该用户身份列目录；不落盘、不进日志。
        self._switch_passwords: dict[str, str] = {}
        self._switch_sftp: dict[str, tuple] = {}
        self._switch_lock = threading.RLock()

    @property
    def elevated(self) -> str:
        """shell 已经切到别的用户时返回该用户名，否则空串。"""
        if not self.user or self.user == self.login_user:
            return ""
        return self.user

    @elevated.setter
    def elevated(self, value: str) -> None:
        self.user = value or self.login_user

    # ------------------------------------------------------------------ 连接
    def connect(self) -> str:
        client = paramiko.SSHClient()
        # 下面的策略类是嵌套类：missing_host_key 里的 self 是策略对象，不是
        # SSHSession。第一次连接时要用外层会话的 host/port 弹确认框，并把
        # 新指纹标记回会话；直接用 self.host 会抛 AttributeError 导致连不上。
        session = self
        entry = f"{session.host}:{session.port}"
        try:
            known = _load_known_hosts()
        except HostKeyStoreError as exc:
            client.close()
            raise SSHError(f"已拒绝连接：{exc}。请检查/修复该文件后重试，"
                           "不要直接删除记录以免失去中间人防护。") from exc

        class _HostKeyPolicy(paramiko.MissingHostKeyPolicy):
            def missing_host_key(self, client_, hostname, key):
                fp = _fingerprint(key)
                recorded = known.get(entry)
                if recorded and recorded != fp:
                    raise HostKeyChangedError(
                        f"主机密钥已变更（{entry}）：\n"
                        f"  记录：{recorded}\n  现在：{fp}\n"
                        "这可能是中间人攻击，已拒绝连接。确认服务器重装后，"
                        "请删除用户配置目录中的 known_hosts.json 里对应条目再连。"
                    )
                if not recorded:
                    from .hostkey_ui import confirm_host_key
                    if not confirm_host_key(entry, fp, str(session.host), int(session.port)):
                        raise SSHError(f"主机密钥未确认（{entry} · {fp}），已拒绝连接")
                    try:
                        _save_known_host(entry, fp)
                    except HostKeyStoreError as save_exc:
                        raise SSHError(f"已拒绝连接：无法保存主机密钥指纹（{save_exc}）") from save_exc
                    session.host_key_new = True
                    session.host_key_fingerprint = fp

        self.host_key_new = False
        self.host_key_fingerprint = ""
        if self.legacy_sha1:
            _ensure_legacy_host_key()
            self.using_legacy_sha1 = True
        client.set_missing_host_key_policy(_HostKeyPolicy())
        pkey = None
        if self.key_path:
            try:
                pkey = paramiko.PKey.from_path(self.key_path, passphrase=self.key_passphrase or None)
            except Exception as exc:
                client.close()
                raise SSHError(f"私钥加载失败：{self.key_path}（{exc}）") from exc
        try:
            client.connect(
                hostname=self.host,
                port=self.port,
                username=self.username,
                password=self.password if pkey is None else None,
                pkey=pkey,
                timeout=self.timeout,
                banner_timeout=max(15.0, self.timeout),
                auth_timeout=max(15.0, self.timeout),
                look_for_keys=False,
                allow_agent=False,
            )
        except HostKeyChangedError as exc:
            client.close()
            raise SSHError(str(exc)) from exc
        except SSHError:
            client.close()
            raise
        except paramiko.AuthenticationException as exc:
            raise SSHError(f"认证失败：用户名或密码错误（{exc}）") from exc
        except paramiko.SSHException as exc:
            cause = exc.__cause__
            if isinstance(cause, (HostKeyChangedError, SSHError)) or isinstance(exc, HostKeyChangedError):
                client.close()
                raise SSHError(str(cause or exc)) from exc
            raise SSHError(f"SSH 握手失败：{exc}{_handshake_hint(exc)}") from exc
        except (socket.timeout, TimeoutError) as exc:
            raise SSHError(f"连接超时：{self.host}:{self.port} 无响应") from exc
        except OSError as exc:
            raise SSHError(f"无法连接 {self.host}:{self.port}（{exc}）") from exc

        try:
            client.get_transport().set_keepalive(30)
        except Exception:
            pass
        self.client = client
        try:
            self.chan = client.invoke_shell(term="xterm-256color", width=200, height=50)
        except Exception as exc:
            client.close()
            raise SSHError(f"无法创建交互 shell：{exc}") from exc
        self.chan.settimeout(0.15)
        self.connected_at = time.time()
        # 关闭回显与提示符，输出解析更干净；顺带打开 pipefail
        self._send(_INIT_LINE)
        self._drain(0.6)
        # 选一个服务器上真实存在的 UTF-8 locale：老机器的 locale 表里常常没有 C.UTF-8
        self._setup_locale()
        self._send("clear 2>/dev/null || printf '\\n'\n")
        self._drain(0.35)
        code, out, cwd = self.run("uname -sr; hostname; whoami; pwd", timeout=15)
        self.cwd = cwd or "~"
        self.env_info = out.strip()
        # 结束时标记里带了 id -un，这里已经拿到真实登录用户，避免配置里写错导致提示符说谎
        self.login_user = self.user or self.username
        return self.env_info

    @property
    def alive(self) -> bool:
        return bool(self.chan and not self.chan.closed and self.client and self.client.get_transport()
                    and self.client.get_transport().is_active())

    def close(self) -> None:
        with self._switch_lock:
            for _client, _sftp in self._switch_sftp.values():
                try:
                    _sftp.close()
                except Exception:
                    pass
                try:
                    _client.close()
                except Exception:
                    pass
            self._switch_sftp.clear()
            self._switch_passwords.clear()
        with self._sftp_lock:
            if self._sftp is not None:
                try:
                    self._sftp.close()
                except Exception:
                    pass
                self._sftp = None
        if self.chan is not None:
            try:
                self.chan.close()
            except Exception:
                pass
            self.chan = None
        if self.client is not None:
            try:
                self.client.close()
            except Exception:
                pass
            self.client = None

    # ------------------------------------------------------------------ 内部
    def _setup_locale(self) -> None:
        """问清远端的 locale，挑一个真实存在的 UTF-8 导进去；实在没有就按它的编码解码。

        见 ``_choose_locale`` 的说明：这是 `svn list` 输出 ``\\229\\173\\166`` 的根因。
        探测失败（老 busybox 没 locale 命令等）就静默放弃，不影响连接。
        """
        try:
            self._send(_LOCALE_PROBE)
            text = self._drain(0.45)
        except Exception:
            return
        cur = ""
        avail: list[str] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("__MS_LOCALE__"):
                cur = line[len("__MS_LOCALE__"):].strip()
            elif ":" not in line and " " not in line:
                avail.append(line)
        try:
            target, codec = _choose_locale(cur, avail)
        except Exception:
            return
        if target:
            self._send(f"export LC_ALL={target}\nexport LANG={target}\n")
            self._drain(0.2)
        if codec and codec != "utf-8":
            # 整台机器没有 UTF-8 locale：让解码器直接按它的编码来
            self._decoder.switch(codec)

    def _send(self, text: str) -> None:
        if not self.chan:
            raise SSHError("连接已断开")
        self.chan.send(text)

    def _drain(self, seconds: float = 0.2) -> str:
        out = []
        end = time.time() + seconds
        while time.time() < end:
            try:
                data = self.chan.recv(65536)
            except (socket.timeout, TimeoutError):
                continue
            except Exception:
                break
            if not data:
                break
            out.append(self._decoder.feed(data))
        return "".join(out)

    # 复位终端模式：su / passwd 会打开回显和 bracketed paste，卡住一次后面全乱
    _RESET_LINE = ("set -o pipefail 2>/dev/null; stty sane 2>/dev/null; stty -echo 2>/dev/null; "
                   "export PS1=''; export PROMPT_COMMAND=''\n")

    def _recover(self) -> bool:
        """命令超时后复位会话：打断前台进程、恢复终端模式，再探活。"""
        # 若卡在全屏编辑器里，Ctrl+C 掐不死 vim —— 先按程序类型送退出键，
        # 否则下面的 Ctrl+C / 复位行全被 vim 当成文本吞掉，会话永远救不回来。
        inter_cmd = getattr(self, "_inter_cmd", "") or ""
        if inter_cmd:
            kind = interactive_kind(inter_cmd)
            exit_keys = self._inter_exit_keys(kind)
            if exit_keys:
                try:
                    with self._send_lock:
                        if self.chan and not self.chan.closed:
                            self.chan.send(exit_keys)
                            time.sleep(0.2)
                except Exception:
                    pass
            self._inter_cmd = ""
        for _ in range(3):
            try:
                self._send("\x03")
            except Exception:
                return False
            self._drain(0.2)
        try:
            self._send("\n")
            self._send(self._RESET_LINE)
        except Exception:
            return False
        self._drain(0.5)
        try:
            code, _out, _cwd = self.run("true", timeout=3.0, recover=False)
        except Exception:
            return False
        return code == 0

    def resize_term(self, cols: int, rows: int) -> None:
        """调整远端 pty 的窗口大小（交互式全屏程序需要尺寸和本地视图一致才不会错位）。"""
        if not self.chan or self.chan.closed:
            return
        try:
            self.chan.resize_pty(width=max(20, int(cols)), height=max(8, int(rows)))
        except Exception:
            pass

    @property
    def busy(self) -> bool:
        """是否有命令正在执行（用于在输入时给出提示，而不是静默排队）。"""
        if self._lock.acquire(blocking=False):
            self._lock.release()
            return False
        return True

    def interrupt_current(self) -> bool:
        """中断当前正在执行的命令，让读循环尽快收尾、释放 ``_lock``。

        点「停止」或用户输入新命令时从 UI 线程调用。**绝不能获取 ``_lock``**——
        它正被执行命令的工作线程持有，获取它只会死锁。这里只置中断标志并送
        Ctrl+C 打断远端前台进程：

          * ``_collect`` 每轮读循环都会检查 ``_interrupt_evt``，一旦置位就用
            ``interrupt_grace`` 这段很短的宽限期代替原来的长 deadline，命令收不回
            结束标记也会立刻复位会话、放掉锁，界面不再卡在「执行中」；
          * Ctrl+C 送达后若命令正常退出、结束标记照常回来，走的是正常收尾路径。

        返回 True 表示确实有命令正在跑并被请求中断；没有命令在跑时什么都不做。
        """
        if not self.busy:
            return False
        self._interrupt_evt.set()
        with self._send_lock:
            if not self.chan or self.chan.closed:
                return False
            try:
                self.chan.send("\x03")
            except Exception:
                return False
        return True

    def send_to_running(self, line: str) -> bool:
        """把用户的一行回答送进**正在执行**的前台程序（conda 的 ``Proceed ([y]/n)?`` 等）。

        不能走 ``_send``：那条路径是给 shell 排新命令的，而此刻 pty 的 stdin 被前台
        程序占着。``_run_plain`` 紧随命令发出的结束标记常被这类确认提示当成回答读走
        （界面上表现为 ``Invalid choice: echo "NS_END_..."``），导致命令结束后 shell
        再也回不出标记。因此回答后再补发一次结束标记，让 ``_collect`` 能正常收尾。
        """
        with self._send_lock:
            if not self.chan or self.chan.closed:
                return False
            try:
                self.chan.send(str(line) + "\r")
                marker_cmd = self._active_marker
                if marker_cmd and self._marker_eaten:
                    self.chan.send(marker_cmd + "\n")
                    self._marker_eaten = False
                return True
            except Exception:
                return False

    # ------------------------------------------------------------------ 执行
    def run(self, cmd: str, timeout: float | None = 60.0, on_chunk=None, recover: bool = True,
            idle_timeout: float | None = None) -> tuple[int, str, str]:
        """执行一条（可多行）命令，返回 (退出码, 输出, 当前目录)。

        ``timeout`` 是总时长上限；传 ``None`` 表示**不设总时长**——命令一直执行到
        自然退出，或用户点「停止」发 Ctrl+C 才结束（``tail -f``、常驻服务就是这种
        场景）。``idle_timeout`` 是「连续多少秒没有任何输出」才算卡死，UI 已不再启用。
        下载 / 编译这类长任务会持续吐字节（wget 的 ``\\r`` 进度条也算），旧实现靠总
        时长兜底会把跑到一半的命令误杀；现在 UI 传 ``timeout=None``，彻底不打断。
        内部探活（``uname`` / ``true`` / ``sudo -n true``）仍显式传秒数，保持短超时。
        """
        reason = interactive_reason(cmd)
        if reason:
            # 兜底拦截：任何调用方（手动输入 / AI 代理 / 兜底方案）都不许把会话打死
            raise InteractiveCommand(f"已拦截交互式命令：{reason}")
        if password_reason(cmd):
            # AI 代理不会替人输密码，这里直接拒掉，让它换一条不需要密码的路子
            raise InteractiveCommand(f"该命令需要人工输入密码，已跳过：{password_reason(cmd)}")
        return self._run_plain(cmd, timeout, on_chunk, recover, idle_timeout)

    def _drop_stale_prompt(self, drained: str) -> bool:
        """上一次 su / passwd 还停在密码提示上时，先把它打断。

        不打断的话，下一条命令会被那个残留的密码读取当成密码吃掉：命令没真正执行，
        终端里却冒出一次「Authentication failure」，看起来像是命令失败、实际当前用户
        又已经变了 —— 这类错乱就是这么来的。
        """
        if not drained or not PROMPT_RE.search(drained):
            return False
        try:
            self._send("\x03")
            self._drain(0.3)
        except Exception:
            return False
        return True

    def _wait_shell_exit(self, wait: float = 1.5, quiet: float = 0.35) -> str:
        """``exit`` / ``logout`` 发出后等当前 shell 真正退出。

        子 shell 退出时，紧跟其后写入 pty 的结束标记会被这个即将消失的 shell
        吃掉，父 shell 收不到，``_collect`` 就会一直等到空闲超时（界面卡「执行中」，
        提示符还停在 root）。这里先读一小段，看到 ``logout`` / ``注销`` 或输出
        安静下来再把标记发给父 shell。
        """
        out = ""
        last = time.time()
        deadline = last + wait
        while time.time() < deadline:
            chunk = self._recv(0.15)
            if chunk is None:
                # 顶层 shell 的 exit 会直接断开 SSH，交给调用方按断连处理
                raise SSHError("连接已被服务器关闭")
            now = time.time()
            if chunk:
                out += chunk
                last = now
                if "logout" in chunk.lower() or "注销" in chunk:
                    break
            elif now - last >= quiet:
                break
        return out

    def _run_plain(self, cmd: str, timeout: float | None = 60.0, on_chunk=None,
                   recover: bool = True, idle_timeout: float | None = None) -> tuple[int, str, str]:
        """真正发命令收输出的地方（已过安全判定，不再二次拦截）。"""
        with self._lock:
            if not self.alive:
                raise SSHError("连接已断开，请重新登录")
            # 每条新命令开始时清掉上一条可能残留的中断请求，避免误伤本次执行。
            # interrupt_current() 只在命令持有锁期间才会置位，不会早于这里。
            self._interrupt_evt.clear()
            prev_acct = self.user
            self._drop_stale_prompt(self._drain(0.08))
            token = uuid.uuid4().hex[:10]
            marker = f"NS_END_{token}:"
            marker_cmd = _marker_echo(marker)
            self._active_marker = marker_cmd
            self._marker_eaten = False
            body = cmd.rstrip("\r\n")
            pre = ""
            try:
                try:
                    if body:
                        self._send(body + "\n")
                    # 退出子 shell（sudo -i / su 之后）：必须等它真的退出再发标记，
                    # 否则标记写进了即将消失的 shell，父 shell 永远看不到 → 卡到超时。
                    if _SHELL_EXIT_RE.match(body.strip()):
                        pre = self._wait_shell_exit()
                    self._send(marker_cmd + "\n")
                except Exception as exc:
                    raise SSHError(f"发送命令失败：{exc}") from exc

                output, code, cwd, timed_out = self._collect(
                    marker, timeout, on_chunk, pre, 0, idle_timeout)
                interrupted = self._interrupt_evt.is_set()
                self._interrupt_evt.clear()
                if timed_out:
                    fixed = self._recover() if recover else False
                    if interrupted:
                        output += "\n[已按用户要求中断命令]"
                    elif idle_timeout is not None:
                        secs = f"{idle_timeout:g}"       # 0.6 秒显示为 0.6，180 秒显示为 180
                        output += f"\n[执行中断：连续 {secs} 秒无输出，判定命令已卡住]"
                    else:
                        secs = f"{timeout:g}" if isinstance(timeout, (int, float)) else "?" 
                        output += f"\n[执行超时：超过 {secs} 秒未返回]"
                    output += "，会话已自动复位，可以继续输入" if fixed else "，会话无响应，请点右上「重新连接」"
                self.cwd = cwd
                note = self._switch_note(prev_acct)
                if note:
                    output += "\n" + note
                    if on_chunk is not None:
                        on_chunk("\n" + note)
                return code, output.replace("\r\n", "\n"), cwd
            finally:
                self._active_marker = ""
                self._marker_eaten = False

    def _switch_note(self, before: str | None = None) -> str:
        """当前用户和上一次记录不同时给一句说明（离开提权 shell 也算）。"""
        if not before or not self.user:
            return ""
        if self.user != before:
            return f"[当前用户已切换为 {self.user}]"
        return ""

    def run_with_password(
        self,
        cmd: str,
        ask_password,
        timeout: float = 180.0,
        on_chunk=None,
        prompt_timeout: float = 5.0,
    ) -> tuple[int, str, str]:
        """执行会弹密码提示的命令（su / sudo）。

        ``ask_password(提示文本)`` 在工作线程里调用，返回密码串；返回 ``None``
        表示用户取消。密码只发给这条 pty，不落盘、不进历史、不进日志。
        """
        reason = interactive_reason(cmd)
        if reason:
            raise InteractiveCommand(f"已拦截交互式命令：{reason}")
        body = cmd.rstrip("\r\n")
        entry = shell_entry_user(body)      # sudo -i / sudo -s / su 会留下一个新 shell
        first = body.split()[0].rsplit("/", 1)[-1] if body.split() else ""
        prev_acct = self.user

        # 已经是目标用户了：再 su 一次只会白弹一次密码框（密码还是对方的），直接说明
        if entry and self.user_known and entry == prev_acct:
            note = f"[当前已经是 {entry} 用户，无需再切换；要回到上一个账号请输入 exit]"
            if on_chunk:
                on_chunk(note)
            return 0, note, self.cwd

        # root 切到别的用户不需要密码（PAM pam_rootok）；sudo 则先探一次时间戳是否还有效
        if first == "sudo":
            no_password = not self._sudo_needs_password()
        else:
            no_password = prev_acct == "root"
        if no_password and not entry:
            return self._run_plain(body, timeout, on_chunk)

        with self._lock:
            if not self.alive:
                raise SSHError("连接已断开，请重新登录")
            self._drop_stale_prompt(self._drain(0.08))
            token = uuid.uuid4().hex[:10]
            marker = f"NS_END_{token}:"
            try:
                self._send(body + "\n")
            except Exception as exc:
                raise SSHError(f"发送命令失败：{exc}") from exc

            # 1) 等密码提示。免密时只需很短的宽限确认「确实不弹提示」，不再固定等 1.5 秒：
            #    第二次 sudo -i 走的是 sudo timestamp 缓存，本就不会要密码，那 1.5 秒
            #    纯属空等（叠加慢探测就是界面看到的 10 来秒）。留 0.25 秒足够收住
            #    提示符回显，万一仍弹提示也不会把收尾命令当密码打进去。
            buf = ""
            emitted = 0
            asked = False
            wrong = False
            pwd = ""
            deadline = time.time() + (0.25 if no_password else prompt_timeout)
            while time.time() < deadline:
                chunk = self._recv(0.2)
                if chunk is None:
                    raise SSHError("连接已被服务器关闭")
                buf += chunk
                if PROMPT_RE.search(buf):
                    asked = True
                    break

            cancelled = False
            reprompt_note = False
            if asked:
                question = self._prompt_text(buf)
                # 提示行已经读走交给密码框，别再留在 buf 里被 _collect 重放，
                # 否则终端会显示成「密码发过去之后服务器又问了一遍」。
                buf = _strip_consumed_prompt(buf)
                pwd = ask_password(question)
                if pwd is None:
                    cancelled = True
                    self._send("\x03")            # 打断等待中的密码读取
                    self._drain(0.5)
                else:
                    try:
                        self._send(pwd + "\n")
                    except Exception as exc:
                        raise SSHError(f"发送密码失败：{exc}") from exc
                    extra = self._wait_password_result()
                    wrong = bool(FAIL_RE.search(extra))
                    if PROMPT_RE.search(extra) and not wrong:
                        # 服务器真的又问了一次：再发同一密码一次（仅一次，避免试错锁号）
                        self._send(pwd + "\n")
                        extra2 = self._wait_password_result(wait=8.0, quiet=0.5)
                        extra += extra2
                        wrong = bool(FAIL_RE.search(extra))
                        if PROMPT_RE.search(extra2):
                            self._send("\x03")
                            self._drain(0.5)
                            reprompt_note = True
                    elif PROMPT_RE.search(extra):
                        self._send("\x03")
                        self._drain(0.5)
                        reprompt_note = True
                    buf += _strip_consumed_prompt(extra)
            elif buf:
                buf = _strip_consumed_prompt(buf)

            # 2) 收尾：切 shell 的命令要先把新 shell 的提示符清掉，
            #    否则 root 登录 shell 的 "root@host:~#" 会混进后续命令输出里；
            #    同时把当前真实用户 id -un 一起带回来，用于判断到底切成功了没有
            if entry:
                tail_cmd = (f'__ns_rc=$?; export PS1=""; export PROMPT_COMMAND=""; '
                            f'stty -echo 2>/dev/null; set -o pipefail 2>/dev/null; '
                            + _marker_echo(marker, "$__ns_rc") + "\n")
            elif asked:
                tail_cmd = (f'__ns_rc=$?; stty -echo 2>/dev/null; '
                            + _marker_echo(marker, "$__ns_rc") + "\n")
            else:
                tail_cmd = _marker_echo(marker) + "\n"
            self._send(tail_cmd)

            # PAM 认证偶尔比上面的安静窗口更慢：此时 tail 会被还在等密码的 sudo
            # 当成第二次输入吃掉，然后真的再弹一次提示，标记永远回不来。
            # 发完 tail 再短查一次，命中提示就补发密码 + tail（只补一次）。
            if asked and not cancelled:
                probe = self._wait_password_result(wait=2.0, quiet=0.6)
                if PROMPT_RE.search(probe):
                    buf += _strip_consumed_prompt(probe)
                    self._send(pwd + "\n")
                    probe2 = self._wait_password_result(wait=3.0, quiet=0.5)
                    buf += _strip_consumed_prompt(probe2)
                    self._send(tail_cmd)
                else:
                    buf += probe

            output, code, cwd, timed_out = self._collect(marker, timeout, on_chunk, buf, emitted)
            notes: list[str] = []
            if timed_out:
                fixed = self._recover()
                secs = f"{timeout:g}" if isinstance(timeout, (int, float)) else "?"
                output += f"\n[执行超时：超过 {secs} 秒未返回]"
                output += "，会话已自动复位，可以继续输入" if fixed else "，会话无响应，请点右上「重新连接」"

            # 切用户成不成，以 shell 里的真实用户为准：密码提示、失败文字都只是过程
            switched = bool(entry) and self.user == entry and self.user != prev_acct
            # sudo 密码验证成功（或本来就免密）后记下时间戳：接下来 5 分钟内
            # 再执行 sudo 不会再要密码，直接走缓存，跳过慢的 `sudo -n true` 探测。
            if (first == "sudo" and not cancelled and not wrong and not reprompt_note
                    and code == 0):
                self.mark_sudo_ok()
            if cancelled:
                notes.append("[已取消：未输入密码]")
                code = -1
            elif switched:
                code = 0
                # su 输入的密码只在内存留到本次连接结束：切过去的用户的私有目录
                # 主 SFTP 读不了，Tab 补全要用它临时开一条该用户身份的 SFTP。
                # sudo -i 用当前账号密码，通常连不上目标账号，不做缓存。
                if first == "su" and pwd:
                    with self._switch_lock:
                        self._switch_passwords[entry] = pwd
                    self._home = ""   # 家目录换成新用户的，~ 补全重新解析
                if wrong:
                    # 服务器多打了一句认证失败（常见于上一次 su 的残留提示），用户确实切过去了
                    output = _strip_auth_noise(output)
                    notes.append(f"[已切换到 {entry} 用户；服务器多打的一句认证失败提示已忽略]")
                else:
                    notes.append(f"[已切换到 {entry} 用户的 shell，后续命令以 {entry} 身份执行；"
                                 f"输入 exit 返回原账号]")
            elif entry and (wrong or code not in (0, -1)):
                notes.append(f"[仍停留在 {self.user or prev_acct} 用户：没有切换到 {entry}，"
                             f"密码可能不正确，请重新执行]")
                code = code if code not in (0, -1) else 1
            elif entry:
                notes.append(f"[当前仍是 {self.user or prev_acct} 用户]")
            else:
                note = self._switch_note(prev_acct)
                if note:
                    notes.append(note)
            if reprompt_note:
                notes.append("[服务器连续两次要求密码，已中断本次命令；请核对密码后重试]")
            self.cwd = cwd
            tail_text = "".join("\n" + n for n in notes)
            output += tail_text
            if tail_text and on_chunk is not None:
                on_chunk(tail_text)
            return code, output.replace("\r\n", "\n"), cwd

    # ------------------------------------------------------------- 交互透传
    @property
    def interactive(self) -> bool:
        """是否正处在交互模式（此时用户的输入要直接送进远端程序）。"""
        return self._interactive

    def send_input(self, line: str) -> None:
        """把一整行（含回车）送进远端程序。交互模式下专用。"""
        with self._send_lock:
            if not self.chan:
                raise SSHError("连接已断开")
            self.chan.send(line + "\r")

    def send_keys(self, data: str) -> None:
        """送原始按键（Ctrl+C 之类），不追加回车。"""
        with self._send_lock:
            if not self.chan:
                raise SSHError("连接已断开")
            self.chan.send(data)

    @staticmethod
    def _inter_exit_keys(kind: str) -> str:
        """用户主动「结束交互」时，先送程序认识的退出键，让它真正退出。

        Ctrl+C (\\x03) 对 vim / vi / nano 这类全屏编辑器**只是取消当前操作，不会退出程序**。
        旧版收尾只发一个 Ctrl+C + 结束标记：标记被 vim 当成普通文本吞掉，读线程等不到、
        反复重试 3 次直到 30 分钟超时复位，界面退回普通命令模式但 vim 仍占着终端——
        之后用户输 exit、点「停止」全都无效，就是截图里的卡死现场。

        按程序类型送它真正认识的退出键，程序自己退出后 shell 回到提示符，结束标记才能
        被 shell echo 回来、干净收尾：
          - editor：先送 Esc（确保退出 insert / 取消未完成命令），再送 ``:q!\\r`` 强制退出
            （用户点「结束交互」就是放弃修改收回命令行，``:q!`` 不会因只读文件被卡住）；
          - pager / monitor（less / top…）：``q``；
          - 其它（repl / shell / db…）：Ctrl+C 通常足够，返回空串沿用原逻辑。
        """
        if kind == "editor":
            return "\x1b:q!\r"
        if kind in ("pager", "monitor"):
            return "q"
        return ""

    def finish_interactive(self) -> None:
        """请求收尾：发结束标记，让读线程知道该回命令行。

        只在真正处于交互中时才置位。交互已经自己结束时（top 按 q、vim 敲 :q）再点
        「结束交互」，这个标志没有读线程消费，会一直留到下一次交互，让它一进来就被
        判成「用户已请求收尾」——表现为下次打开 vim 立刻自己退出。
        """
        if self._interactive:
            self._finish_evt.set()

    def _send_marker(self, marker: str, interrupt: bool = True) -> None:
        """在交互程序退出后补一条结束标记，取回退出码、真实用户和目录。

        ``interrupt=False`` 用于程序**自己正常退出**的收尾：此时 shell 已经回到
        提示符，再发 Ctrl+C 只会把 ``$?`` 变成 130（128+SIGINT），于是 vim 的
        ``:wq`` 存盘退出会被误报成「命令被中途终止」。只有用户手动点「结束交互」
        且程序可能仍在前台时，才需要先发 Ctrl+C 把它打断。
        """
        with self._send_lock:
            if not self.chan:
                raise SSHError("连接已断开")
            if interrupt:
                # 用户手动结束、程序可能仍在前台：先送程序认识的退出键。
                # 关键：vim / vi 收到 Ctrl+C 只取消当前操作、不会退出（截图里反复
                # 「已发送 Ctrl+C」却依然卡在 vim 的根因），必须 Esc + :q! 才能真正
                # 退出、把 shell 交回来。先按类型送退出键，再补 Ctrl+C 清残留半行。
                kind = interactive_kind(getattr(self, "_inter_cmd", "") or "")
                exit_keys = self._inter_exit_keys(kind)
                if exit_keys:
                    self.chan.send(exit_keys)
                    time.sleep(0.25)     # 给程序一点时间处理退出键、回到 shell
                self.chan.send("\x03")
                time.sleep(0.15)
            self.chan.send(_marker_echo(marker) + "\n")

    def run_interactive(self, cmd: str, timeout: float | None = 1800.0, on_chunk=None) -> tuple[int, str, str]:
        """执行需要人机交互的命令（vi / mysql / python / tail -f ...）。

        与 ``run`` 的区别：中途不发结束标记——发早了会被交互程序当成输入吃掉。
        等用户把程序退出、点「结束交互」后，由读线程补发标记收尾。

        ``timeout=None`` 表示**不设总时长**：像 ``tail -f`` 这样一直跟随的命令会
        永久等待，只有用户点「结束交互」/ Ctrl+C 发退出键才收尾。UI 对交互命令
        就是传 None。内部收尾仍靠 ``finish_wait`` 短超时，不会被这个参数影响。
        """
        with self._lock:
            if not self.alive:
                raise SSHError("连接已断开，请重新登录")
            self._drop_stale_prompt(self._drain(0.08))
            body = cmd.rstrip("\r\n")
            token = uuid.uuid4().hex[:10]
            marker = f"NS_END_{token}:"
            self._finish_evt.clear()
            self._inter_natural_exit = False
            self._inter_cmd = body
            try:
                with self._send_lock:
                    self.chan.send(body + "\n")
            except Exception as exc:
                raise SSHError(f"发送命令失败：{exc}") from exc
            self._interactive = True
            try:
                output, code, cwd, timed_out = self._collect_interactive(marker, timeout, on_chunk)
            finally:
                self._interactive = False
                self._finish_evt.clear()
            self.cwd = cwd
            if timed_out:
                fixed = self._recover()
                if isinstance(timeout, (int, float)):
                    output += f"\n[交互超时：已持续 {int(timeout / 60)} 分钟]"
                else:
                    output += "\n[交互命令已结束]"
                output += "，会话已自动复位，可以继续输入" if fixed else "，会话无响应，请点右上「重新连接」"
            else:
                # 正常退出时也清一次 pty 残留：vim/top 退出后常补发光标复位、
                # 状态栏等序列（截图里下一条 cat 出现的 ,1A 乱码就是这么来的）。
                # 不在这里 drain，它们会被下一条命令当成输出显示出来。
                try:
                    self._drain(0.12)
                except Exception:
                    pass
            # 返回前再清一次结束事件：自动收尾（见到 1049l）与用户在 0.4s 后
            # 手动点「结束交互」可能竞争，后者若在 finally 之后 set 就会残留，
            # 导致下一次交互一进来就误判「用户已请求收尾」。这里兜底清干净。
            self._finish_evt.clear()
            return code, output.replace("\r\n", "\n"), cwd

    def _collect_interactive(self, marker: str, timeout: float | None, on_chunk):
        """读交互程序的输出，直到用户结束交互、标记回来或超时。

        ``timeout=None`` 时不设总时长：永久等待用户点「结束交互」，``tail -f``
        这类常驻命令不会被自动掐断；收尾阶段的 ``finish_deadline`` 仍按短超时推进。
        """
        deadline = None if timeout is None else time.time() + timeout
        buf, emitted = "", 0
        timed_out = False
        finishing = False
        finish_deadline = 0.0
        finish_tries = 0
        alt_seen = False  # 见过「进入交替屏幕」才认「离开」为真退出，避免误判
        alt_leave_done = False  # 本次「离开交替屏幕」已触发过收尾，避免重复 set finish
        while True:
            # 收尾阶段也要受总超时约束：否则「结束交互」后程序没退、标记没回来时，
            # finishing 会反复重置，_lock 一直持有到 1800 秒，期间用户每条输入
            # 都被判成「上一条命令还没返回」而取消。超时即强制复位、放锁。
            if deadline is not None and time.time() > deadline:
                timed_out = True
                break
            if not finishing and self._finish_evt.is_set():
                self._finish_evt.clear()
                finishing = True
                finish_tries += 1
                finish_deadline = time.time() + self.finish_wait
                try:
                    # 程序自然退出时 shell 已回提示符，直接 echo 取真实退出码；
                    # 用户手动结束时程序可能仍在前台，需要先 Ctrl+C 打断。
                    self._send_marker(marker, interrupt=not self._inter_natural_exit)
                except Exception as exc:
                    raise SSHError(f"发送结束标记失败：{exc}") from exc
            chunk = self._recv(0.13)
            if chunk is None:
                raise SSHError("连接已被服务器关闭")
            if chunk:
                buf += chunk
                if on_chunk is not None:
                    # 交互输出必须「敲一句马上看到反应」，且绝不切半截 ANSI 序列。
                    # 旧逻辑固定留末尾 24 字符：全屏程序停下来等按键时，最后那 24 字符
                    # （vim 的状态行、-- INSERT --、光标定位）就一直扣着不发 —— 用户看到
                    # 画面停在打开瞬间、按 i 没反应、「Top」状态行卡在中间。
                    # 现在改为：优先把「离开交替屏幕」序列之前的全部数据一次性放出；
                    # 其余情况用 _ansi_safe_cut 放到安全边界（只留未闭合的半截序列在缓冲里）。
                    # 这样 vim 每画一帧就能立刻看到，同时不会把 \x1b[?25l 之类切成乱码。
                    cutoff = len(buf)
                    # 结束标记不能漏给终端模拟器（否则会当成文本闪一下），留到 _cut_marker 处理
                    mpos = buf.find(marker, emitted)
                    if mpos >= 0:
                        cutoff = min(cutoff, mpos)
                    safe = _ansi_safe_cut(buf, cutoff, emitted)
                    # 「离开交替屏幕」序列要连同它之前的数据一起立刻放出，让模拟器
                    # 及时把 in_alt 翻回 False、触发界面收尾（top/vim/less 退出标志）。
                    for leave_seq in ("\x1b[?1049l", "\x1b[?1047l", "\x1b[?47l"):
                        pos = buf.find(leave_seq, emitted)
                        if pos >= 0 and pos + len(leave_seq) <= cutoff:
                            safe = max(safe, pos + len(leave_seq))
                    # 从整个 buf（而非 emitted 之后）判断进过全屏，避免 enter 序列
                    # 早已发出去后 alt_seen 一直为 False 导致不收尾。
                    enter_seqs = ("\x1b[?1049h", "\x1b[?1047h", "\x1b[?47h")
                    leave_seqs = ("\x1b[?1049l", "\x1b[?1047l", "\x1b[?47l")
                    if not alt_seen and any(s in buf for s in enter_seqs):
                        alt_seen = True
                    # 关键：vim 执行外部命令（:!ls 等）会先 1049l 离开交替屏幕、
                    # 跑完命令再 1049h 重入。此时若见到任意 1049l 就判定退出，会误发
                    # Ctrl+C + 结束标记打断 vim。只有「最后状态是离开」（最后一个
                    # 交替屏幕序列是 1049l/1047l/47l 且晚于任何 enter）才是真退出。
                    last_enter = max((buf.rfind(s) for s in enter_seqs), default=-1)
                    last_leave = max((buf.rfind(s) for s in leave_seqs), default=-1)
                    alt_leave = last_leave > last_enter
                    if alt_leave and alt_seen and not finishing and not alt_leave_done:
                        alt_leave_done = True
                        # 程序自己退出了交替屏幕（vim :wq / top q / less q）。标记本次为
                        # 自然退出，收尾时不要用 Ctrl+C 去污染 shell 的 $?。
                        self._inter_natural_exit = True
                        self._finish_evt.set()
                    if safe > emitted:
                        on_chunk(buf[emitted:safe])
                        emitted = safe
            if finishing and marker in buf:
                break
            if finishing and time.time() > finish_deadline:
                # 标记被交互程序吞掉（程序刚退出、shell 还没接管的瞬间很常见）。
                # 关键：必须在这里「直接重发标记」，不能把 finishing 置回 False 去等
                # _finish_evt —— 那个事件在本轮开头已被 clear，界面也不会再 set，
                # 于是会一直卡到 1800s 总超时，期间每条命令都被判 busy「还没返回」。
                # 连续 3 次都失败就强制复位会话放锁，绝不无限等。
                if finish_tries >= 3:
                    fixed = self._recover()
                    timed_out = True
                    if on_chunk is not None:
                        on_chunk("\n[交互收尾失败，已自动复位会话；若程序仍未退出请点右上「重新连接」]"
                                 if fixed else "\n[交互收尾失败，会话无响应，请点右上「重新连接」]")
                    break
                finish_tries += 1
                finish_deadline = time.time() + self.finish_wait
                try:
                    self._send_marker(marker)
                except Exception as exc:
                    raise SSHError(f"重发结束标记失败：{exc}") from exc
                if on_chunk is not None:
                    on_chunk("\n[交互程序仍未退出：已重发退出键，正在重试收尾……]")
        if marker not in buf:
            return buf, -1, self.cwd, timed_out
        output, code, cwd = self._cut_marker(buf, marker, on_chunk, emitted)
        return output, code, cwd, False

    # ------------------------------------------------------------------ 读通道
    # sudo 成功一次后的宽限：期间 sudo 自己的 timestamp 缓存有效，跳过探测
    SUDO_CACHE_SEC = 300.0

    def mark_sudo_ok(self) -> None:
        """记下「sudo 密码刚验证过」，之后 SUDO_CACHE_SEC 秒内不再跑 `sudo -n true`。

        测试桩也可调用它来模拟第一次 sudo -i 成功后的状态。
        """
        self._sudo_ok_at = time.time()

    def forget_sudo_ok(self) -> None:
        """让 sudo 探测缓存立即失效（用户手动 `sudo -k` 或切换账号后调用）。"""
        self._sudo_ok_at = 0.0

    def _sudo_needs_password(self) -> bool:
        """`sudo -n true` 探一次：还需要密码返回 True（探不通也按需要处理）。

        刚成功验证过 sudo 密码时直接用缓存结果返回 False：免密窗口里 sudo 一定不
        弹提示，再跑一条命令只会拖慢界面（慢 PAM 上能卡 8 秒）。缓存过期 / 从未
        验证过时仍真实探测，避免把「实际要密码」误判成免密而白等。
        """
        if time.time() - self._sudo_ok_at < self.SUDO_CACHE_SEC:
            return False
        try:
            code, _out, _cwd = self.run("sudo -n true", timeout=8.0)
        except Exception:
            return True
        if code == 0:
            self._sudo_ok_at = time.time()
        return code != 0

    def _recv(self, wait: float = 0.15) -> str | None:
        """读一段输出；超时返回空串，通道关闭返回 None。"""
        self.chan.settimeout(wait)
        try:
            data = self.chan.recv(65536)
        except (socket.timeout, TimeoutError):
            return ""
        except Exception as exc:
            raise SSHError(f"读取输出失败：{exc}") from exc
        if not data:
            return None
        return self._decoder.feed(data)

    @staticmethod
    def _prompt_text(buf: str) -> str:
        lines = [ln.strip() for ln in buf.strip().splitlines() if ln.strip()]
        return lines[-1] if lines else "Password:"

    def _wait_password_result(self, wait: float = 15.0, quiet: float = 0.8) -> str:
        """密码发出后读一段：出现失败提示立即返回，输出安静下来也返回。"""
        out = ""
        deadline = time.time() + wait
        last = time.time()
        while time.time() < deadline:
            chunk = self._recv(0.2)
            if chunk is None:
                raise SSHError("连接已被服务器关闭")
            if chunk:
                out += chunk
                last = time.time()
                if FAIL_RE.search(out):
                    return out
            elif time.time() - last >= quiet:
                return out
        return out

    def _collect(self, marker: str, timeout: float | None, on_chunk, buf: str, emitted: int,
                 idle_timeout: float | None = None):
        """从已有缓冲区继续读，直到看见结束标记。返回 (输出, 退出码, 目录, 是否超时)。

        ``idle_timeout`` 不为空时启用空闲判定：只要有字节持续到来（wget / curl 的
        ``\\r`` 进度刷新也算），就不断刷新宽限期，绝不因「总时长到了」把正在下载的
        长命令误杀；只有连续 ``idle_timeout`` 秒一个字节都没有才判定卡死。总时长
        ``timeout`` 仍作为兜底上限保留，防止某些输出不断的死循环永久占用会话。
        """
        now0 = time.time()
        # timeout=None 表示不设总时长：deadline 置空，循环只靠「用户点停止」
        # （_interrupt_evt）或 idle_timeout 收尾，否则一直等到命令自然返回。
        deadline = None if timeout is None else now0 + timeout
        last_data = now0                       # 最近一次读到字节的时刻
        timed_out = False
        # 只匹配「标记 + 退出码」的结果行：我们发的结束标记是 echo "NS_END_<token>:..."，
        # 这条 echo 命令本身会被 pty 回显，回显里 NS_END_<token>: 后面跟的是 $?（不是数字）；
        # 若直接 `marker in buf` 会在「回显的 echo 命令」处误判已结束 —— 导致提前返回、退出码
        # 被解析成 -1、甚至把 self.user 污染成 $(id -un)。所以必须用「标记后紧跟数字/-」区分真结果。
        pat = _marker_result_re(marker)
        interrupt_applied = False
        # 兜底上限：正常输出会定期裁掉已回显前缀；只有 UI 完全不消费（emitted 不前进）
        # 才会撞到 50MB，此时必须打断，防止无限输出撑爆内存。
        max_output = 50 * 1024 * 1024
        while pat.search(buf) is None:
            if len(buf) > max_output:
                # 输出过大：停止等待结束标记，强制收尾复位会话
                self._send("\x03")
                raise SSHError("命令输出超过 50 MB，已强制终止以防止内存耗尽")
            # 用户点了「停止」或改敲了新命令：把原本可能长达 120 秒的 deadline
            # 收缩成很短的宽限期。Ctrl+C 若已打断前台进程，结束标记会照常回来走
            # 正常收尾；万一没回来，最多再等 interrupt_grace 秒就强制复位、放锁，
            # 界面不再一直卡在「执行中」、后续每条输入都被判 busy。
            if self._interrupt_evt.is_set() and not interrupt_applied:
                interrupt_applied = True
                grace = time.time() + self.interrupt_grace
                deadline = grace if deadline is None else min(deadline, grace)
            clock = time.time()
            idle_over = (idle_timeout is not None and clock - last_data >= idle_timeout)
            if (deadline is not None and clock > deadline) or idle_over:
                timed_out = True
                break
            chunk = self._recv(0.15)
            if chunk is None:
                raise SSHError("连接已被服务器关闭")
            if not chunk:
                continue
            last_data = time.time()            # 收到任何字节即续命（含 \r 进度刷新）
            buf += chunk
            # 前台程序（如 conda create / rm -i / python input()）可能把紧跟命令
            # 发出的结束标记当成对确认提示的回答读走，回显成
            # `Proceed ([y]/n)? Invalid choice: echo "NS_END_..."`。
            # 标记一旦被吃掉，程序退出后 shell 就再也不会回显它，必须记下来，
            # 等用户通过 send_to_running 回答后补发一次结束标记。
            if not self._marker_eaten and marker in chunk:
                result_re = _marker_result_re(marker)
                for line in chunk.splitlines():
                    if (marker in line
                            and not line.lstrip().startswith("echo ")
                            and not result_re.search(line)):
                        self._marker_eaten = True
                        break
            if on_chunk is not None:
                # 按「整行边界」把数据交给 UI：ll 这类列目录输出只有在完整行上才能正确识别
                # 文件名，半行切片会被 colorize_plain 把最后一个字段（时间列）误判成文件名而错色
                # （时间染蓝、文件夹反而白）。没有换行时退回「保留 128 字符尾巴」的旧策略，避免
                # \r 进度条类输出卡住不显示。
                nl = buf.rfind("\n", emitted)
                if nl >= emitted:
                    safe = nl + 1
                else:
                    # 没有换行时保留末尾 128 字节，避免把半行 ANSI 序列吐出去。
                    # 但 pip/rich/uv 的长下载进度帧是「\r\x1b[2K内容」且**没有帧尾\n**，
                    # 一帧约 100 字节：固定扣 128 字节会把整帧扣住，下载刚开始或网速慢时
                    # 界面上完全看不到进度条和速率。若尾段出现 \r，至少吐到最后一个 \r，
                    # 让已完成的一帧马上进入进度状态机（_ansi_safe_cut 仍防切断 ANSI）。
                    safe = max(emitted, len(buf) - 128)
                    if buf.rfind("\r", emitted) >= emitted:
                        safe = len(buf)
                # 再退到 ANSI 序列边界：ll 的 \\x1b[01;34m（蓝色目录）等 SGR
                # 若在半行兜底时被切断，前半片 ESC 被剥、后半片变成可见乱码，
                # AnsiRenderer 也就无法给目录上色（显示为白色）。
                safe = _ansi_safe_cut(buf, safe, emitted)
                if safe > emitted:
                    segment = buf[emitted:safe]
                    emitted = safe
                    if on_chunk is not None:
                        # 结束标记（echo 命令回显 + 结果行）不该泄漏到终端，过滤掉再显示
                        shown = self._strip_marker_lines(segment, marker)
                        if shown:
                            on_chunk(shown)
            # 长下载（hf download / docker pull）会持续吐进度帧，累计输出轻松超过
            # 50MB。已交给 UI 的前缀没有再保留的必要，定期裁掉，避免 buf 无限增长
            # 把内存拖爆、进而让主线程卡死。尾部必须保留：结束标记行不回显但仍在
            # buf 里，且 ANSI 序列可能横跨切点。
            if len(buf) > 4 * 1024 * 1024:
                tail_keep = 256 * 1024
                drop = min(emitted, max(0, len(buf) - tail_keep))
                if drop > 0:
                    buf = buf[drop:]
                    emitted -= drop

        m = pat.search(buf)
        idx = m.start() if m else -1
        if idx < 0:
            return buf, -1, self.cwd, timed_out
        output, code, cwd = self._cut_marker(buf, marker, on_chunk, emitted)
        return output, code, cwd, False

    def _cut_marker(self, buf: str, marker: str, on_chunk, emitted: int):
        """把缓冲区在结束标记处切开，解析出 (输出, 退出码, 目录)。

        新标记是 ``<码>:<用户>:<conda环境>:<conda类型>:<目录>``；老版本发的
        ``<码>:<用户>:<目录>`` 仍要认，避免测试桩或回滚时整套协议失效。目录永远
        放在最后一段，所以路径里带冒号也不会被截断。
        """
        m = _marker_result_re(marker).search(buf)
        idx = m.start() if m else -1
        if idx < 0:
            return buf, -1, self.cwd
        output = buf[:idx]
        code, cwd = -1, self.cwd
        try:
            tail = buf[idx + len(marker):].split("\n", 1)[0].strip()
            # 全屏程序退出时会在标记和退出码之间补 ANSI 序列（\\x1b[?25h 等），
            # 剥掉后再解析，否则退出码会被读成 -1、目录被污染。
            tail = _MARKER_TAIL_STRIP.sub("", tail).strip()
            code_s, _, rest = tail.partition(":")
            acct, _, rest = rest.partition(":")
            if rest.startswith("/"):
                # 老格式：用户后面直接跟目录
                env_s, conda_kind, cwd_s = "", "", rest
            else:
                # 新格式：conda 环境 + conda 是否为本 shell 的函数 + 目录
                env_s, _, rest = rest.partition(":")
                conda_kind, _, cwd_s = rest.partition(":")
            code = int(code_s) if code_s.strip().lstrip("-").isdigit() else -1
            acct = acct.strip()
            if acct and "/" not in acct and len(acct) <= 64:
                self.user = acct
                self.user_known = True
            # 只有 conda 真的是当前 shell 的函数，才认这个环境名：su 到 root 时
            # CONDA_DEFAULT_ENV 常被继承下来，但 root 没跑 conda init，不该显示 (base)
            self.conda_env = env_s.strip() if conda_kind.strip() == "function" else ""
            cwd = cwd_s.strip() or self.cwd
        except Exception:
            code, cwd = -1, self.cwd
        if output.endswith("\r\n"):
            output = output[:-2]
        elif output.endswith("\n"):
            output = output[:-1]
        if on_chunk is not None and emitted < len(output):
            tail = self._strip_marker_lines(output[emitted:], marker)
            if tail:
                on_chunk(tail)
        return output, code, cwd

    @staticmethod
    def _strip_marker_lines(text: str, marker: str) -> str:
        """过滤掉带结束标记的行（echo 命令回显 + 结果行），避免泄漏到终端显示。

        run 发出的结束标记是 ``echo "NS_END_<token>:..."``，这条命令本身会被 pty 回显，
        紧接着又输出一行 ``NS_END_<token>:<码>:<用户>:<环境>:<类型>:<目录>`` 作为结果。两者都包含
        ``NS_END_<token>:``，按行过滤掉即可，不影响正常命令输出（token 是随机 10 位十六
        进制，几乎不可能撞上真实输出）。
        """
        if marker not in text:
            return text
        kept = [ln for ln in text.split("\n") if marker not in ln]
        return "\n".join(kept)

    # ------------------------------------------------------------------ SFTP
    def sftp(self) -> paramiko.SFTPClient:
        with self._sftp_lock:
            if self._sftp is None:
                if not self.client:
                    raise SSHError("连接已断开")
                self._sftp = self.client.open_sftp()
            return self._sftp

    @staticmethod
    def _entries_from_sftp(sftp, path: str) -> list[dict]:
        entries = []
        for a in sftp.listdir_attr(path):
            mode = a.st_mode or 0
            entries.append(
                {
                    "name": a.filename,
                    "is_dir": statmod.S_ISDIR(mode),
                    "is_link": statmod.S_ISLNK(mode),
                    "size": a.st_size or 0,
                    "mtime": (a.st_mtime or 0) * 1000,
                    "perm": statmod.filemode(mode),
                    "owner": str(a.st_uid),
                    "group": str(a.st_gid),
                    "path": posixpath.join(path, a.filename) if path != "/" else "/" + a.filename,
                }
            )
        entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
        return entries

    def _switch_user_sftp(self, user: str, pwd: str):
        """用 su 时输入的密码另开一条该用户身份的 SFTP，只留内存、严格校验主机指纹。"""
        with self._switch_lock:
            hit = self._switch_sftp.get(user)
            if hit is not None:
                old_client, old_sftp = hit
                try:
                    old_sftp.stat(".")
                    return old_sftp
                except Exception:
                    self._switch_sftp.pop(user, None)
                    try:
                        old_sftp.close()
                    except Exception:
                        pass
                    try:
                        old_client.close()
                    except Exception:
                        pass
            client = paramiko.SSHClient()
            entry = f"{self.host}:{self.port}"
            try:
                known = _load_known_hosts()
            except HostKeyStoreError as exc:
                client.close()
                raise SSHError(f"已拒绝连接：{exc}") from exc

            class _SameHostPolicy(paramiko.MissingHostKeyPolicy):
                def missing_host_key(self, client_, hostname, key):
                    fp = _fingerprint(key)
                    recorded = known.get(entry)
                    if recorded != fp:
                        raise HostKeyChangedError(
                            f"主机密钥已变更（{entry}）：记录 {recorded}，现在 {fp}，已拒绝"
                        )

            client.set_missing_host_key_policy(_SameHostPolicy())
            if self.legacy_sha1:
                _ensure_legacy_host_key()
            try:
                client.connect(
                    hostname=self.host, port=self.port, username=user, password=pwd,
                    timeout=min(10.0, self.timeout), banner_timeout=15.0,
                    auth_timeout=10.0, look_for_keys=False, allow_agent=False,
                )
                sftp = client.open_sftp()
            except Exception as exc:
                client.close()
                # 密码改了 / 该用户禁止 SSH 登录：忘掉，避免每次按 Tab 都失败重试
                self._switch_passwords.pop(user, None)
                raise SSHError(f"无法以 {user} 身份读取目录（{exc}）") from exc
            self._switch_sftp[user] = (client, sftp)
            return sftp

    def listdir(self, path: str) -> list[dict]:
        try:
            with self._sftp_lock:
                sftp = self.sftp()
                return self._entries_from_sftp(sftp, path)
        except OSError:
            # 主 SFTP 始终用登录账号：su 到 lianghua 后读它的 750 私有目录会
            # PermissionError，Tab 补全因此静默失效。有 su 密码就临时以新用户列目录。
            user = self.elevated
            with self._switch_lock:
                pwd = self._switch_passwords.get(user or "", "")
            if user and pwd:
                try:
                    return self._entries_from_sftp(self._switch_user_sftp(user, pwd), path)
                except Exception:
                    pass
            raise

    def normalize(self, path: str) -> str:
        if path in ("", "."):
            return self.cwd if self.cwd.startswith("/") else "."
        if path == "~":
            return "."
        return posixpath.normpath(path)

    def home_dir(self) -> str:
        """当前 shell 用户的家目录（Tab 补全解析 ~ 用）：su 后不能再用登录账号的家目录。"""
        if self._home:
            return self._home
        acct = self.user or self.username or ""
        guess = "/root" if acct == "root" else f"/home/{acct}"
        with self._switch_lock:
            pwd = self._switch_passwords.get(acct, "")
        try:
            if acct and pwd:
                self._home = self._switch_user_sftp(acct, pwd).normalize(".") or guess
            else:
                with self._sftp_lock:
                    self._home = self.sftp().normalize(".") or guess
        except Exception:
            self._home = guess
        return self._home

    def mkdir(self, path: str) -> None:
        with self._sftp_lock:
            self.sftp().mkdir(path)

    def remove(self, path: str, is_dir: bool) -> None:
        with self._sftp_lock:
            if is_dir:
                self._rmtree(path)
            else:
                self.sftp().remove(path)

    def rename(self, old: str, new: str) -> None:
        with self._sftp_lock:
            self.sftp().rename(old, new)

    # -------------------------------------------------- 目录递归工具
    def _makedirs(self, remote_dir: str) -> None:
        """在远端逐级创建目录（等价于 mkdir -p），已存在的段直接跳过。"""
        with self._sftp_lock:
            sftp = self.sftp()
            to_make = []
            cur = (remote_dir or "").rstrip("/")
            while cur and cur not in ("/", "."):
                try:
                    sftp.stat(cur)
                    break
                except IOError:
                    to_make.append(cur)
                    parent = posixpath.dirname(cur)
                    if parent == cur:
                        break
                    cur = parent
            for p in reversed(to_make):
                try:
                    sftp.mkdir(p)
                except IOError:
                    pass

    def _rmtree(self, remote_dir: str) -> None:
        """递归删除远端目录（含子目录与文件），空目录逐个 rmdir。"""
        with self._sftp_lock:
            sftp = self.sftp()

            def _walk(p: str) -> None:
                try:
                    entries = sftp.listdir_attr(p)
                except IOError:
                    return
                for a in entries:
                    full = posixpath.join(p, a.filename)
                    mode = a.st_mode or 0
                    if statmod.S_ISDIR(mode) and not statmod.S_ISLNK(mode):
                        _walk(full)
                        try:
                            sftp.rmdir(full)
                        except IOError:
                            pass
                    else:
                        try:
                            sftp.remove(full)
                        except IOError:
                            pass

            _walk(remote_dir)
            try:
                sftp.rmdir(remote_dir)
            except IOError:
                pass

    def _upload_tree(self, src_dir: str, dst_dir: str, progress=None) -> None:
        """递归上传本地目录到远端 ``dst_dir``（dst 即最终目录，内容直接落进去）。"""
        with self._sftp_lock:
            sftp = self.sftp()
            try:
                sftp.stat(dst_dir)
            except IOError:
                self._makedirs(dst_dir)
            files = []
            for root, _dirs, names in os.walk(src_dir, followlinks=False):
                for n in names:
                    s = os.path.join(root, n)
                    rel = os.path.relpath(s, src_dir).replace(os.sep, "/")
                    files.append((s, posixpath.join(dst_dir, rel)))
            for s, d in files:
                self._makedirs(posixpath.dirname(d))
                sftp.put(s, d, callback=progress)

    def _sftp_get_safe(self, sftp, remote: str, local: str, progress=None) -> None:
        """下载到同目录临时文件后原子替换，避免跟随本地符号链接逃逸 / TOCTOU。

        目标路径由调用方经过 safe_local_target 校验；这里不直接 sftp.get 打开
        最终路径，因此即使目标被替换成符号链接也不会写到本地目录以外。
        """
        import tempfile
        directory = os.path.dirname(os.path.abspath(local)) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".myshell_dl_", dir=directory)
        os.close(fd)
        try:
            with open(tmp, "wb") as fh:
                sftp.getfo(remote, fh, callback=progress)
            os.replace(tmp, local)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _download_tree(self, remote_dir: str, local_dir: str, progress=None) -> None:
        """递归下载远端目录到本地 ``local_dir``（local 即最终目录，内容直接落进去）。"""
        os.makedirs(local_dir, exist_ok=True)
        with self._sftp_lock:
            sftp = self.sftp()
            files = []
            stack = [remote_dir]
            while stack:
                cur = stack.pop()
                try:
                    entries = sftp.listdir_attr(cur)
                except IOError:
                    continue
                for a in entries:
                    full = posixpath.join(cur, a.filename)
                    mode = a.st_mode or 0
                    if statmod.S_ISLNK(mode):
                        continue            # 跳过符号链接，避免循环 / 歧义
                    if statmod.S_ISDIR(mode):
                        stack.append(full)
                    else:
                        rel = posixpath.relpath(full, remote_dir)
                        # 远端文件名可能含 \ 或 ..，逐段净化后再拼本地路径，防止逃逸 local_dir
                        from .files_panel import safe_local_name
                        parts = [safe_local_name(p) for p in rel.split("/")]
                        files.append((full, os.path.join(local_dir, *parts)))
            for remote_file, local_file in files:
                from .files_panel import safe_local_target
                local_file = safe_local_target(os.path.dirname(local_file) or ".",
                                               os.path.basename(local_file))
                self._sftp_get_safe(sftp, remote_file, local_file, progress)

    def download(self, remote: str, local: str, progress=None) -> None:
        with self._sftp_lock:
            sftp = self.sftp()
            try:
                mode = sftp.stat(remote).st_mode or 0
            except IOError:
                mode = 0
        if statmod.S_ISDIR(mode):
            self._download_tree(remote, local, progress)
        else:
            from .files_panel import safe_local_target
            local = safe_local_target(os.path.dirname(os.path.abspath(local)) or ".",
                                      os.path.basename(local))
            with self._sftp_lock:
                self._sftp_get_safe(self.sftp(), remote, local, progress)

    def upload(self, local: str, remote: str, progress=None) -> None:
        if os.path.isdir(local):
            self._upload_tree(local, remote, progress)
        else:
            with self._sftp_lock:
                self.sftp().put(local, remote, callback=progress)

    def read_text(self, path: str, limit: int = 200000) -> str:
        with self._sftp_lock:
            with self.sftp().open(path, "r") as fh:
                data = fh.read(limit)
        # 文件内容不能复用会话解码器（会把半截汉字带进命令输出），单独整块择优解码
        return _decode_bytes(data)
