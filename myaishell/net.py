"""HTTP 连接策略：跟随系统代理 / 强制直连 / 自定义代理，并带失效代理自动降级。

真实踩过的坑：用户机器上装过 Clash 一类的代理，系统代理指向 127.0.0.1:7890。
代理软件今天是关的，但 Windows 的「使用代理服务器」开关还开着，
于是 urllib 把所有请求（包括内网 10.x 的模型服务）都送去那个已经不存在的端口，
报 `[WinError 10061] 由于目标计算机积极拒绝，无法连接。`——
看起来像"昨天还能用今天连不上"，其实服务一直是好的。

因此这里做三件事：
1. 内网 / 本机地址永远绕过代理（不可能需要代理才能访问 10.x）；
2. 代理连接被拒时自动改用直连重试，成功则记录一条提示；
3. 失败时给出能直接照着修的中文原因，而不是把 WinError 原样抛给用户。
"""
from __future__ import annotations

import ipaddress
import socket
import urllib.error
import urllib.parse
import urllib.request

# proxy 字段可选值：auto（默认）/ direct / http://host:port
PROXY_AUTO = "auto"
PROXY_DIRECT = "direct"

_LAST_NOTE = ""


class NetError(Exception):
    """带人话解释的网络错误。"""


def last_note() -> str:
    """最近一次请求里值得告诉用户的事（例如"系统代理失效，已改直连"）。"""
    return _LAST_NOTE


def _set_note(text: str) -> None:
    global _LAST_NOTE
    _LAST_NOTE = text


def _host_of(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "").strip()
    except Exception:
        return ""


def is_local_host(host: str) -> bool:
    """本机 / 内网地址：这类地址走代理一定是错的。"""
    if not host:
        return False
    low = host.lower()
    if low in ("localhost", "::1") or low.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(low)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def _system_proxy(url: str) -> str:
    """当前系统/环境变量里实际会用的代理（没有则空串）。"""
    host = _host_of(url)
    try:
        if urllib.request.proxy_bypass(host):
            return ""
    except Exception:
        pass
    try:
        proxies = urllib.request.getproxies()
    except Exception:
        return ""
    scheme = (urllib.parse.urlparse(url).scheme or "http").lower()
    return str(proxies.get(scheme) or proxies.get("http") or "").strip()


def _clone(req: urllib.request.Request) -> urllib.request.Request:
    """复制一份请求。

    ProxyHandler 命中代理时会就地改写 Request 的 host / _tunnel_host，
    同一个对象再拿去直连就会连到代理地址上，所以每次尝试都要用新的。
    """
    return urllib.request.Request(
        req.full_url,
        data=req.data,
        headers=dict(req.header_items()),
        method=req.get_method(),
    )


# AI 接口是出站请求：模型端点被篡改或被 DNS 劫持时，服务端可以返回超大响应体。
# 无上限的 resp.read() 会把进程内存吃光，因此声明值与流式读取双重设限。
MAX_RESPONSE_BYTES = 16 * 1024 * 1024


def _open(req: urllib.request.Request, timeout: float, proxy: str | None) -> bytes:
    handler = urllib.request.ProxyHandler({} if proxy is None else {"http": proxy, "https": proxy})
    opener = urllib.request.build_opener(handler)
    with opener.open(_clone(req), timeout=timeout) as resp:
        declared = resp.headers.get("Content-Length") or ""
        try:
            if declared and int(declared) > MAX_RESPONSE_BYTES:
                raise NetError(f"模型响应过大（声明 {declared} 字节），已拒绝")
        except ValueError:
            pass
        buf = bytearray()
        while True:
            chunk = resp.read(64 * 1024)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > MAX_RESPONSE_BYTES:
                raise NetError("模型响应超过 16 MB，已中断")
        return bytes(buf)


def _refused(exc: BaseException) -> bool:
    """连接被拒（典型：代理软件没开）。"""
    seen = []
    cur: BaseException | None = exc
    while cur is not None and len(seen) < 4:
        seen.append(cur)
        cur = cur.__cause__ or cur.__context__  # type: ignore[assignment]
    for item in seen:
        if isinstance(item, ConnectionRefusedError):
            return True
        if isinstance(item, OSError) and getattr(item, "errno", None) in (10061, 111, 61):
            return True
    text = str(exc)
    return "10061" in text or "refused" in text.lower() or "积极拒绝" in text


def _reason(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.URLError) and getattr(exc, "reason", None):
        return str(exc.reason)
    return str(exc)


def _human(url: str, exc: BaseException, tried: list[str]) -> str:
    reason = _reason(exc)
    host = _host_of(url)
    tried_txt = " → ".join(tried)
    if _refused(exc):
        if any(t.startswith("代理") for t in tried):
            return (f"连接被拒绝（{reason}）。请求走的是代理，通常是代理软件没启动——"
                    f"请打开代理软件，或在「AI 大模型设置 → 网络代理」里选「直连」。已尝试：{tried_txt}")
        return (f"目标端口拒绝连接（{reason}）。请确认服务已启动、地址与端口正确"
                f"（{host}），以及防火墙/安全组是否放行。已尝试：{tried_txt}")
    low = reason.lower()
    if "timed out" in low or "超时" in reason:
        return f"连接超时（{reason}）。请检查网络与目标地址是否可达。已尝试：{tried_txt}"
    if "getaddrinfo" in low or "name or service not known" in low or "解析" in reason:
        return (f"域名解析失败（{host}）。请检查接口地址是否写错，或本机 DNS / hosts 是否正常。")
    if "certificate" in low or "ssl" in low:
        return f"HTTPS 证书校验失败（{reason}）。若为自建服务，请确认证书受信任。"
    return f"{reason}（已尝试：{tried_txt}）"


def request(req: urllib.request.Request, timeout: float = 60.0,
            proxy_mode: str = PROXY_AUTO) -> bytes:
    """发请求并返回响应体。

    HTTP 状态码错误按原样抛 ``urllib.error.HTTPError``（上层要读 4xx 细节），
    其余网络错误统一抛 :class:`NetError`，消息已经是能照着修的中文。
    """
    _set_note("")
    url = req.full_url
    mode = (proxy_mode or PROXY_AUTO).strip()
    host = _host_of(url)

    attempts: list[tuple[str | None, str]] = []
    if mode == PROXY_DIRECT or is_local_host(host):
        attempts.append((None, "直连"))
    elif mode == PROXY_AUTO:
        sys_proxy = _system_proxy(url)
        if sys_proxy:
            attempts.append((sys_proxy, f"代理 {sys_proxy}"))
            attempts.append((None, "直连"))
        else:
            attempts.append((None, "直连"))
    else:  # 自定义代理地址
        attempts.append((mode, f"代理 {mode}"))
        attempts.append((None, "直连"))

    tried: list[str] = []
    last_exc: BaseException | None = None
    for proxy, tag in attempts:
        tried.append(tag)
        try:
            data = _open(req, timeout, proxy)
            if tag == "直连" and len(attempts) > 1:
                _set_note(f"代理 {attempts[0][0]} 不可用，已自动改用直连（建议在设置里改成「直连」）。")
            return data
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            last_exc = exc
            # 代理挂了才值得再试直连；直连本身失败就没必要重试
            if proxy is None:
                break
            continue

    raise NetError(_human(url, last_exc or RuntimeError("未知错误"), tried)) from last_exc
