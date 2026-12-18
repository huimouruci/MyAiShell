"""验证「本次命令非高危操作全部允许执行」的自动放行逻辑。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QCoreApplication

# 保证非 GUI 的 QObject / QThread 能正常实例化
_app = QCoreApplication.instance() or QCoreApplication([])

from myaishell.ai_engine import AgentWorker, classify, is_read_only  # noqa: E402


class _Signal:
    def __init__(self):
        self.calls = []

    def emit(self, *args, **kwargs):
        self.calls.append(args)


class _FakeBridge:
    def __init__(self):
        self.status = _Signal()
        self.message = _Signal()
        self.output = _Signal()
        self.failed = _Signal()


class _FakeSession:
    def __init__(self):
        self.cwd = "C:\\"
        self.run_calls = []

    def run(self, cmd, timeout=None, on_chunk=None):
        self.run_calls.append(cmd)
        return 0, f"output of {cmd}", self.cwd


class TestAutoApprove(unittest.TestCase):
    def _make(self):
        w = AgentWorker(_FakeSession(), None, "test goal", _FakeBridge())
        return w, w.session, w.bridge

    def test_auto_approve_skips_dialog_for_safe_whitelisted(self):
        w, session, _ = self._make()
        w._auto_approve = True
        called = []
        w._ask_approval = lambda cmds, reason: (called.append(cmds) or True)
        status, codes = w._run_batch(["mkdir -p /data/x"])
        self.assertEqual(called, [], "安全白名单内命令开启自动执行后不应弹确认框")
        self.assertEqual(session.run_calls, ["mkdir -p /data/x"])
        self.assertEqual(status, "ok")

    def test_auto_approve_skips_non_dangerous_modification(self):
        w, session, _ = self._make()
        w._auto_approve = True
        called = []
        w._ask_approval = lambda cmds, reason: (called.append(cmds) or True)
        # 勾选后「非高危」按承诺覆盖所有非高危命令，包括 pip install / sed -i
        status, codes = w._run_batch(["python -m pip install requests"])
        self.assertEqual(called, [], "勾选后非高危命令不应再弹确认框")
        self.assertEqual(session.run_calls, ["python -m pip install requests"])

    def test_no_auto_approve_still_asks(self):
        w, session, _ = self._make()
        w._auto_approve = False
        called = []
        w._ask_approval = lambda cmds, reason: (called.append(cmds) or True)
        status, codes = w._run_batch(["python -m pip install requests"])
        self.assertEqual(len(called), 1, "未开启自动执行时仍应弹确认框")
        self.assertEqual(session.run_calls, ["python -m pip install requests"])

    def test_auto_approve_does_not_skip_dangerous(self):
        w, session, _ = self._make()
        w._auto_approve = True
        called = []
        w._ask_approval = lambda cmds, reason: (called.append(cmds) or True)
        # 高危命令：即便开启自动执行仍应弹框确认
        status, codes = w._run_batch(["rm -rf /"])
        self.assertEqual(len(called), 1, "高危命令仍须弹确认框")
        self.assertEqual(session.run_calls, ["rm -rf /"])

    def test_batch_with_dangerous_still_asks(self):
        w, session, _ = self._make()
        w._auto_approve = True
        called = []
        w._ask_approval = lambda cmds, reason: (called.append(cmds) or True)
        w._run_batch(["mkdir -p /data/x", "rm -rf /data"])
        self.assertEqual(len(called), 1, "一批里只要有一条高危，整批仍须确认")

    def test_pstree_inspection_is_read_only(self):
        # 用户截图里的三条进程探查命令，不应被判为「存在写入/重定向等副作用」
        for cmd in (
            "pstree -sp 2010468 2>/dev/null | head -5",
            "ps -o pid,ppid,user,cmd -p 3813413 2>/dev/null",
            "cat /proc/3813413/cmdline 2>/dev/null | tr '\\0' ' ' | head -1",
        ):
            self.assertTrue(is_read_only(cmd), cmd)
            self.assertEqual(classify(cmd), (False, "查询类命令"), cmd)


if __name__ == "__main__":
    unittest.main()
