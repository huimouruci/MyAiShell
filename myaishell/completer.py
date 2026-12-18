"""命令行路径补全：解析光标所在词 -> 远程列目录 -> 算公共前缀。

这里只做纯逻辑（不碰 Qt），便于离线单测；列目录的能力由调用方以 listdir 回调传入。
"""
from __future__ import annotations

import posixpath

# 会把一个 token 分开的字符（空格与常见 shell 分隔符）
SEPARATORS = " \t\r\n;|&<>()"

# 补全后不需要转义的安全字符
_SAFE = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    "._-+@%:,=^/"
)

MAX_SHOW = 200          # 候选列表最多显示多少项


def token_start(text: str, pos: int) -> int:
    """返回 pos 所在 token 的起始下标。"""
    i = max(0, min(pos, len(text)))
    while i > 0 and text[i - 1] not in SEPARATORS:
        i -= 1
    return i


def word_at(text: str, pos: int) -> tuple[int, str]:
    """返回 (起始下标, 从起点到光标的那段文本)。"""
    start = token_start(text, pos)
    return start, text[start:pos]


def split_typed(word: str) -> tuple[str, str]:
    """把待补全的词拆成 (目录前缀, 待匹配前缀)，目录前缀保留用户原样写法。"""
    idx = word.rfind("/")
    if idx < 0:
        return "", word
    return word[: idx + 1], word[idx + 1 :]


def resolve_dir(typed_dir: str, cwd: str, home: str) -> str:
    """把用户写的目录前缀解析成可以 listdir 的绝对路径。"""
    cwd = cwd if cwd and cwd.startswith("/") else (home or "/")
    if not typed_dir:
        return cwd
    if typed_dir.startswith("~"):
        rest = typed_dir[1:]
        if rest and not rest.startswith("/"):
            # ~user/ 形式：按 /home/user 猜
            user, _, tail = rest.partition("/")
            return posixpath.normpath(posixpath.join("/home", user, tail or ""))
        return posixpath.normpath(posixpath.join(home or "/", rest.lstrip("/")))
    if typed_dir.startswith("/"):
        return posixpath.normpath(typed_dir)
    return posixpath.normpath(posixpath.join(cwd, typed_dir))


def Escape(name: str) -> str:  # noqa: N802 - 保持与内部用法一致
    return "".join(c if c in _SAFE else "\\" + c for c in name)


def common_prefix(names: list[str]) -> str:
    if not names:
        return ""
    first, last = min(names), max(names)
    i = 0
    while i < len(first) and i < len(last) and first[i] == last[i]:
        i += 1
    return first[:i]


def complete(word: str, cwd: str, home: str, listdir) -> dict | None:
    """核心入口。listdir(path) -> [{'name': str, 'is_dir': bool}, ...]。

    返回 None 表示没有可补的内容；否则返回候选信息。
    """
    # 空词也要补：命令后敲了空格再按 Tab（`cat ` + Tab）时，shell 会列出
    # 当前目录下的文件。这里不能因为 word 为空就直接返回，否则用户看到
    # 「Tab 没反应」。调用方负责区分「命令中间的空格」与「空输入行」。
    typed_dir, base = split_typed(word)
    target = resolve_dir(typed_dir, cwd, home)
    try:
        entries = listdir(target)
    except OSError:
        return None          # 目录不存在 / 无权限：当作没有候选
    except Exception:
        raise                # sftp 不可用等异常交给界面提示，避免静默失效
    matches = []
    for e in entries or []:
        name = e.get("name") or ""
        if not name:
            continue
        # 未输入 . 时不补隐藏文件，和 shell 行为一致
        if name.startswith(".") and not base.startswith("."):
            continue
        if name.startswith(base):
            matches.append({"name": name, "is_dir": bool(e.get("is_dir"))})
    if not matches:
        return None
    return {"word": word, "typed_dir": typed_dir, "base": base, "target": target, "matches": matches}


def replacement(info: dict) -> dict:
    """根据候选算出替换文本。

    - 唯一命中：直接补完，目录补 `/`、普通文件补一个空格
    - 多命中但公共前缀更长：补到公共前缀
    - 否则：不改文本，给出候选列表
    """
    matches = info["matches"]
    typed_dir = info["typed_dir"]
    base = info["base"]

    if len(matches) == 1:
        m = matches[0]
        text = typed_dir + Escape(m["name"])
        if m["is_dir"]:
            text += "/"
        else:
            text += " "
        return {"word": text, "candidates": [], "total": 1}

    names = [m["name"] for m in matches]
    cp = common_prefix(names)
    if len(cp) > len(base):
        return {"word": typed_dir + Escape(cp), "candidates": [], "total": len(matches)}

    shown = []
    for m in matches[:MAX_SHOW]:
        shown.append(Escape(m["name"]) + ("/" if m["is_dir"] else ""))
    return {"word": None, "candidates": shown, "total": len(matches)}
