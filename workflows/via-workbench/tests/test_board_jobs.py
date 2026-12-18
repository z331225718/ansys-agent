"""真实 Python 子进程配合临时原生替身，隔离于工作台和用户工程。"""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(HERE), *sys.path]):
    import board_jobs as jobs


NATIVE = '''
import os
import time

def database(folder):
    assert not list(folder.iterdir())
    path = folder / "fixture.aedb"
    path.mkdir()
    (path / "edb.def").write_bytes(b"fixture")
    return str(path)

def import_board(source, output):
    raw = source.read_bytes()
    if raw == b"missing":
        raise ImportError("PyEDB unavailable")
    if raw == b"crash":
        os._exit(17)
    if raw == b"wait":
        for _ in range(200):
            if (output.parent / "release").exists():
                break
            time.sleep(.05)
    nets = {"P":[dict(refdes="U1", pin="A", x=1, y=1, layer="L1")], "N":[]}
    return dict(aedb=database(output), index=dict(nets=nets, bounds=[0,0,5,5], design="test", layers=["L1"]))

def cut_board(aedb, output, target):
    assert aedb.name == "fixture.aedb"
    assert target["p"] == "P" and target["n"] == "N"
    result = dict(aedb=database(output), evidence="回读 U1", verified=target["bbox"][0] == 0)
    if target.get("traceWidthMm") == "0.127":
        result["traceWidth"] = dict(targetMm=.127,
            nets={net: dict(paths=2, changed=2, originalMm=[.15]) for net in ("P","N")})
    return result
'''


class NativeRuntime(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.project = base / "项目"
        self.project.mkdir()
        self.runtime = base / "runtime"
        self.config = base / "native-runtime.local.json"
        for guard in (patch.object(jobs, "__file__", str(base / "board_jobs.py")),
                      patch.object(sys, "platform", "win32"),
                      patch.dict(os.environ, COMPUTERNAME="TEST-NODE", USERPROFILE="original"),
                      patch.object(tempfile, "tempdir", tempfile.tempdir)):
            guard.start()
            self.addCleanup(guard.stop)

    def configure(self, root):
        settings = dict(projects=[str(self.project)], runtime=str(root))
        self.config.write_text(json.dumps(settings), encoding="utf-8-sig")

    def test_runtime_is_opt_in_for_exact_windows_projects(self):
        before = dict(os.environ)
        self.assertIsNone(jobs.prepare_native_runtime(self.project))
        self.configure(self.runtime)
        self.assertIsNone(jobs.prepare_native_runtime(self.project / "nested"))
        with patch.object(sys, "platform", "linux"):
            self.assertIsNone(jobs.prepare_native_runtime(self.project))
        self.assertEqual(before, dict(os.environ))
        self.assertFalse(self.runtime.exists())

    def test_board_and_desktop_jobs_have_separate_private_directories(self):
        self.configure(self.runtime)
        board = jobs.prepare_native_runtime(self.project)
        self.assertTrue((Path(os.environ["APPDATA"]) / "Ansys").is_dir())
        self.assertEqual(Path(os.environ["APPDATA"]).parent, board)
        self.assertEqual(os.environ["USERPROFILE"], "original")
        desktop = jobs.prepare_native_runtime(self.project, desktop=True)
        self.assertNotEqual(board, desktop)
        for name in ("TEMP", "TMP", "TMPDIR"):
            self.assertEqual(Path(os.environ[name]), desktop)
        profile = Path(os.environ["USERPROFILE"])
        self.assertEqual(profile, desktop / "private")
        self.assertEqual(Path(os.environ["HOME"]), profile)
        cfg = profile / "Documents/Ansoft/ElectronicsDesktop2026.1/config/test-node.cfg"
        self.assertIn("tempdirectory='" + desktop.as_posix() + "'", cfg.read_text(encoding="utf-8"))

    def test_invalid_roots_fail_before_environment_changes(self):
        before = dict(os.environ)
        for root in ("relative", self.project.anchor, self.project, self.project / "nested",
                     self.project.parent, self.runtime / "bad'path"):
            with self.subTest(root=root):
                self.configure(root)
                with self.assertRaises(ValueError):
                    jobs.prepare_native_runtime(self.project, desktop=True)
        self.assertEqual(before, dict(os.environ))
        self.assertFalse(self.runtime.exists())


class BoardJobs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.root = base / "workspace"
        self.root.mkdir()
        self.project = base / "测试项目"
        code = base / "fixture"
        code.mkdir()
        for name in ("board_jobs.py", "boards.py", "evidence.py", "project_paths.py"):
            shutil.copyfile(HERE / name, code / name)
        self.native = code / "board_native.py"
        self.native.write_text(NATIVE, encoding="utf-8")
        source = patch.object(jobs, "__file__", str(code / "board_jobs.py"))
        source.start()
        self.addCleanup(source.stop)
        self.db = dict(revision=9, tasks={}, current=None, boards={})
        self.children = []
        spawn = subprocess.Popen

        def start(*args, **kwargs):
            child = spawn(*args, **kwargs)
            self.children.append(child)
            self.addCleanup(child.wait, timeout=15)
            return child

        processes = patch.object(jobs.subprocess, "Popen", side_effect=start)
        processes.start()
        self.addCleanup(processes.stop)

    def act(self, action, **kwargs):
        return jobs.action(self.root, self.db, dict(action=action, **kwargs))

    def begin(self, size, filename="封装.MCM"):
        response = self.act("boardBegin", project="项目", projectPath=str(self.project),
                            name="V1", filename=filename, size=size)
        self.assertEqual(response["revision"], 9)
        return response["uploadId"]

    def chunk(self, key, offset, raw):
        return self.act("boardChunk", uploadId=key, data=base64.b64encode(raw).decode(), offset=offset)

    def upload(self, raw):
        key = self.begin(len(raw), "example.brd")
        self.chunk(key, 0, raw)
        self.act("boardFinish", uploadId=key)
        return self.db["boards"][key]

    def collect(self, code=0):
        self.assertEqual(self.children[-1].wait(timeout=12), code)
        self.assertTrue(jobs.refresh(self.root, self.db))
        self.assertFalse(jobs.refresh(self.root, self.db))

    def test_resume_legacy_upload_without_a_project_path(self):
        key = "0123456789abcdef"
        folder = self.root / "boards" / key
        folder.mkdir(parents=True)
        meta = dict(project="旧项目", name="V0", filename="example.brd", size=4,
                    origin=dict(boardId=None, current=None))
        (folder / "upload.json").write_text(json.dumps(meta), encoding="utf-8")
        (folder / "source.brd").write_bytes(b"te")
        self.assertEqual(self.act("boardOffset", uploadId=key)["offset"], 2)
        self.chunk(key, 2, b"st")
        self.act("boardFinish", uploadId=key)
        self.collect()
        board = self.db["boards"][key]
        self.assertEqual(board["status"], "ready", board["error"])
        self.assertEqual(Path(board["source"]), folder / "source.brd")
        self.assertTrue(Path(board["aedb"]).is_relative_to(folder))

    def test_project_change_during_upload_cannot_redirect_import(self):
        key = self.begin(4, "example.brd")
        self.chunk(key, 0, b"test")
        other = self.project.parent / "另一个项目"
        self.db["tasks"]["T"] = dict(project="项目", projectPath=str(other))
        with self.assertRaises(ValueError):
            self.act("boardFinish", uploadId=key)
        self.assertFalse(self.children)
        self.assertFalse(self.db["boards"])
        self.assertFalse(other.exists())
        self.assertEqual((self.project / "boards" / key / "source.brd").read_bytes(), b"test")

    def test_filename_size_offset_encoding_and_replay(self):
        for name in ("x.zip", "../x.brd", r"c:\abc.mcm", "x.brd:stream.mcm", "x.brd.", None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.begin(3, name)
        for size in (True, 0, -1, 3.5, jobs.MAX_BOARD + 1):
            with self.assertRaises(ValueError):
                self.begin(size)
        key = self.begin(jobs.CHUNK + 1)
        with self.assertRaises(ValueError):
            self.chunk("../" + key, 0, b"x")
        with self.assertRaises(ValueError):
            self.chunk("A" + key[1:], 0, b"x")
        with self.assertRaises(ValueError):
            self.chunk(key, 0, b"x" * (jobs.CHUNK + 1))
        with self.assertRaises(ValueError):
            self.act("boardChunk", uploadId=key, offset=0, data="====")
        for offset in (False, 1, -1):
            with self.assertRaises(ValueError):
                self.chunk(key, offset, b"x")
        raw = b"a" * jobs.CHUNK
        self.assertEqual(self.chunk(key, 0, raw), dict(offset=jobs.CHUNK, revision=9))
        self.assertFalse(self.db["boards"])
        with self.assertRaises(ValueError):
            self.chunk(key, 0, raw)
        with self.assertRaises(ValueError):
            self.chunk(key, jobs.CHUNK, b"bc")
        with self.assertRaises(ValueError):
            self.act("boardFinish", uploadId=key)
        self.chunk(key, jobs.CHUNK, b"b")
        self.act("boardFinish", uploadId=key, source="ignored")
        board = self.db["boards"][key]
        with self.assertRaises(ValueError):
            self.act("boardFinish", uploadId=key)
        self.collect()
        self.assertEqual(board["status"], "ready", board["error"])
        self.assertEqual(board["sha256"], hashlib.sha256(raw+b"b").hexdigest())
        self.assertEqual((board["netCount"], board["pinCount"]), (2, 1))
        self.assertEqual(board["projectPath"], str(self.project))
        self.assertEqual(Path(board["source"]).parent, self.project / "boards" / key)
        self.assertTrue(Path(board["aedb"]).is_relative_to(self.project / "boards" / key))
        self.assertEqual(Path(board["source"]).suffix, ".mcm")
        self.assertEqual(jobs.load_index(self.root, board)["design"], "test")
        index = self.project / "boards" / key / board["jobId"] / "index.json"
        index.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "索引已变化"):
            jobs.load_index(self.root, board)
        self.assertEqual(len(self.children), 1)

    def test_poll_an_active_worker_after_host_restart(self):
        board = self.upload(b"wait")
        job = Path(board["source"]).parent / board["jobId"]
        self.addCleanup((job / "release").touch)
        for _ in range(100):
            if (job / "started").exists():
                break
            time.sleep(.05)
        self.assertTrue((job / "started").exists())
        self.db = json.loads(json.dumps(self.db))
        with patch.object(jobs, "START_GRACE", 0):
            self.assertFalse(jobs.refresh(self.root, self.db))
        (job / "release").touch()
        self.collect()
        self.assertEqual(self.db["boards"][board["id"]]["status"], "ready")
        with self.assertRaises(ValueError):
            self.act("boardRetry", boardId=board["id"])

    def test_missing_dependency_retries_and_native_process_crash(self):
        board = self.upload(b"missing")
        self.collect()
        self.assertEqual(board["status"], "failed")
        self.assertIn("PyEDB unavailable", board["error"])
        first = board["jobId"]
        self.native.write_text(NATIVE.replace('b"missing"', 'b"disabled"'), encoding="utf-8")
        self.act("boardRetry", boardId=board["id"])
        self.collect()
        self.assertNotEqual(first, board["jobId"])
        self.assertEqual(board["status"], "ready", board["error"])
        self.assertTrue((Path(board["source"]).parent / first / "result.json").exists())
        failed = self.upload(b"crash")
        self.collect(code=17)
        self.assertIn("进程中断", failed["error"])
        self.assertNotEqual(board["id"], failed["id"])
        self.assertTrue(Path(board["aedb"]).is_dir())

    def test_spawn_failure_is_visible(self):
        with patch.object(jobs.subprocess, "Popen", side_effect=OSError("spawn failed")):
            board = self.upload(b"test")
        self.assertEqual(board["status"], "failed")
        self.assertIn("spawn failed", board["error"])
        self.act("boardRetry", boardId=board["id"])
        self.collect()
        self.assertEqual(board["status"], "ready", board["error"])

    def test_foreign_result_is_rejected_without_touching_the_database(self):
        first = self.upload(b"first")
        self.collect()
        second = self.upload(b"second")
        self.children[-1].wait(timeout=10)
        path = Path(second["source"]).parent / second["jobId"] / "result.json"
        result = json.loads(path.read_bytes())
        result["aedb"] = first["aedb"]
        path.write_text(json.dumps(result), encoding="utf-8")
        self.collect()
        self.assertEqual(second["status"], "failed")
        self.assertEqual(first["status"], "ready")
        self.assertEqual((Path(first["aedb"]) / "edb.def").read_bytes(), b"fixture")

    def test_cut_checks_digests_evidence_and_isolation(self):
        board = self.upload(b"test")
        self.collect()
        task = dict(id="T", boardId=board["id"], sourceSha256=board["sha256"], mode="active",
                    project=board["project"], projectPath=board["projectPath"],
                    steps=[], phase=0, p="P", n="N", refdes="U1", pPin="A", nPin="B",
                    interface="BGA", bbox=[1,1,3,3])
        self.db.update(current="T", tasks={"T":task})

        def cut():
            self.act("boardCut", id="T", boardId=board["id"], p="forged", output="ignored")
            with self.assertRaises(ValueError):
                self.act("boardCut", id="T", boardId=board["id"])
            self.collect()
            return task["cut"]

        source = Path(board["source"])
        source.write_bytes(b"edit")
        self.assertIn("原始文件已变化", cut()["error"])
        source.write_bytes(b"test")
        definition = Path(board["aedb"]) / "edb.def"
        definition.write_bytes(b"change")
        self.assertIn("整板 AEDB 已变化", cut()["error"])
        definition.write_bytes(b"fixture")
        self.assertIn("证据不完整", cut()["error"])
        task["bbox"] = [0,0,3,3]
        ready = cut()
        self.assertEqual(ready["status"], "ready", ready["error"])
        self.assertTrue(ready["verified"])
        self.assertEqual(ready["aedbSha256"], hashlib.sha256(b"fixture").hexdigest())
        self.assertTrue(Path(ready["aedb"]).is_relative_to(self.project / "tasks" / "T" / "cuts"))
        self.assertEqual(len(task["cutHistory"]), 3)
        self.assertEqual(definition.read_bytes(), b"fixture")
        self.assertEqual(source.read_bytes(), b"test")
        (Path(ready["aedb"]) / "edb.def").write_bytes(b"")
        self.assertTrue(jobs.refresh(self.root, self.db))
        self.assertIn("重新裁剪", ready["error"])
        self.assertFalse(ready["verified"])
        task["traceWidthMm"] = "0.14"
        self.assertIn("线宽", cut()["error"])
        task["traceWidthMm"] = "0.127"
        resized = cut()
        self.assertEqual(resized["status"], "ready")
        self.assertEqual(resized["traceWidth"]["targetMm"], .127)
        self.assertEqual(resized["traceWidth"]["nets"]["P"]["changed"], 2)


if __name__ == "__main__":
    unittest.main()
