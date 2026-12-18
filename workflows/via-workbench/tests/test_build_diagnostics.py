"""诊断仅使用临时工作台与模拟 Windows 事件。"""
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(HERE), *sys.path]):
    import build_diagnostics as diag
    import capacity


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.root = self.base / "records"
        self.root.mkdir()
        self.ident = "a" * 14
        self.batch = "b" * 12
        self.task = dict(id=self.ident, projectPath=str(self.base / "project"), p="private")
        self.records = self.root / "workbench.json"
        self.records.write_text(json.dumps({"tasks": {self.ident: self.task}}))
        self.out = self.base / "project" / "tasks" / self.ident / "modeling" / self.batch
        self.out.mkdir(parents=True)
        events = patch.object(diag, "_events", return_value=[])
        self.addCleanup(events.stop)
        events.start()

    def test_desktop_profile_active_lock_other_tasks_filtered_and_no_write(self):
        service = self.base / "profiles/desktop/hfss-via-workbench-bundle/service.json"
        service.parent.mkdir(parents=True)
        service.write_text(json.dumps({"dataDir": str(self.root)}))
        (self.out.parent / "build.lock").write_text(self.batch + "\n启动 AEDT 2026.1", encoding="utf-8")
        (self.out / "failure.txt").write_text("private")
        (self.out.parent / ("c" * 12)).mkdir()
        key = "build-" + self.batch
        capacity.acquire(self.root, key, self.ident, "build")
        capacity.acquire(self.root, "build-" + "c" * 12, "d" * 14, "build")
        capacity.note_desktop(self.root, key, 42)
        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.base.rglob("*") if p.is_file()}
        before = snapshot()
        with patch.dict(os.environ, DSH_HOME=str(self.base)), patch.object(diag, "running", side_effect=[True, False]):
            result = diag.diagnose(None, self.ident)
        self.assertEqual(snapshot(), before)
        self.assertEqual(result["build"], dict(buildLock=True, lockedBatch=self.batch, batch=self.batch,
                                               step="启动 AEDT 2026.1", files=["failure.txt"]))
        self.assertEqual(result["capacity"], [dict(key=key, active=True, worker=dict(pid=os.getpid(), running=True),
                                                   desktop=dict(pid=42, running=False))])
        self.assertNotIn("private", str(result))
        self.assertNotIn(str(self.base), str(result))

    def test_legacy_task_without_lock_uses_latest_batch_filters_sensitive_state(self):
        self.records.write_text(json.dumps({"tasks": {self.ident: dict(id=self.ident)}}))
        out = self.root / "tasks" / self.ident / "modeling" / self.batch
        out.mkdir(parents=True)
        state = dict(step="private", workerPid=18, desktopPid=None, phase="failed", exitCode=-3, token="private")
        (out / "build-state.json").write_text(json.dumps(state))
        with patch.object(diag, "running", side_effect=ValueError("private")):
            result = diag.diagnose(self.root, self.ident)
        self.assertEqual(result["build"]["phase"], "failed")
        self.assertEqual(result["build"]["exitCode"], -3)
        self.assertIsNone(result["build"]["worker"]["running"])
        self.assertNotIn("private", str(result))
        self.assertEqual(result["capacity"], [])
        self.assertFalse((self.root / "capacity.sqlite3").exists())

    def test_no_creation_for_missing_record_and_invalid_id(self):
        missing = self.base / "absent"
        for root, ident in ((missing, self.ident), (self.root, "c" * 14), (self.root, "../private")):
            self.assertIn("error", diag.diagnose(root, ident))
        self.assertFalse(missing.exists())

    def test_events_only_return_sanitized_ansys_crash_metadata(self):
        xml = """<Event xmlns="urn:test"><System><TimeCreated SystemTime="2026-12-18T03:04:05Z"/></System>
        <EventData><Data Name="AppName">ansysedt.exe</Data><Data Name="ModuleName">lib.dll</Data>
        <Data Name="ProcessId">0xaa</Data><Data Name="ExceptionCode">c0000005</Data>
        <Data Name="AppPath">private</Data></EventData></Event>"""
        rows = diag._parse_events(("<Events>" + xml + xml.replace("ansysedt", "else") +
                                   xml.replace("lib.dll", "private/lib.dll") + "</Events>").encode("utf-16"))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0], dict(app="ansysedt.exe", module="lib.dll", pid="0xaa",
                                       utc="2026-12-18T03:04:05Z", exception="c0000005"))
        self.assertIsNone(rows[1]["module"])
        self.assertNotIn("private", str(rows))
