"""LocalSession 单元 / 集成测试（仅 Windows 有意义，cmd.exe 必需）。"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from myaishell.local_session import LocalSession, is_admin


def test_connect_and_run():
    s = LocalSession()
    info = s.connect()
    assert s.user, "connect 应填充当前用户"
    assert s.host, "connect 应填充主机名"
    assert info and "本机命令行" in info

    code, out, cwd = s.run("echo hello_myshell")
    assert code == 0, f"echo 应返回 0，实际 {code}: {out}"
    assert "hello_myshell" in out, f"输出应包含回声：{out!r}"
    assert cwd, "cwd 不应为空"


def test_cd_tracking():
    s = LocalSession()
    s.connect()
    import shutil
    d = tempfile.mkdtemp()
    try:
        target = d
        code, _out, cwd = s.run(f'cd /d "{target}"')
        assert code == 0, f"cd 失败：{code} 输出={_out!r}"
        assert os.path.normcase(cwd) == os.path.normcase(target), f"cwd 应为 {target}，实际 {cwd}"

        # cd 不带参数打印当前目录
        code2, out2, cwd2 = s.run("cd")
        assert code2 == 0
        assert os.path.normcase(cwd2) == os.path.normcase(target)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_env_marker_not_leaked():
    s = LocalSession()
    s.connect()
    _c, out, _w = s.run("echo no_marker_here")
    assert "__MYSHELL_CWD__" not in out, f"marker 不应泄漏到输出：{out!r}"


def test_listdir_and_files():
    s = LocalSession()
    s.connect()
    entries = s.listdir(s.cwd)
    assert isinstance(entries, list) and entries, "listdir 应返回非空列表"
    assert all(set(e.keys()) >= {"name", "path", "is_dir"} for e in entries)

    d = tempfile.mkdtemp()
    try:
        src = os.path.join(d, "a.txt")
        open(src, "w", encoding="utf-8").write("x")
        dst = os.path.join(d, "b.txt")
        s.upload(src, dst)
        assert os.path.exists(dst) and open(dst, encoding="utf-8").read() == "x"
        dst2 = os.path.join(d, "c.txt")
        s.download(dst, dst2)
        assert os.path.exists(dst2)
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)


def test_run_interactive_echo():
    s = LocalSession()
    s.connect()
    # 一条会立即结束的命令：用 auto_finish 模式，echo 后读到标记应快速返回
    code, out, cwd = s.run_interactive("echo inter_hello", auto_finish=True)
    assert "inter_hello" in out, f"交互输出应包含回声：{out!r}"
    assert s.interactive is False, "交互结束后 interactive 应复位"


def test_run_accepts_idle_timeout():
    """回归：UI 统一传 idle_timeout，本机命令不能再抛 TypeError。"""
    s = LocalSession()
    s.connect()
    code, out, cwd = s.run("echo idle_ok", idle_timeout=5.0)
    assert code == 0, f"带 idle_timeout 的 echo 应成功，实际 {code}: {out!r}"
    assert "idle_ok" in out, out


def test_cr_progress_frames_streamed_without_marker_leak():
    """\\r 进度帧要边产生边回传，cwd 标记不能漏进 UI。"""
    s = LocalSession()
    s.connect()
    d = tempfile.mkdtemp()
    try:
        script = os.path.join(d, "frames.py")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(
                "import sys, time\n"
                "for i in range(3):\n"
                "    sys.stdout.write('FRAME%d\\r' % i)\n"
                "    sys.stdout.flush()\n"
                "    time.sleep(0.03)\n"
            )
        chunks: list[str] = []
        code, out, _cwd = s.run(f'"{sys.executable}" "{script}"',
                                on_chunk=chunks.append, idle_timeout=2.0)
        assert code == 0, f"进度脚本应成功：{code} {out!r}"
        for i in range(3):
            assert f"FRAME{i}" in out, f"输出缺少第 {i} 帧：{out!r}"
            assert any(f"FRAME{i}" in c for c in chunks), f"第 {i} 帧没有实时回传：{chunks!r}"
        assert "__MYSHELL_CWD__" not in out, out
        assert all("__MYSHELL_CWD__" not in c for c in chunks), chunks
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)


def test_idle_timeout_kills_silent_command():
    """持续静默的命令按空闲超时终止，不能等到总时长上限。"""
    s = LocalSession()
    s.connect()
    started = time.monotonic()
    code, out, _cwd = s.run(
        f'"{sys.executable}" -c "import time; time.sleep(5)"',
        timeout=30.0, idle_timeout=0.3,
    )
    elapsed = time.monotonic() - started
    assert elapsed < 3.0, f"空闲超时应很快返回，实际耗时 {elapsed:.2f}s"
    assert code == -1, f"超时退出码应为 -1，实际 {code}"
    assert "超时" in out, out


if __name__ == "__main__":
    test_connect_and_run()
    test_cd_tracking()
    test_env_marker_not_leaked()
    test_listdir_and_files()
    test_run_interactive_echo()
    test_run_accepts_idle_timeout()
    test_cr_progress_frames_streamed_without_marker_leak()
    test_idle_timeout_kills_silent_command()
    print("ALL_LOCAL_SESSION_TESTS_PASSED  admin=%s" % is_admin())
