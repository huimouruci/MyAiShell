"""统一的日志 / 配置脱敏规则。

所有落盘日志（syslog / oplog）与坏配置备份共用这一套规则，避免两处漂移导致
凭据泄露。命中片段整体替换为 ***；规则以「宁可多脱敏」为原则，覆盖命令行里
常见的密码 / token 写法。

长文本按窗口切分并在边界处保留重叠，敏感值跨块时也能被完整命中；匹配以
全局区间为单位回写，不会把重复窗口的内容写多遍。
"""
from __future__ import annotations

import json
import re

# (正则, 替换模板)。模板中的 \1 / \2 等沿用原匹配的前缀，便于阅读日志。
SECRET_RULES: tuple[tuple[re.Pattern, str], ...] = (
    # API Key：sk- 开头的长串
    (re.compile(r"sk-[A-Za-z0-9_-]{8,}", re.IGNORECASE), "***"),
    # Authorization: Bearer xxx（非 sk- 前缀的 token）
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1***"),
    # JSON 字段："password": "值" / 'api_key':'值'（键与冒号隔着引号，普通 key: 规则不匹配）
    (re.compile(
        r"(?i)([\"']?(?:password|passwd|pwd|secret|token|api[_-]?key|authorization|passphrase)[\"']?\s*[:=]\s*[\"']?)"
        r"(?!Bearer\b|Basic\b|\*\*\*)[^\"'\s,;}]{3,}"
    ), r"\1***"),
    # key=value / key: value：password / passwd / token / secret / api_key 等
    (re.compile(
        r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|authorization|passphrase)"
        r"([=:]\s*|['\"]?\s+)(?!Bearer\b|Basic\b|\*\*\*)[^\s,;'\"}]{3,}"
    ), r"\1\2***"),
    # 环境变量赋值：export XXX_TOKEN=xxx / TOKEN=xxx（大写 + 下划线变量名）
    (re.compile(r"\b([A-Z][A-Z0-9_]*(?:TOKEN|SECRET|KEY|PASSWORD|PASSWD))([=:]\s*)(\S++)"),
     r"\1\2***"),
    # URL 中的 user:password@host（固定协议前缀长度，避免长串回溯）
    (re.compile(r"(?i)\b(https?|ftp|ssh|mysql|redis|postgres)://([^/@\s:]{1,64}):([^/@\s]{1,128})@"),
     r"\1://\2:***@"),
    # 无协议前缀的裸凭据 user:pass@host
    (re.compile(r"(?<!://)(?<![\w/])([A-Za-z0-9._~%-]{1,64}):([^\s/@]{3,128})@(?=[^\s/])"),
     r"\1:***@"),
    # -p 密码：空格/等号/冒号分隔（sshpass -p xxx / -p=xxx）
    (re.compile(r"(?<!\w)-p[=: ]+\S+", re.IGNORECASE), "***"),
    # 紧贴形式 -pSecret / -p'secret'（排除 -path/-port/-pid 等常见参数）
    (re.compile(r"(?<!\w)-p(?!(?:ath|ort|id|rovision|ython|recise|rint)\b)(?=[\dA-Za-z\x22\x27])\S+"), "***"),
    # mysql -u user -pSecret 之前已覆盖；这里覆盖 --password=xxx 全小写
    (re.compile(r"(?i)--password[=: ]+\S+"), "***"),
    # redis-cli -a / --auth 明文口令
    (re.compile(r"(?i)(redis-cli\s+-(?:a|--auth)\s+)(\S+)"), r"\1***"),
    # mysql -pSecret（非空格分隔的形式）
    (re.compile(r"(?i)(mysql\s+-p)([^\s]+)"), r"\1***"),
    # echo <pwd> | sudo -S ...：口令在管道前面，不在 -S 后面
    (re.compile(r"(?i)(\b(?:echo|printf)\s+)([^\s|]{3,})(\s*\|\s*sudo\s+-S\b)"), r"\1***\3"),
)

# 兼容旧代码里对 SECRET_PATTERNS 的直接引用
SECRET_PATTERNS = tuple(p for p, _ in SECRET_RULES)

_CHUNK = 8192
_OVERLAP = 512              # 大于任何单个敏感串的常见长度，覆盖分块边界
SECRET_KEYS = {"password", "passwd", "pwd", "secret", "token", "api_key", "apikey",
               "authorization", "passphrase"}


def _spans(text: str, pat: re.Pattern) -> list[tuple[int, int]]:
    """在重叠窗口里找出全部命中区间（全局坐标），去重。"""
    spans: set[tuple[int, int]] = set()
    step = _CHUNK - _OVERLAP
    for start in range(0, len(text), step):
        end = min(start + _CHUNK, len(text))
        for m in pat.finditer(text[start:end]):
            spans.add((start + m.start(), start + m.end()))
    return sorted(spans)


def _apply_rules(text: str) -> str:
    for pat, repl in SECRET_RULES:
        spans = _spans(text, pat)
        if not spans:
            continue
        # 先算好每处的替换文本，再从右往左回写，避免前面的替换改变后面的下标
        pieces: list[tuple[int, int, str]] = []
        for m in pat.finditer(text):
            if (m.start(), m.end()) in set(spans):
                pieces.append((m.start(), m.end(), m.expand(repl)))
        for start, end, replacement in reversed(pieces):
            text = text[:start] + replacement + text[end:]
    return text


def mask(text: str) -> str:
    """把文本里的敏感片段替换为 ***，保留前缀（如 Bearer ）便于阅读。

    超长文本按 8 KB 窗口处理，窗口间保留 512 字符重叠：敏感值恰好落在边界时
    仍会在某个完整窗口里被命中；回写按全局区间去重，不会重复输出重叠部分。
    """
    s = "" if text is None else str(text)
    if not s:
        return s
    return _apply_rules(s)


def mask_config_text(raw: str) -> str:
    """坏配置备份专用：先按 JSON 结构脱敏，再兜底跑正则规则。

    标准 JSON 的 ``"password": "值"`` 键与冒号之间隔着引号，纯正则容易漏掉；
    这里递归遍历所有字典键，命中敏感键直接替换为 ***，非 JSON 文本仍由
    :func:`mask` 兜底。
    """
    try:
        data = json.loads(raw)
    except Exception:
        return mask(raw)

    def walk(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                if str(key).lower() in SECRET_KEYS and isinstance(value, (str, int, float)):
                    obj[key] = "***"
                else:
                    walk(value)
        elif isinstance(obj, list):
            for value in obj:
                walk(value)

    walk(data)
    return mask(json.dumps(data, ensure_ascii=False, indent=2))
