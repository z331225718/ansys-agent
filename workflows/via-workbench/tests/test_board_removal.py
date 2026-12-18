"""在临时库验证项目级删除。所有源板和工程均为合成占位文件。"""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import capacity
    import workflow


class RemovalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.wb = workflow.Workbench(self.base / "records")
        db = self.wb.read()
        self.files = []
        for key, project in (("a", "主板"), ("b", "主板"), ("c", "主板 2")):
            path = self.wb.root / "boards" / key / "source.brd"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"fixture")
            self.files.append(path)
            db["boards"][key] = dict(id=key, name="同名", project=project, status="ready",
                                     filename="old.brd", sha256="abc", source=str(path))
        for key, board in (("one", "a"), ("two", "b"), ("independent", None), ("other", "c")):
            t = workflow.create(dict(name="同名", refdes="U1", interface="BGA", p="TX_P", n="TX_N"))
            t.update(id=key, boardId=board, project="主板 2" if board == "c" else "主板")
            db["tasks"][key] = t
            path = self.wb.root / "tasks" / key / "modeling" / "demo.aedt"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"fixture")
            self.files.append(path)
        db.update(current="one", boardId="a", revision=42)
        self.wb.write(db)
        self.board = dict(action="deleteBoard", revision=42, confirmDelete=True, project="主板",
                          boardId="a", boardIds=["a"], taskIds=["one"])
        self.group = dict(action="deleteProject", revision=42, confirmDelete=True, project="主板",
                          boardIds=["b", "a"], taskIds=["one", "two", "independent"])

    def unchanged(self, request, match="."):
        before = self.wb.file.read_bytes()
        with self.assertRaisesRegex(ValueError, match):
            self.wb.act(request)
        self.assertEqual(self.wb.file.read_bytes(), before)

    def test_board_only_affects_its_targets_and_clears_selection(self):
        old = self.wb.read()
        result = self.wb.act(self.board)
        self.assertIsNone(result["board"])
        self.assertIsNone(result["task"])
        db = workflow.Workbench(self.wb.root).read()
        self.assertEqual(db["revision"], 43)
        self.assertEqual(set(db["boards"]), {"b", "c"})
        self.assertEqual(set(db["tasks"]), {"two", "independent", "other"})
        self.assertNotIn("one", db["caseVersions"])
        for key in db["tasks"]:
            self.assertEqual(old["caseVersions"][key], db["caseVersions"][key])
        self.assertTrue(all(p.read_bytes() == b"fixture" for p in self.files))

    def test_project_keeps_unrelated_selection_and_closed_queue_history(self):
        db = self.wb.read()
        db.update(current="other", boardId="c",
                  queueJobs={"done": dict(id="one", closed=True)}, queueReceipts={"receipt": dict(caseId="one")})
        self.wb.write(db)
        state = self.wb.act(self.group)
        self.assertEqual(state["task"]["id"], "other")
        self.assertEqual(state["board"]["id"], "c")
        db = self.wb.read()
        self.assertEqual(set(db["boards"]), {"c"})
        self.assertEqual(set(db["tasks"]), {"other"})
        self.assertIn("done", db["queueJobs"])
        self.assertIn("receipt", db["queueReceipts"])
        self.assertTrue(all(p.read_bytes() == b"fixture" for p in self.files))

    def test_batch_checks_confirmation_scope_and_revision(self):
        for more in (dict(confirmDelete=1), dict(confirmDelete=False), dict(removeFiles=True),
                     dict(taskIds=["one", "two"]), dict(taskIds=["one", "two", "two"]),
                     dict(boardIds=["a", "c"]), dict(boardIds=[{}, "a"]), dict(project="主板 2"),
                     dict(revision=1), dict(revision=True), dict(project="")):
            with self.subTest(more=more):
                self.unchanged(dict(self.group, **more))
        self.unchanged(dict(self.board, boardId="c"))
        self.unchanged(dict(self.board, boardIds=[], taskIds=[]))
        self.unchanged(dict(self.board, caseId="one", revision=1))
        self.wb.act(dict(action="boardHome", revision=42))
        self.unchanged(self.board, "刷新")

    def test_active_work_blocks_whole_batch_without_partial_deletion(self):
        pristine = self.wb.read()
        self.wb.write(pristine)
        with patch.object(workflow.board_jobs, "refresh", return_value=False):
            for field, value in (("claims", {"two": dict(owner="agent")}),
                                 ("optimizations", {"two": dict(state="ready")}),
                                 ("optimizations", {"two": dict(state="failed", settled=False)}),
                                 ("queueJobs", {"q": dict(id="two", closed=False)})):
                self.wb.write(dict(deepcopy(pristine), **{field: value}))
                self.unchanged(self.group)
            db = deepcopy(pristine)
            db["boards"]["b"]["status"] = "importing"
            self.wb.write(db)
            self.unchanged(self.group, "导入")
            for field in (dict(intent={"version":"R1"}), dict(submission={"jobId":"42"}),
                          dict(trial=["a"]*4), dict(attempts=[dict(status="collected")]),
                          dict(cut=dict(status="running"))):
                db = deepcopy(pristine)
                db["tasks"]["two"].update(field)
                self.wb.write(db)
                self.unchanged(self.group)
        self.wb.write(pristine)
        with patch.object(capacity, "snapshot", return_value=dict(entries=[dict(id="one")])):
            self.unchanged(self.group, "排队")
        self.files[4].with_name("build.lock").touch()
        self.unchanged(self.group, "建模")

    def test_offline_project_can_be_removed_then_imported_in_a_new_location(self):
        stale = self.base / "offline"
        db = self.wb.read()
        for rec in [*db["boards"].values(), *db["tasks"].values()]:
            if rec["project"] == "主板":
                rec.update(projectPath=str(stale))
        self.wb.write(db)
        self.wb.act(self.group)
        self.assertFalse(stale.exists())
        fresh = self.base / "fresh"
        req = self.wb.act(dict(action="boardBegin", revision=43, project="主板", name="同名",
                               filename="old.brd", projectPath=str(fresh), size=1))
        self.assertTrue((fresh / "boards" / req["uploadId"] / "source.brd").exists())

    def test_empty_board_without_project_name_and_standalone_only_project(self):
        db = self.wb.read()
        db["boards"]["x"] = dict(id="x", name="V0", filename="legacy.mcm", status="failed")
        db["tasks"]["independent"]["project"] = "独立"
        self.wb.write(db)
        self.wb.act(dict(self.board, boardId="x", boardIds=["x"], taskIds=[], project=""))
        self.wb.act(dict(self.group, revision=43, project="独立", boardIds=[], taskIds=["independent"]))
        db = self.wb.read()
        self.assertNotIn("x", db["boards"])
        self.assertNotIn("independent", db["tasks"])
        self.assertEqual(db["current"], "one")

    def test_upload_replay_cannot_restore_deleted_board_or_project(self):
        def start():
            rev = self.wb.read()["revision"]
            key = self.wb.act(dict(action="boardBegin", project="上传", revision=rev, name="旧板",
                                   projectPath=str(self.base / "upload"), filename="source.brd", size=1))["uploadId"]
            self.wb.act(dict(action="boardChunk", revision=rev, uploadId=key, offset=0, data="YQ=="))
            return key

        with patch.object(workflow.board_jobs, "_import", side_effect=lambda root, b: b.update(status="failed")):
            pending, finished = start(), start()
            self.wb.act(dict(action="boardFinish", uploadId=finished, revision=42))
            self.wb.act(dict(self.board, project="上传", boardId=finished, boardIds=[finished], taskIds=[], revision=43))
            self.unchanged(dict(action="boardFinish", uploadId=finished, revision=42), "已删除")
            another = start()
            self.wb.act(dict(action="boardFinish", uploadId=another, revision=44))
            self.wb.act(dict(self.group, project="上传", boardIds=[another], taskIds=[], revision=45))
            for op in ("boardChunk", "boardOffset", "boardFinish"):
                self.unchanged(dict(action=op, uploadId=pending, revision=42), "已删除")
            fresh = start()
            self.wb.act(dict(action="boardFinish", uploadId=fresh, revision=46))
            self.assertIn(fresh, self.wb.read()["boards"])
            self.assertNotIn(another, self.wb.read()["boards"])

    def test_failed_save_does_not_change_files(self):
        old = self.wb.file.read_bytes()
        with patch.object(self.wb, "write", side_effect=OSError("full")), self.assertRaises(OSError):
            self.wb.act(self.group)
        self.assertEqual(self.wb.file.read_bytes(), old)
        self.assertTrue(all(p.read_bytes() == b"fixture" for p in self.files))


if __name__ == "__main__":
    unittest.main()
