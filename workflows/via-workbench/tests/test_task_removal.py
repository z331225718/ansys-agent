"""只在独立临时目录验证任务清理与回滚。"""
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import task_removal as removal
    from board_jobs import _acquire


class TaskRemoval(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "records"
        self.root.mkdir()
        self.project = self.base / "project"
        self.folder = self.project / "tasks" / "one"
        self.local = self.folder / "modeling" / "model.aedt"
        self.other = self.project / "tasks" / "two" / "modeling" / "other.aedt"
        self.source = self.project / "boards" / "b" / "source.brd"
        self.external = self.base / "external.aedt"
        for path in (self.local, self.other, self.source, self.external):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
        project = str(self.project)
        self.task = dict(id="one", projectPath=project, boardId="b", model=str(self.external))
        self.sibling = dict(id="two", projectPath=project, model=str(self.other))
        self.board = dict(id="b", projectPath=project, filename="original.brd", source=str(self.source))
        self.db = dict(tasks=dict(one=self.task, two=self.sibling), current="one",
                       boardId="b", boards=dict(b=self.board))
        removal.bind(self.task, self.folder)

    def remove(self, **body):
        return removal.remove(self.root, self.db, self.task, body)

    def stage(self):
        return self.remove(confirmDelete=True, removeFiles=True)

    def blocked(self, **body):
        before = deepcopy(self.db)
        with self.assertRaises(ValueError):
            self.remove(**body)
        self.assertEqual(self.db, before)
        self.assertFalse(list(self.folder.parent.glob(".remove-*")))

    def test_requires_real_confirmation_and_selected_task(self):
        for value in (False, 1, "true", None):
            self.blocked(confirmDelete=value, removeFiles=True)
        self.blocked(confirmDelete=True, removeFiles=1)
        self.blocked(confirmDelete=True, id="two")
        self.db["current"] = "two"
        self.blocked(confirmDelete=True)
        self.assertTrue(self.local.is_file())

    def test_default_only_removes_record_even_if_disk_is_offline(self):
        with patch.object(removal, "storage_root", side_effect=AssertionError("不可读取项目目录")):
            ticket = self.remove(confirmDelete=True, directory=str(self.base))
        self.assertIsNone(ticket)
        self.assertIsNone(removal.finish(ticket))
        self.assertIsNone(removal.rollback(ticket))
        self.assertEqual(list(self.db["tasks"]), ["two"])
        self.assertIsNone(self.db["current"])
        self.assertEqual(self.db["boardId"], "b")
        self.assertTrue(self.local.is_file())

    def test_pending_work_blocks_both_delete_modes(self):
        for field, value in [("intent", {"id": "I"}), ("submission", {"jobId": "J"}),
                             ("trial", ["step"] * 4), ("cut", {"status": "running"}),
                             ("attempts", [{"status": "collected"}])]:
            self.task[field] = value
            for remove in (True, False):
                self.blocked(confirmDelete=True, removeFiles=remove)
            self.task.pop(field)

    def test_only_task_directory_is_quarantined_then_removed(self):
        self.task.update(attempts=[{"status": "recorded"}], phase=5)
        (self.folder / "lease").touch()
        ticket = self.remove(confirmDelete=True, removeFiles=True, directory=str(self.external),
                             projectPath=str(self.base), model=str(self.source))
        self.assertFalse(self.folder.exists())
        self.assertEqual(ticket.staged.parent, self.folder.parent)
        self.assertTrue(ticket.staged.is_dir())
        self.assertIsNone(removal.finish(ticket))
        self.assertFalse(ticket.staged.exists())
        self.assertIsNone(self.db["current"])
        self.assertEqual(self.db["boardId"], "b")
        for path in (self.other, self.source, self.external):
            self.assertEqual(path.read_bytes(), b"fixture")

    def test_rollback_never_replaces_new_contents(self):
        ticket = self.stage()
        self.folder.mkdir()
        with self.assertRaisesRegex(ValueError, "不能覆盖"):
            removal.rollback(ticket)
        self.folder.rmdir()
        removal.rollback(ticket)
        self.assertEqual(self.local.read_bytes(), b"fixture")
        self.assertFalse(ticket.staged.exists())

    def test_rechecks_after_quarantine_and_warns_on_failure(self):
        ticket = self.stage()
        late = ticket.staged / "late.txt"
        late.write_bytes(b"other")
        warning = removal.finish(ticket)
        self.assertIn(str(ticket.staged), warning)
        self.assertEqual(late.read_bytes(), b"other")
        self.assertTrue((ticket.staged / "modeling" / "model.aedt").is_file())
        late.unlink()
        with patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            self.assertIn("locked", removal.finish(ticket))
        self.assertTrue(ticket.staged.exists())

    def test_directory_identity_and_legacy_ownership(self):
        saved = self.folder.rename(self.folder.with_name("saved"))
        (self.folder / "modeling").mkdir(parents=True)
        self.blocked(confirmDelete=True, removeFiles=True)
        self.folder.joinpath("modeling").rmdir()
        del self.task["directoryIdentity"]
        self.blocked(confirmDelete=True, removeFiles=True)
        self.folder.rmdir()
        saved.rename(self.folder)
        ticket = self.stage()
        self.assertIsNone(removal.finish(ticket))

    def test_offline_project_and_inconsistent_board_location(self):
        self.board["projectPath"] = str(self.root)
        self.blocked(confirmDelete=True, removeFiles=True)
        self.board["projectPath"] = str(self.project)
        self.task["directory"] = str(self.other.parent)
        self.blocked(confirmDelete=True, removeFiles=True)
        del self.task["directory"]
        saved = self.project.rename(self.base / "offline")
        self.blocked(confirmDelete=True, removeFiles=True)
        self.assertFalse(self.project.exists())
        saved.rename(self.project)

    def test_legacy_configuration_must_match_known_digest(self):
        self.task.pop("directoryIdentity")
        self.local.unlink()
        self.local.parent.rmdir()
        self.task["modelInputsSha256"] = sha256(b"expected").hexdigest()
        model = self.folder / "model-inputs.xml"
        model.write_bytes(b"wrong")
        self.blocked(confirmDelete=True, removeFiles=True)
        model.write_bytes(b"expected")
        self.assertIsNone(removal.finish(self.stage()))

    def test_shared_model_history_and_source_references(self):
        self.sibling["reviewHistory"] = [dict(modelInputs=dict(cut=dict(model=str(self.local))))]
        self.blocked(confirmDelete=True, removeFiles=True)
        self.sibling.pop("reviewHistory")
        self.sibling["model"] = "../one/modeling/model.aedt"
        self.blocked(confirmDelete=True, removeFiles=True)
        self.sibling["model"] = str(self.other)
        self.board["aedb"] = str(self.local.parent / "whole.aedb")
        self.blocked(confirmDelete=True, removeFiles=True)
        self.assertTrue(self.local.is_file())

    def test_native_lock_and_worker_lease(self):
        lock = self.local.with_suffix(".aedt.lock")
        lock.touch()
        self.blocked(confirmDelete=True, removeFiles=True)
        lock.unlink()
        with (self.folder / "lease").open("w+b") as stream:
            _acquire(stream, False)
            self.blocked(confirmDelete=True, removeFiles=True)
        self.assertIsNone(removal.finish(self.stage()))

    def test_links_anywhere_in_tree_are_rejected(self):
        hardlink = self.local.parent / "shared"
        os.link(self.external, hardlink)
        self.blocked(confirmDelete=True, removeFiles=True)
        hardlink.unlink()
        link = self.local.parent / "redirect"
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(self.other.parent), str(link))
        else:
            link.symlink_to(self.other.parent, target_is_directory=True)
        self.blocked(confirmDelete=True, removeFiles=True)
        self.assertEqual(self.other.read_bytes(), b"fixture")
