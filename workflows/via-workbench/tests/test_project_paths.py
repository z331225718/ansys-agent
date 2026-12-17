"""项目路由只用临时文件验证，不启动 Ansys。"""
import base64
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import board_jobs as jobs
    from project_paths import resolve_project, storage_available, storage_root


class ProjectPaths(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / ".dsh" / "records"
        self.root.mkdir(parents=True)
        self.project = self.base / "项目 A" / "板级仿真"
        self.db = dict(revision=1, tasks={}, boards={})

    def resolve(self, raw, name="A"):
        return resolve_project(self.root, self.db, name, raw)

    def act(self, action, **body):
        return jobs.action(self.root, self.db, dict(action=action, **body))

    def begin(self, path=None, name="A"):
        return self.act("boardBegin", project=name, projectPath=path, name="V1",
                        filename="原板.brd", size=2)["uploadId"]

    def test_project_must_be_an_independent_local_directory(self):
        file = self.base / "occupied"
        file.touch()
        for raw in (None, "", "  ", 0, "relative", self.base.anchor, r"\\server\share\board",
                    r"\\?\C:\board", str(file), str(self.root), str(self.root / "tasks"),
                    str(self.base), str(self.root.parent / "board"), str(self.project / ".." / "new"),
                    str(self.base / "model.aedb" / "data"), str(self.base / "dir:ads")):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.begin(raw)
        self.assertFalse(self.project.exists())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_reuse_and_conflict_across_boards_and_independent_tasks(self):
        path = self.resolve(str(self.project))
        self.assertTrue(self.project.is_dir())
        self.assertEqual(path, str(self.project))
        for group in ("boards", "tasks"):
            self.db[group]["one"] = dict(project="A", projectPath=path)
            self.assertEqual(self.resolve(None), path)
            self.assertEqual(self.resolve(path), path)
            other = self.base / "other"
            with self.assertRaisesRegex(ValueError, "同名项目"):
                self.resolve(str(other))
            self.assertFalse(other.exists())
            for conflict in (self.project, self.project.parent, self.project / "sub"):
                with self.assertRaisesRegex(ValueError, "其他项目"):
                    self.resolve(str(conflict), "B")
            self.db[group].clear()

    def test_resume_uses_persisted_route_and_never_writes_board_data_to_records(self):
        key = self.begin(str(self.project))
        other = str(self.base / "forged")
        self.act("boardChunk", uploadId=key, projectPath=other, data="YQ==", offset=0)
        self.db = json.loads(json.dumps(self.db))
        self.assertEqual(self.act("boardOffset", uploadId=key)["offset"], 1)
        self.act("boardChunk", uploadId=key, data="Yg==", offset=1)
        with patch.object(jobs, "_start") as launch:
            self.act("boardFinish", uploadId=key, projectPath=other)
        board = self.db["boards"][key]
        folder = self.project / "boards" / key
        self.assertEqual(launch.call_args.args[0].parent, folder)
        self.assertEqual(board["projectPath"], str(self.project))
        self.assertEqual(Path(board["source"]).read_bytes(), b"ab")
        self.assertFalse(Path(other).exists())
        self.assertFalse((self.root / "boards").exists())
        second = self.begin()
        self.assertTrue((self.project / "boards" / second / "source.brd").is_file())
        self.assertFalse(any(p.is_file() and p.suffix != ".json" for p in self.root.rglob("*")))

    def test_conflicting_concurrent_registration_refused_at_finish(self):
        key = self.begin(str(self.project))
        self.act("boardChunk", uploadId=key, data=base64.b64encode(b"ab").decode(), offset=0)
        self.db["tasks"]["one"] = dict(project="B", projectPath=str(self.project))
        with patch.object(jobs, "_start") as launch, self.assertRaisesRegex(ValueError, "其他项目"):
            self.act("boardFinish", uploadId=key)
        launch.assert_not_called()
        self.assertFalse(self.db["boards"])

    def test_old_board_keeps_original_index_after_new_board_registration(self):
        folder = self.root / "boards" / "old" / "import1"
        folder.mkdir(parents=True)
        data = b'{"design":"old"}'
        (folder / "index.json").write_bytes(data)
        old = dict(project="A", id="old", jobId="import1", indexSha256=hashlib.sha256(data).hexdigest())
        self.db["boards"]["old"] = old
        self.assertEqual(storage_root(self.root, old), self.root)
        with self.assertRaisesRegex(ValueError, "项目目录"):
            self.begin()
        key = self.begin(str(self.project))
        self.act("boardChunk", uploadId=key, data="YWI=", offset=0)
        with patch.object(jobs, "_start"):
            self.act("boardFinish", uploadId=key)
        self.assertNotIn("projectPath", old)
        self.assertEqual(jobs.load_index(self.root, old), {"design": "old"})
        self.assertEqual(self.resolve(None), str(self.project))

    def test_redirected_project_and_task_directories_are_rejected(self):
        def redirect(link, directory):
            if sys.platform == "win32":
                import _winapi
                _winapi.CreateJunction(str(directory), str(link))
            else:
                link.symlink_to(directory, target_is_directory=True)

        path = self.resolve(str(self.project))
        link = self.base / "linked"
        redirect(link, self.project)
        with self.assertRaisesRegex(ValueError, "链接"):
            self.resolve(str(link / "new"))
        self.assertFalse((self.project / "new").exists())
        redirect(self.project / "tasks", self.root)
        with self.assertRaisesRegex(ValueError, "链接"):
            storage_root(self.root, dict(projectPath=path))
        second = self.base / "second"
        (second / "tasks").mkdir(parents=True)
        redirect(second / "tasks" / "task", self.root)
        with self.assertRaisesRegex(ValueError, "链接"):
            storage_root(self.root, dict(id="task", projectPath=str(second)))

    def test_cut_request_stays_in_project_and_missing_storage_never_falls_back(self):
        task = dict(id="task", cut=dict(jobId="cut"), projectPath=str(self.project))
        folder = self.project / "tasks" / "task" / "cuts" / "cut"
        folder.mkdir(parents=True)
        request = dict(kind="cut", target=dict(p="P", n="N"))
        (folder / "request.json").write_text(json.dumps(request), encoding="utf-8")
        self.assertEqual(jobs.cut_request(self.root, task), request)
        task["cut"]["jobId"] = "absent"
        with self.assertRaisesRegex(ValueError, "无法回读裁剪作业请求"):
            jobs.cut_request(self.root, task)
        self.project.rename(self.base / "offline")
        with self.assertRaisesRegex(ValueError, "不可用"):
            storage_root(self.root, task)
        self.assertFalse((self.root / "tasks").exists())
        self.assertFalse(self.project.exists())

    def test_refresh_pauses_import_and_cut_until_project_returns(self):
        project = self.resolve(str(self.project))
        board = dict(id="board", project="A", projectPath=project, status="importing", jobId="import1")
        self.db["boards"]["board"] = board
        folder = self.project / "boards" / "board" / "import1"
        folder.mkdir(parents=True)
        (folder / "result.json").write_text('{"error":"worker error"}', encoding="utf-8")
        for state in ("ready", "running"):
            job = self.project / "tasks" / state / "cuts" / "cut1"
            aedb = job / "output" / "test.aedb"
            aedb.mkdir(parents=True)
            (aedb / "edb.def").write_bytes(b"verified")
            result = dict(aedb=str(aedb), aedbSha256=hashlib.sha256(b"verified").hexdigest(),
                          verified=True, evidence="OK")
            (job / "result.json").write_text(json.dumps(result), encoding="utf-8")
            cut = dict(status=state, jobId="cut1", **(result if state == "ready" else {}))
            self.db["tasks"][state] = dict(id=state, phase=0, steps=[], cut=cut, project="A", projectPath=project)
        before = json.loads(json.dumps(self.db))
        offline = self.project.rename(self.base / "offline")
        self.assertFalse(storage_available(self.root, board))
        self.assertFalse(jobs.refresh(self.root, self.db))
        self.assertEqual(self.db, before)
        for path in (None, project):
            with self.assertRaisesRegex(ValueError, "不可用"):
                self.begin(path)
        self.assertFalse(self.project.exists())
        self.assertFalse(list(self.root.iterdir()))
        offline.rename(self.project)
        self.assertTrue(storage_available(self.root, board))
        self.assertTrue(jobs.refresh(self.root, self.db))
        self.assertEqual(board["error"], "worker error")
        for task in self.db["tasks"].values():
            self.assertEqual(task["cut"]["status"], "ready")
            self.assertTrue(task["cut"]["verified"])
        self.assertFalse(jobs.refresh(self.root, self.db))
