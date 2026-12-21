"""把命令退出码翻译成用户看得懂的话。

界面和 AI 日志里不再只写「退出码 1」，而是写成「退出码 1 · 命令执行失败」，
需要解释的再补一句常见原因，省得每次都要回来问这个数字是什么意思。
"""
from __future__ import annotations

import signal

# 常见信号对应的中文说明
_SIGNALS = {
    1: "终端连接被挂断",
    2: "你按了 Ctrl-C",
    3: "你按了 Ctrl-\\ 退出",
    9: "被系统强制结束（常见于内存不足）",
    13: "管道另一端提前关闭（比如 | head 截断了）",
    15: "被 kill 正常终止",
}

# 特殊退出码（非 128+ 的那部分）
_SPECIAL = {
    -1: ("没拿到退出码", "通常是执行超时或输出被截断，看看上面有没有超时提示"),
    1: ("命令执行失败", "常见原因：参数写错、没有权限，或者 grep 没有匹配到任何内容"),
    # 退出码 2 在各命令里含义不统一（ls 找不到文件、grep 文件不存在、curl 参数问题都用它），
    # 不能武断翻译成「用法错误」——客户端已有明确回执时再叠加这句只会误导用户。
    2: ("命令未成功", "退出码 2 的具体含义看命令输出；不同命令定义不一样"),
    126: ("文件找到了，但没有执行权限", "用 chmod +x 加上执行权限；放在 /tmp 这类挂载点时还要看是否带 noexec"),
    127: ("找不到这个命令", "检查命令拼写，或者先安装对应的软件包"),
    255: ("SSH 层出错", "常见于跳转登录失败、认证失败，或连接被中途断开"),
}


def explain(code: int) -> tuple[str, str]:
    """返回 (一句话说明, 补充提示)；成功时提示为空串。"""
    try:
        code = int(code)
    except (TypeError, ValueError):
        return ("没拿到退出码", "命令结果无法判断，建议重跑一次")
    if code == 0:
        return ("成功", "")
    if code in _SPECIAL:
        return _SPECIAL[code]
    if 128 < code <= 128 + 64:
        sig = code - 128
        name = _SIGNALS.get(sig, f"信号 {sig}")
        return ("命令被中途终止", f"{name}；这不是脚本本身写错了，而是被外部打断")
    if 3 <= code <= 125:
        return ("命令没有正常结束", "退出码由命令自己定义，具体看上面的输出说明")
    return ("命令异常结束", f"退出码 {code} 不在常见范围内，可结合输出排查")


def label(code: int) -> str:
    """一行版，用于终端和 AI 日志：``退出码 1 · 命令执行失败``。"""
    title, _hint = explain(code)
    return f"退出码 {code if isinstance(code, int) else '未知'} · {title}"


def brief(code: int) -> str:
    """只返回白话结论、不带退出码数字：``命令被中途终止``。

    终端里的提示条用这个版本——用户要的是「发生了什么」，退出码数字留给
    日志与 AI 排查用，不必在界面上重复一遍。
    """
    return explain(code)[0]


def hint(code: int) -> str:
    return explain(code)[1]


def result_line(code: int) -> str:
    """AI 日志里的一行结论：成功只说「执行成功」（退出码 0 是废话），失败说清是什么问题。"""
    if code == 0:
        return "执行成功"
    return label(code)


def for_model(code: int) -> str:
    """给大模型看的版本：数字 + 含义，避免它误判成功/失败。"""
    title, _ = explain(code)
    return f"{code}（{title}）"
