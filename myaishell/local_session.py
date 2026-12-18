"""本机命令行会话：在运行 MyAIShell 的本机上直接执行命令。

设计要点
--------
* 不依赖网络 / SSH：命令通过 ``cmd.exe`` 本地执行，输出按 UTF-8 回收，中文不乱码。
* 权限跟随本进程：若 MyAIShell 以管理员身份运行（右键「以管理员身份运行」，或经
  「工具 → 本机命令行窗口」的 UAC 重开），这里执行的命令就是管理员权限；否则是
  当前登录用户的普通权限。这点和连接远程服务器不同，没有单独的提权通道。
* 与 SSH/Windows 会话保持同一套接口（``run`` / ``run_with_password`` /
  ``run_interactive`` / 文件操作方法），所以「命令行 + 自然语言 + 文件」三个面板
  能像连接其它服务器一样直接复用。
* 当前工作目录（``cwd``）在多条命令之间保持，``cd`` 会真正改变它。
"""
from __future__ import annotations

import codecs
import ctypes
import ntpath
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
import threading
import time

# MyAIShell 是 GUI 进程（无控制台）。在此进程里启动 cmd.exe / python 这类控制台子进程时，
# 即便把 stdout/stderr/stdin 重定向到管道，Windows 仍会为子进程分配一个可见控制台窗口
# （所以截图上会闪出一个空黑框）。加上 CREATE_NO_WINDOW 可彻底禁止分配控制台窗口，
# 输出仍按管道正常回收，不影响任何功能。
_NO_WINDOW_FLAG = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _kill_tree(proc: subprocess.Popen) -> None:
    """终止 `cmd.exe /c` 及其启动的子进程。

    只 kill 顶层 cmd.exe 时，bat 里正在跑的 python / curl 还活着并持有 stdout 管道，
    读线程会一直等到它自然退出；空闲超时看起来就像「等了 3 秒才返回」。
    """
    try:
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW_FLAG, timeout=3,
        )
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def is_admin() -> bool:
    """当前进程是否拥有管理员令牌（UAC 提权后的进程为 True）。"""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


class LocalSession:
    """一个「本机」命令行会话。"""

    system = "local"
    remote_style = "windows"      # 路径用 Windows 风格（反斜杠）
    supports_dir = True

    # cwd 标记由 _run_script 追加在每条命令末尾，只在内部解析，不回显到终端。
    # 用正则一次性剥掉完整标记；跨 chunk 的半截标记由 _collect 缓存后再判断。
    _CWD_MARKER = "__MYSHELL_CWD__"
    _CWD_MARKER_RE = re.compile(r"__MYSHELL_CWD__[^\r\n]*__(?:\r?\n)?")

    def __init__(self) -> None:
        self.user = ""
        self.username = ""
        self.host = "localhost"
        self.password = ""
        self.cwd = os.path.expanduser("~") or "C:\\"
        self.env_info = ""
        self.host_note = ""
        self.host_source = "local"
        self.connect_seconds = 0.0
        self._busy = False
        self._interactive = False
        self._inter_proc = None

    # ------------------------------------------------------------------ 连接
    def connect(self) -> str:
        """本机不需要握手，直接采集环境信息。返回一句可展示的说明。"""
        import getpass
        import platform
        import socket

        self.user = getpass.getuser()
        self.username = self.user
        self.host = os.environ.get("COMPUTERNAME") or socket.gethostname()
        self.cwd = self.home_dir() or "C:\\"
        try:
            rel = platform.release()
        except Exception:  # noqa: BLE001
            rel = ""
        self.env_info = f"Windows {rel}\n{self.host}"
        note = "管理员权限" if is_admin() else (
            "普通权限（如需管理员请右击本程序选「以管理员身份运行」，"
            "或重新点「工具 → 本机命令行窗口」以管理员身份打开）"
        )
        return f"本机命令行 · 用户 {self.user} · {note}"

    @property
    def alive(self) -> bool:
        return True

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def interactive(self) -> bool:
        return self._interactive

    def home_dir(self) -> str:
        return os.path.expanduser("~")

    def normalize(self, path: str) -> str:
        return ntpath.normpath(path or self.cwd)

    # ---------------------------------------------------------- 单条命令执行
    def run(self, cmd: str, timeout: float | None = 60.0, on_chunk=None,
            idle_timeout: float | None = None) -> tuple[int, str, str]:
        """执行一条命令，返回 ``(退出码, 输出, 执行后的 cwd)``。

        普通命令走这条路（手动输入、自然语言代理、批量执行都用它）。``cd`` 也走这里，
        新的工作目录由末尾的 ``%CD%`` 标记回传，自动跟踪。

        ``timeout=None`` 表示不设总时长：命令一直跑到自然退出或用户点「停止」
        （``finish_interactive`` / 界面停按钮）才结束。UI 的手动命令就传 None。
        ``idle_timeout`` 与 SSH 会话同义，UI 已不再启用「无输出自动中断」。
        """
        self._busy = True
        try:
            return self._run_script(cmd, timeout, on_chunk, idle_timeout)
        finally:
            self._busy = False

    def _run_script(self, cmd: str, timeout: float | None, on_chunk,
                    idle_timeout: float | None = None) -> tuple[int, str, str]:
        cwd = self.cwd or os.getcwd()
        # 写临时 .bat 执行：用文件而非 `cmd /c "脚本"`，规避 subprocess 对含引号脚本的
        # 二次转义（会把 `cd /d "路径"` 里的引号变成 `\"`，cmd 解析出错）。
        # 注意不能用 UTF-8 BOM：BOM 会让首行 @echo off 被当成乱码命令；这里用无 BOM 的
        # UTF-8，并在第二行 chcp 65001 切到 UTF-8，后续行（含中文路径 / 命令）即可正确解码。
        # 用户私有目录 + 随机文件名 + 独占创建：避免同机其它进程预判路径抢占/替换脚本
        from .config_store import appdata_dir
        try:
            script_dir = appdata_dir() / "tmp"
            script_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            script_dir = Path(tempfile.gettempdir()) / f"myshell_{os.getpid()}"
            script_dir.mkdir(parents=True, exist_ok=True)
        fd, bat = tempfile.mkstemp(prefix="cmd_", suffix=".bat", dir=str(script_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("@echo off\r\n")
                fh.write("chcp 65001 >nul\r\n")
                fh.write(f'cd /d "{cwd}"\r\n')
                fh.write(cmd + "\r\n")
                fh.write("echo __MYSHELL_CWD__%CD%__\r\n")
            # 用二进制管道 + 增量解码：PowerShell / wget / curl 的进度帧靠 \r 原地刷新，
            # 文本模式的 for line in stdout 会一直等到 \n 才吐出，导致进度卡住不显示，
            # 也会让「连续 N 秒无字节」的空闲判定误杀正在下载的命令。
            proc = subprocess.Popen(
                ["cmd.exe", "/c", bat],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                cwd=cwd, creationflags=_NO_WINDOW_FLAG,
            )
            out, new_cwd, timed_out = self._collect(proc, on_chunk, timeout, idle_timeout)
            code = -1 if timed_out else (proc.returncode if proc.returncode is not None else -1)
            # 本机管理员命令行同样要可追溯（F-19），详情统一经 redact 脱敏
            try:
                from . import oplog, syslog
                oplog.write("local", "本机命令", "执行命令",
                            f"cwd={cwd} cmd={cmd[:500]}", f"exit={code}")
                syslog.info("local", "本机命令完成", f"exit={code} cwd={cwd}")
            except Exception:
                pass
            return code, out, new_cwd
        finally:
            try:
                os.remove(bat)
            except OSError:
                pass

    MAX_OUTPUT_BYTES = 20 * 1024 * 1024   # 单条命令输出上限 20 MB

    def _collect(self, proc, on_chunk, timeout: float | None,
                 idle_timeout: float | None = None) -> tuple[str, str, bool]:
        """回收本机命令输出，返回 ``(输出, 新 cwd, 是否超时)``。

        与 SSH 的 ``_collect`` 保持同一套语义：

        * 有字节持续到来就刷新宽限期，``\\r`` 进度帧也算数据，长下载不误杀；
        * 只有连续 ``idle_timeout`` 秒没有任何字节、或总时长 ``timeout`` 到了才 kill；
        * cwd 标记完整匹配后从显示流里剥掉，跨 chunk 的半截标记先缓存再判断，不泄漏；
        * 二进制管道 ``read1`` + 增量 UTF-8 解码，``\\r`` 帧一到来就交给 UI，中文不乱码。
        """
        out_parts: list[str] = []
        raw_parts: list[str] = []          # 含 cwd 标记的原始文本，仅用于解析目录
        done = threading.Event()
        total = [0]
        truncated = [False]
        last_data = [time.monotonic()]
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        carry = ""                         # 可能是半个 cwd 标记的尾巴，暂不回显

        def append_visible(text: str) -> None:
            nonlocal carry
            data = carry + text
            data = self._CWD_MARKER_RE.sub("", data)
            # 尾部出现未闭合的 cwd 标记时，整段留到下一块再决定，绝不让标记漏进终端
            idx = data.rfind(self._CWD_MARKER)
            if idx >= 0 and "__" not in data[idx + len(self._CWD_MARKER):]:
                carry, safe = data[idx:], data[:idx]
            else:
                carry, safe = "", data
            if not safe:
                return
            total[0] += len(safe.encode("utf-8", errors="replace"))
            if total[0] > self.MAX_OUTPUT_BYTES:
                if not truncated[0]:
                    truncated[0] = True
                    notice = "\n[输出超过 20 MB，已截断；后续输出不再显示]\n"
                    out_parts.append(notice)
                    self._emit(on_chunk, notice)
                return
            out_parts.append(safe)
            self._emit(on_chunk, safe)

        def reader() -> None:
            nonlocal carry
            try:
                read1 = getattr(proc.stdout, "read1", proc.stdout.read)
                while True:
                    data = read1(65536)
                    if not data:
                        break
                    last_data[0] = time.monotonic()
                    text = decoder.decode(data)
                    raw_parts.append(text)
                    append_visible(text)
                tail = decoder.decode(b"", final=True)
                if tail:
                    raw_parts.append(tail)
                    append_visible(tail)
                if carry:
                    safe = self._CWD_MARKER_RE.sub("", carry)
                    if safe:
                        out_parts.append(safe)
                        self._emit(on_chunk, safe)
                    carry = ""
            except Exception:  # noqa: BLE001
                pass
            finally:
                done.set()

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        timed_out = False
        # timeout=None 表示不设总时长：一直等到进程自然退出；只有用户点「停止」
        # 杀掉进程（proc.poll() 非 None）才结束循环，绝不自动 kill。
        deadline = None if timeout is None else time.monotonic() + timeout
        while proc.poll() is None:
            now = time.monotonic()
            if ((deadline is not None and now >= deadline) or
                    (idle_timeout is not None and now - last_data[0] >= idle_timeout)):
                timed_out = True
                _kill_tree(proc)
                break
            time.sleep(0.05)
        done.wait(timeout=3)
        full = "".join(out_parts)
        raw = "".join(raw_parts)
        new_cwd = self.cwd
        # 取最后一个 cwd 标记（命令里若本身回显了同样的行，也能正确命中末尾那个）
        matches = re.findall(r"__MYSHELL_CWD__([^\r\n]*?)__", raw)
        if matches:
            cwd = (matches[-1] or "").strip()
            if cwd:
                new_cwd = cwd
        if timed_out:
            full += "[命令执行超时，已被强制终止]\n"
        self.cwd = new_cwd
        return full, new_cwd, timed_out

    def run_with_password(self, cmd: str, ask_password, timeout: float | None = 180.0,
                          on_chunk=None, idle_timeout: float | None = None):
        """本机会话无需密码，直接执行。"""
        return self.run(cmd, timeout, on_chunk, idle_timeout)

    # ---------------------------------------------------------- 交互式执行
    def run_interactive(self, cmd: str, timeout: float | None = 1800.0, on_chunk=None,
                         auto_finish: bool = False) -> tuple[int, str, str]:
        """交互式命令（python / mysql / 自定义脚本等）。

        起一个常驻 ``cmd.exe``，把命令送进去，持续把输出回传。
        - ``auto_finish=False``（默认，契合 UI 里的 python/mysql/top/vi 等 REPL 类程序）：
          进程一直挂着等用户输入，直到在程序里退出、或点「结束交互」按钮
          （``finish_interactive`` 杀掉进程）。
        - ``auto_finish=True``（一次性命令想自动收尾时用）：在命令后追加一条唯一标记行，
          读到该标记即视为命令执行完毕、自动杀掉 cmd 并返回。

        注：cmd.exe 在管道（stdout 不是控制台）下输出的提示符不一定带换行，
        用「提示符正则」判定命令是否结束很不可靠，因此自动收尾改用「唯一标记行」检测。
        """
        self._busy = True
        self._interactive = True
        self._inter_prompt_ev = threading.Event()
        # 每次调用生成唯一标记，避免与真实输出或其它会话碰撞
        marker = "__MYSHELL_INTER_DONE_%d__" % id(self)
        try:
            proc = subprocess.Popen(
                ["cmd.exe"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", cwd=self.cwd, bufsize=1,
                creationflags=_NO_WINDOW_FLAG,
            )
            self._inter_proc = proc
            out: list[str] = []
            done = threading.Event()
            cmd_sent = threading.Event()

            def reader() -> None:
                try:
                    for line in proc.stdout:
                        out.append(line)
                        # 命令发出后才认标记（启动时的初始输出不算），读到即视为执行完毕
                        if auto_finish and cmd_sent.is_set() and marker in line:
                            self._inter_prompt_ev.set()
                            break
                        # 标记行不回显，避免污染输出
                        self._emit(on_chunk, line)
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    done.set()

            t = threading.Thread(target=reader, daemon=True)
            t.start()
            try:
                proc.stdin.write("chcp 65001 >nul\n")
                proc.stdin.flush()
            except Exception:  # noqa: BLE001
                pass
            try:
                proc.stdin.write((cmd or "") + "\n")
                proc.stdin.flush()
            except Exception:  # noqa: BLE001
                pass
            cmd_sent.set()
            if auto_finish:
                # 追加一条必有换行的标记行，让 reader 一定能读到「命令已结束」信号
                try:
                    proc.stdin.write("echo " + marker + "\n")
                    proc.stdin.flush()
                except Exception:  # noqa: BLE001
                    pass

            # 等：标记出现 / 用户点「结束交互」/ 超时（都会置位 _inter_prompt_ev 或让 wait 返回）
            self._inter_prompt_ev.wait(timeout=timeout)
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            done.wait(timeout=3)
            full = "".join(out)
            # 自动收尾模式下，把注入的标记行从回显里剥掉，避免污染输出
            if auto_finish and marker in full:
                full = "\n".join(l for l in full.split("\n") if marker not in l)
            return (0 if (proc.returncode in (0, None)) else (proc.returncode or -1)), full, self.cwd
        finally:
            self._busy = False
            self._interactive = False
            self._inter_proc = None

    def send_input(self, line: str) -> None:
        """交互模式：发送一整行（自动补换行）。"""
        proc = self._inter_proc
        if proc is not None and proc.poll() is None and proc.stdin is not None:
            try:
                proc.stdin.write(str(line) + "\n")
                proc.stdin.flush()
            except Exception:  # noqa: BLE001
                pass

    def send_keys(self, data: str) -> None:
        """交互模式：发送原始按键数据。"""
        proc = self._inter_proc
        if proc is not None and proc.poll() is None and proc.stdin is not None:
            try:
                proc.stdin.write(str(data))
                proc.stdin.flush()
            except Exception:  # noqa: BLE001
                pass

    def finish_interactive(self) -> None:
        """结束交互：让等待中的 run_interactive 解除阻塞并杀掉后台 cmd 进程。"""
        ev = getattr(self, "_inter_prompt_ev", None)
        if ev is not None:
            ev.set()
        proc = self._inter_proc
        if proc is not None and proc.poll() is None:
            _kill_tree(proc)

    def resize_term(self, cols: int, rows: int) -> None:
        """本机没有 PTY，尺寸忽略。"""
        return None

    def close(self) -> None:
        proc = self._inter_proc
        if proc is not None and proc.poll() is None:
            _kill_tree(proc)
        self._inter_proc = None

    # ---------------------------------------------------------- 路径工具
    def join(self, base: str, *names: str) -> str:
        return ntpath.join(base, *names)

    def dirname(self, path: str) -> str:
        return ntpath.dirname(path)

    def basename(self, path: str) -> str:
        return ntpath.basename(path)

    # ---------------------------------------------------------- 文件浏览
    def listdir(self, path: str) -> list[dict]:
        target = path or self.cwd or "."
        if target in (".", "~"):
            target = self.cwd
        try:
            entries = list(os.scandir(target))
        except OSError as exc:
            raise OSError(f"无法读取目录 {target}：{exc}") from exc
        out: list[dict] = []
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            out.append({
                "name": e.name,
                "path": e.path,
                "is_dir": is_dir,
                "is_link": False,
                "size": 0 if is_dir else st.st_size,
                "mtime": st.st_mtime * 1000,
                "perm": "drwxr-xr-x" if is_dir else "-rw-r--r--",
            })
        out.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
        return out

    def mkdir(self, path: str) -> None:
        os.makedirs(path, exist_ok=False)

    def rename(self, old: str, new: str) -> None:
        os.rename(old, new)

    def remove(self, path: str, is_dir: bool) -> None:
        if is_dir:
            shutil.rmtree(path)
        else:
            os.remove(path)

    def read_text(self, path: str, limit: int = 200000) -> str:
        with open(path, "rb") as fh:
            return fh.read(limit).decode("utf-8", "replace")

    # ---------------------------------------------------------- 传输
    def upload(self, local: str, remote: str, progress=None) -> None:
        self._copy(local, remote, progress)

    def download(self, remote: str, local: str, progress=None) -> None:
        self._copy(remote, local, progress)

    def _copy(self, src: str, dst: str, progress=None) -> None:
        if os.path.isdir(src):
            self._copy_tree(src, dst, progress)
        else:
            self._copy_file(src, dst, progress)

    @staticmethod
    def _copy_file(src: str, dst: str, progress=None) -> None:
        total = 0
        try:
            total = os.path.getsize(src)
        except OSError:
            total = 0
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        done = 0
        with open(src, "rb") as fi, open(dst, "wb") as fo:
            while True:
                chunk = fi.read(1024 * 1024)
                if not chunk:
                    break
                fo.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total or done)
        if progress:
            progress(done, total or done)

    def _copy_tree(self, src_dir: str, dst_dir: str, progress=None) -> None:
        os.makedirs(dst_dir, exist_ok=True)
        files: list[str] = []
        for root, _d, names in os.walk(src_dir):
            for n in names:
                files.append(os.path.join(root, n))
        total = len(files)
        for idx, s in enumerate(files, 1):
            d = os.path.join(dst_dir, os.path.relpath(s, src_dir))
            self._copy_file(s, d)
            if progress:
                progress(idx, total)

    # ---------------------------------------------------------- 内部工具
    @staticmethod
    def _emit(on_chunk, text: str) -> None:
        if on_chunk and text:
            try:
                on_chunk(text)
            except Exception:  # noqa: BLE001
                pass
