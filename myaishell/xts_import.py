"""从 Xshell 导出的会话备份（.xts / .xsh）导入服务器配置。

Xshell 的「导出会话」生成的是 ZIP 包（扩展名 .xts），内部结构为::

    Xshell/<分组>/<会话名>.xsh
    Xmanager/  Xstart/ ...

每个 .xsh 是 UTF-16LE（带 BOM）的 INI 文本，关键字段：

    [CONNECTION]                 Host / Port / Protocol
    [CONNECTION:AUTHENTICATION]  UserName / Password（Xshell 自己的密文，不可还原）

导入策略：
- 会话名取文件名（去掉 .xsh），分组取 ZIP 内的一级目录；
- 只保留有 Host 的会话；协议 SSH 映射为 linux，其他终端协议也导入为 linux
  并在备注里标注原协议，避免漏掉交换机/Telnet 这类设备；
- 密码密文不能还原，一律留空，首次登录时由用户输入并自动写回；
- 按 (host, port, username) 去重：包内重复只留一条，已存在的服务器不覆盖。

本模块不依赖 Qt，便于单元测试。
"""
from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_GROUP = "默认"


@dataclass
class XtsImportResult:
    """一次解析的结果。"""

    servers: list[dict] = field(default_factory=list)   # 可导入记录（已完成包内去重）
    total_sessions: int = 0                             # 包内 .xsh 会话总数
    skipped_duplicate: int = 0                          # 包内重复的会话数
    skipped_invalid: int = 0                            # 无 Host / 无法解析的会话数
    protocols: dict[str, int] = field(default_factory=dict)
    groups: list[str] = field(default_factory=list)
    password_encrypted: bool = False                    # 是否遇到过加密密码

    @property
    def importable(self) -> int:
        return len(self.servers)


def is_xts_file(path: str | Path) -> bool:
    return Path(path).suffix.lower() in (".xts", ".xsh")


def _restore_name(name: str, flag_bits: int) -> str:
    """ZIP 里的中文名常是 GBK 字节被按 cp437 解出来的乱码，尽量还原。"""
    if flag_bits & 0x800:          # 标准 UTF-8 文件名，zipfile 已正确解码
        return name
    try:
        return name.encode("cp437").decode("gbk")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def _read_text(data: bytes) -> str:
    """xsh 是 UTF-16LE BOM 文本；兼容 UTF-8 / GBK 的手写变体。"""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for enc in ("utf-8-sig", "gbk", "utf-16-le"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _parse_xsh(data: bytes) -> tuple[dict[str, str], bool]:
    """解析单个 .xsh，返回（大写键的字段表, 是否含加密密码）。"""
    text = _read_text(data)
    fields: dict[str, str] = {}
    section = ""
    encrypted = False
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().upper()
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().upper()
        value = value.strip()
        if section == "CONNECTION" and key in ("HOST", "PORT", "PROTOCOL"):
            fields[key] = value
        elif section == "CONNECTION:AUTHENTICATION" and key in ("USERNAME", "PASSWORD"):
            fields[key] = value
            if key == "PASSWORD" and value:
                encrypted = True
    return fields, encrypted


def _as_port(value: str, protocol: str) -> int:
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        port = 23 if protocol.upper() == "TELNET" else 22
    return port if 1 <= port <= 65535 else (23 if protocol.upper() == "TELNET" else 22)


def _dedup_key(rec: dict) -> tuple[str, int, str]:
    return (rec["host"].strip().lower(), int(rec["port"]), rec["username"].strip().lower())


def parse_xts(path: str | Path) -> XtsImportResult:
    """解析 .xts 备份包或单个 .xsh 文件。文件不存在/不是合法包时抛异常。"""
    path = Path(path)
    result = XtsImportResult()
    if not path.is_file():
        raise FileNotFoundError(f"找不到文件：{path}")

    max_single = 10 * 1024 * 1024      # 单个会话文件 10 MB
    max_total = 50 * 1024 * 1024       # 整包解压总量 50 MB
    max_entries = 10000               # 条目数上限
    if path.suffix.lower() == ".xsh":
        if path.stat().st_size > max_single:
            raise ValueError("会话文件超过 10 MB，已拒绝解析（防止内存耗尽）")
        items = [("", 0, path.name, path.read_bytes())]
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            infos = [i for i in zf.infolist()
                     if not i.is_dir() and i.filename.lower().endswith(".xsh")]
            if len(infos) > max_entries:
                raise ValueError(f"会话条目超过 {max_entries} 个，已拒绝解析")
            if sum(i.file_size for i in infos) > max_total:
                raise ValueError("解压后总量超过 50 MB，已拒绝解析（疑似压缩炸弹）")
            items = []
            for info in infos:
                if info.file_size > max_single:
                    continue           # 跳过异常大的单个条目
                name = _restore_name(info.filename, info.flag_bits)
                items.append((name, info.flag_bits, name, zf.read(info)))
    else:
        raise ValueError("不是 Xshell 会话备份（.xts 应为 ZIP 包，或选择单个 .xsh 会话）")

    seen: set[tuple[str, int, str]] = set()
    for zip_name, flag_bits, display_name, raw in items:
        result.total_sessions += 1
        fields, encrypted = _parse_xsh(raw)
        if encrypted:
            result.password_encrypted = True

        host = fields.get("HOST", "").strip()
        if not host:
            result.skipped_invalid += 1
            continue
        protocol = fields.get("PROTOCOL", "SSH").strip() or "SSH"
        port = _as_port(fields.get("PORT", ""), protocol)
        username = fields.get("USERNAME", "").strip() or "root"

        # 名称 / 分组：优先用 ZIP 路径，单文件时回落到文件名
        parts = [p for p in zip_name.replace("\\", "/").split("/") if p]
        if len(parts) >= 2 and parts[0].lower() == "xshell":
            group = _restore_name(parts[1], flag_bits) if len(parts) > 2 else DEFAULT_GROUP
            base = parts[-1]
        else:
            group = DEFAULT_GROUP
            base = parts[-1] if parts else display_name
        name = base[:-4] if base.lower().endswith(".xsh") else base
        name = name.strip() or host

        rec = {
            "name": name,
            "system": "linux",
            "group": group or DEFAULT_GROUP,
            "host": host,
            "port": port,
            "username": username,
            "password": "",          # Xshell 密码是密文，不能还原
            "remember": True,
            "note": "" if protocol.upper() == "SSH" else f"Xshell 协议: {protocol}",
        }
        key = _dedup_key(rec)
        if key in seen:
            result.skipped_duplicate += 1
            continue
        seen.add(key)
        result.servers.append(rec)
        result.protocols[protocol] = result.protocols.get(protocol, 0) + 1
        if group not in result.groups:
            result.groups.append(group)
    return result


def count_new(store, servers: list[dict]) -> int:
    """预览会新增多少台（不含已有服务器），用于导入前的确认提示。"""
    existing = {_dedup_key(s) for s in store.servers()}
    return sum(1 for rec in servers if _dedup_key(rec) not in existing)


def merge_into(store, servers: list[dict]) -> tuple[int, int]:
    """把解析结果合并进 ConfigStore，返回（新增数, 已存在跳过数）。

    不覆盖已有服务器：同一台机器可能已被手工填过正确密码/端口。
    """
    existing = {_dedup_key(s) for s in store.servers()}
    added = skipped = 0
    for rec in servers:
        key = _dedup_key(rec)
        if key in existing:
            skipped += 1
            continue
        existing.add(key)
        store.upsert(dict(rec))
        added += 1
    return added, skipped
