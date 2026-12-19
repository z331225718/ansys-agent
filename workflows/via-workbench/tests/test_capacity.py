"""临时工作台上的跨进程限额、原生启动前检查和失联恢复。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(HERE), *sys.path]):
    import capacity
    import fast_model as fast


COMPETE = """
import os, sys, capacity
from pathlib import Path
root, ident, key = sys.argv[1:]
print("ready", flush=True)
if sys.stdin.readline():
    active = capacity.acquire(Path(root), key, ident, "build")
    print(int(active), flush=True)
    os._exit(17)
"""


class CapacityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def configure(self, **policy):
        (self.root / "capacity.local.json").write_text(json.dumps(policy), encoding="utf-8")

    def test_windows_or_posix_competing_processes_and_recovery(self):
        self.configure(limits={"build": 1})
        children = {}
        for ident in ("a", "b"):
            key = "build-" + ident * 12
            proc = subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-c", COMPETE, str(self.root), ident, key],
                                    cwd=HERE, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            children[ident] = proc
            self.addCleanup(proc.communicate, timeout=10)
        for proc in children.values():
            self.assertEqual(proc.stdout.readline().strip(), b"ready")
        for proc in children.values():
            proc.stdin.write(b"go\n")
            proc.stdin.flush()
        results = [p.communicate(timeout=10)[0].strip() for p in children.values()]
        self.assertCountEqual(results, [b"0", b"1"])
        self.assertTrue(all(p.returncode == 17 for p in children.values()))
        info = capacity.snapshot(self.root)
        self.assertEqual(info["used"]["build"], 1)
        live, waiting = sorted(info["entries"], key=lambda row: row["state"])
        self.assertEqual((live["state"], waiting["state"]), ("active", "waiting"))
        self.assertIn("人工恢复", live["reason"])
        self.assertIn("人工恢复", waiting["reason"])
        self.assertFalse(capacity.acquire(self.root, waiting["key"], waiting["id"], "build"))
        with self.assertRaises(ValueError):
            capacity.recover_build(self.root, live["key"], live["id"])
        with self.assertRaises(ValueError):
            capacity.recover_build(self.root, live["key"], waiting["id"], confirmed_stopped=True)
        capacity.recover_build(self.root, live["key"], live["id"], confirmed_stopped=True)
        self.assertTrue(capacity.acquire(self.root, waiting["key"], waiting["id"], "build"))
        with self.assertRaisesRegex(ValueError, "进程"):
            capacity.recover_build(self.root, waiting["key"], waiting["id"], confirmed_stopped=True)

    def test_shared_costs_and_each_limit(self):
        for field, value, label in (("licenses", 1, "许可"), ("solve", 1, "求解并发"), ("build", 1, "建模并发")):
            with self.subTest(field=field):
                self.configure(limits={field: value})
                first = "build" if field == "build" else "solve"
                self.assertTrue(capacity.acquire(self.root, "first", "one", first))
                kind = "solve" if field == "solve" else "build"
                self.assertFalse(capacity.acquire(self.root, "second", "two", kind))
                info = capacity.snapshot(self.root)
                self.assertIn(label, info["entries"][-1]["reason"])
                expected = dict(solve=0, build=0, **capacity.demand(self.root, first))
                expected[first] = 1
                self.assertEqual(info["used"], expected)
                capacity.release(self.root, "first")
                self.assertTrue(capacity.acquire(self.root, "second", "two", kind))
                capacity.release(self.root, "second")

    def test_solve_declaration_does_not_block_interactive_build(self):
        self.configure(limits={"cores": 64, "memoryGB": 1381, "licenses": 2},
                       solve={"cores": 64, "memoryGB": 1381, "licenses": 1})
        self.assertTrue(capacity.acquire(self.root, "solve-a", "a", "solve"))
        self.assertTrue(capacity.acquire(self.root, "build-b", "b", "build"))
        info = capacity.snapshot(self.root)
        self.assertTrue(all(row["state"] == "active" for row in info["entries"]))
        self.assertEqual((info["used"]["solve"], info["used"]["build"], info["used"]["licenses"]), (1, 1, 2))
        self.assertEqual(info["used"]["cores"], 66)  # 申报合计仍如实展示
        self.assertEqual(info["used"]["memoryGB"], 1385)
        # 同类建模互斥、求解按全部在途申报核对的传统限制仍保持不变。
        self.assertFalse(capacity.acquire(self.root, "build-b2", "b2", "build"))
        self.assertFalse(capacity.acquire(self.root, "solve-a2", "a2", "solve"))

    def test_solve_waits_for_build_and_shared_license(self):
        self.configure(limits={"cores": 64, "memoryGB": 1381, "licenses": 2},
                       solve={"cores": 64, "memoryGB": 1381, "licenses": 1})
        self.assertTrue(capacity.acquire(self.root, "build-b", "b", "build"))
        self.assertFalse(capacity.acquire(self.root, "solve-a", "a", "solve"))
        waiting = next(row for row in capacity.snapshot(self.root)["entries"] if row["key"] == "solve-a")
        self.assertEqual(waiting["state"], "waiting")
        self.assertIn("CPU", waiting["reason"])
        self.assertIn("内存", waiting["reason"])
        capacity.release(self.root, "build-b")
        self.assertTrue(capacity.acquire(self.root, "solve-a", "a", "solve"))

        # 许可仍跨类共享，内存和 CPU 申报不阻挡建模不代表可超额申请独占许可。
        self.configure(limits={"cores": 64, "memoryGB": 1381, "licenses": 1},
                       solve={"cores": 64, "memoryGB": 1381, "licenses": 1})
        self.assertFalse(capacity.acquire(self.root, "build-b", "b", "build"))
        waiting = next(row for row in capacity.snapshot(self.root)["entries"] if row["key"] == "build-b")
        self.assertEqual(waiting["reason"], "等待许可 1/1")

    def test_policy_edits_apply_live_and_same_key_never_counted_twice(self):
        other = self.root / "other"
        other.mkdir()
        self.assertEqual(capacity.snapshot(other)["entries"], [])
        self.assertFalse(list(other.iterdir()))
        self.configure(limits={"licenses": 2}, solve={"licenses": 2})
        for _ in range(2):
            self.assertTrue(capacity.acquire(self.root, "solve-a", "a", "solve"))
        with self.assertRaises(ValueError):
            capacity.acquire(self.root, "solve-a", "b", "solve")
        with self.assertRaises(ValueError):
            capacity.acquire(self.root, "solve-a", "a", "build")
        # 在途期间可以改预算；下一次快照、reason 和新申请立即按新预算计算。
        self.configure(limits={"licenses": 4})
        self.assertEqual(capacity.demand(self.root, "solve")["licenses"], 1)
        self.assertEqual(capacity.snapshot(self.root)["limits"]["licenses"], 4)
        self.assertTrue(capacity.acquire(self.root, "build-b", "b", "build"))
        self.assertTrue(capacity.acquire(other, "build-b", "b", "build"))
        for key in ("solve-a", "build-b"):
            capacity.release(self.root, key)
        self.assertEqual(capacity.snapshot(self.root)["limits"]["licenses"], 4)
        self.assertEqual(capacity.demand(self.root, "solve")["licenses"], 1)

    def test_policy_can_be_edited_while_rows_active(self):
        self.configure(limits={"licenses": 1}, solve={"licenses": 1})
        self.assertTrue(capacity.acquire(self.root, "solve-a", "a", "solve"))
        with capacity.edit_policy(self.root):
            pass  # 不应再因存在占用或排队而拒绝进入写事务。
        self.configure(limits={"licenses": 2}, solve={"licenses": 1})
        self.assertTrue(capacity.acquire(self.root, "build-b", "b", "build"))
        self.assertEqual({row["key"] for row in capacity.snapshot(self.root)["entries"]},
                         {"solve-a", "build-b"})

    def test_invalid_policy_is_not_silently_accepted(self):
        for config in ({"license": 3}, {"limits": {"memoryGb": 10}}, {"build": {"cores": True}},
                       {"solve": {"licenses": 0}}, {"limits": {"cores": 1}}):
            self.configure(**config)
            with self.assertRaises(ValueError):
                capacity.acquire(self.root, "one", "a", "build")

    def simulate(self, native, *, pause=False):
        folder = self.root / "external-project" / "tasks" / "target"
        folder.mkdir(parents=True, exist_ok=True)
        state = dict(resourceRoot=str(self.root), revision=2, caseId="target", workspaceRevision=7, owner="",
                     task=dict(id="target", directory=str(folder), modelInputHash="input", mode="active"))

        def api(port, body=None):
            if body is None:
                return dict(state, revision=7, cases=[dict(id="target", revision=2)])
            self.assertEqual(body, dict(action="caseState", id="target"))
            return state

        def resume(_):
            rows = capacity.snapshot(self.root)["entries"]
            self.assertEqual(rows[-1]["state"], "waiting")
            self.assertIn("等待", fast.progress(folder))
            capacity.release(self.root, "occupant")
            state["workspaceRevision"] += 1
            if pause:
                state["revision"] += 1

        with patch.object(fast.sync, "call", api), \
                patch.object(fast, "plan", return_value=dict(available=True, reason="")), \
                patch.object(fast.time, "sleep", side_effect=resume), patch.object(fast, "build", native):
            fast.run(1, "target", 7, "input")

    def test_build_rechecks_revision_before_start_and_cancels_wait(self):
        self.configure(limits={"licenses": 1})
        for pause in (True, False):
            self.assertTrue(capacity.acquire(self.root, "occupant", "other", "solve"))

            def native(t, out, mark):
                self.assertFalse(pause)
                self.assertEqual(capacity.snapshot(self.root)["used"]["build"], 1)
                self.assertFalse((out.parents[3] / "capacity.sqlite3").exists())
                raise ValueError("替代建模失败")

            with self.assertRaisesRegex(RuntimeError, "版本已改变" if pause else "替代建模失败"):
                self.simulate(native, pause=pause)
            self.assertEqual(capacity.snapshot(self.root)["entries"], [])
        capacity.acquire(self.root, "occupant", "other", "solve")
        with patch.object(fast, "WAIT_SECONDS", 0), self.assertRaisesRegex(RuntimeError, "未启动"):
            self.simulate(lambda *args: self.fail("不应启动"))
        self.assertEqual([row["key"] for row in capacity.snapshot(self.root)["entries"]], ["occupant"])

    def test_unknown_desktop_preserves_lock_and_slot(self):
        def native(task, out, mark):
            self.lock = out.parent / "build.lock"
            capacity.note_desktop(self.root, "build-" + out.name, os.getpid())
            raise fast.DesktopUnconfirmed("失联")

        with self.assertRaisesRegex(fast.DesktopUnconfirmed, "失联"):
            self.simulate(native)
        self.assertTrue(self.lock.is_file())
        row, = capacity.snapshot(self.root)["entries"]
        batch, status = self.lock.read_text(encoding="utf-8").splitlines()
        self.assertEqual(row["key"], "build-" + batch)
        self.assertEqual(status, fast.INTERRUPTED)
        self.assertEqual(row["desktopPid"], os.getpid())
        with self.assertRaises(ValueError):
            capacity.acquire(self.root, "another", "target", "build")
