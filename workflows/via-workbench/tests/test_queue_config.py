"""JobQueue 配置面板。仅临时目录与合成令牌，连接测试使用本机替身。"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(HERE), *sys.path]):
    import queue_config as cfg
    import via_queue


SERVER = "https://master.example:443"
OTHER = "https://other.example:8443"
SECRET = "synthetic-panel-token"


class QueueConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = self.root / cfg.CONFIG
        self.policy = self.root / cfg.POLICY
        self.vault = self.root / cfg.VAULT
        self.record = self.root / "workbench.json"
        self.record.write_bytes(b"{}")
        self.db = {}
        self.env = patch.dict(os.environ, {"VIA_JOBQUEUE_TOKEN": "cli-only"})
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("VIA_JOBQUEUE_SERVER", None)

    def form(self, server=SERVER, **fields):
        view = cfg.read(self.root)
        return dict(config=dict(view["config"], server=server), policy=view["policy"],
                    stamp=view["stamp"], **fields)

    def save(self, body):
        return cfg.save(self.root, self.db, body)

    def test_round_trip_and_stale_edit(self):
        first = cfg.read(self.root)
        self.assertEqual(first["config"]["server"], "")
        self.assertFalse(first["configured"] or first["tokenSaved"])
        self.assertFalse(self.vault.exists())
        body = self.form("HTTPS://Master.Example/")
        body["config"].update(queue="high", allowReal=True, solverVersion="2025.2", timeoutSec=600)
        body["policy"]["limits"]["solve"] = 1
        saved = self.save(body)
        self.assertEqual(saved["config"], dict(body["config"], server=SERVER))
        self.assertEqual(saved["config"], via_queue.settings(self.root))
        self.assertEqual(saved["policy"], cfg.capacity._policy(self.root))
        self.assertTrue(saved["configured"])
        self.assertEqual(self.record.read_bytes(), b"{}")
        self.assertEqual(self.db, {})
        self.assertNotIn("cli-only", json.dumps(saved))
        self.assertNotIn("token", self.config.read_text())
        with self.assertRaisesRegex(ValueError, "变化"):
            self.save(body)
        body = self.form()
        self.policy.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "变化"):
            self.save(body)

    def test_invalid_form_cannot_change_any_file(self):
        for key, value in (("queue", "wrong"), ("solverVersion", "2026.3"), ("timeoutSec", 59),
                           ("timeoutSec", True), ("allowReal", 1), ("server", "http://u:secret@host"),
                           ("server", SERVER + "/api"), ("token", SECRET)):
            body = self.form()
            body["config"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.save(body)
        for key, value in (("memoryGB", 0), ("cores", True), ("licenses", 20), ("other", 1)):
            body = self.form()
            body["policy"]["solve"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.save(body)
        for token in (None, 42, "with space", SECRET * 256):
            with self.assertRaises(ValueError):
                self.save(self.form(token=token))
        self.assertFalse(any(p.exists() for p in (self.config, self.policy, self.vault)))

    def test_invalid_files_are_not_echoed_or_silently_accepted(self):
        self.config.write_text(json.dumps({"server": SERVER, "token": SECRET}))
        self.policy.write_bytes(b"{")
        view = cfg.read(self.root)
        self.assertTrue(view["warning"])
        self.assertFalse(view["configured"])
        self.assertNotIn(SECRET, json.dumps(view))
        self.assertFalse(self.save(self.form())["warning"])

    def test_probe_requires_explicit_or_bound_token_and_does_not_persist(self):
        with patch.object(cfg, "Client") as client:
            client.return_value.probe.return_value = dict(workers=[], total=0, online=0)
            with self.assertRaises(ValueError):
                cfg.probe(self.root, self.form())
            client.assert_not_called()
            result = cfg.probe(self.root, self.form(token=SECRET))
            client.assert_called_once_with(SERVER, SECRET, timeout=5)
            self.assertEqual(result["online"], 0)
            self.assertFalse(self.config.exists() or self.vault.exists())
            body = self.form(token=SECRET)
            self.save(self.form(OTHER))
            with self.assertRaisesRegex(ValueError, "变化"):
                cfg.probe(self.root, body)
            self.assertEqual(client.call_count, 1)

    def test_legacy_cli_and_protected_environment_fallback(self):
        self.config.write_text(json.dumps({"server": SERVER}))
        self.assertEqual(cfg.dispatch_token(self.root, SERVER), "cli-only")
        self.save(self.form(OTHER))
        with self.assertRaisesRegex(ValueError, "VIA_JOBQUEUE_SERVER"):
            cfg.dispatch_token(self.root, OTHER)
        os.environ["VIA_JOBQUEUE_SERVER"] = SERVER
        with self.assertRaises(ValueError):
            cfg.dispatch_token(self.root, OTHER)
        os.environ["VIA_JOBQUEUE_SERVER"] = OTHER
        self.assertEqual(cfg.dispatch_token(self.root, OTHER), "cli-only")
        with self.assertRaises(ValueError):
            cfg.saved_token(self.root, OTHER)

    @unittest.skipUnless(cfg.queue_vault.available(), "当前 Windows 用户的 DPAPI 不可用")
    def test_saved_token_is_local_not_public_and_never_follows_server_changes(self):
        result = self.save(self.form(token=SECRET))
        self.assertTrue(result["tokenSaved"])
        self.assertNotIn(SECRET, json.dumps(result))
        for p in (self.config, self.vault, self.record):
            self.assertNotIn(SECRET.encode(), p.read_bytes())
        self.assertEqual(cfg.saved_token(self.root, SERVER), SECRET)
        self.assertEqual(cfg.dispatch_token(self.root, SERVER), SECRET)
        with patch.object(cfg, "Client") as client:
            cfg.probe(self.root, self.form())
            client.assert_called_once_with(SERVER, SECRET, timeout=5)
            with self.assertRaises(ValueError):
                cfg.probe(self.root, self.form(OTHER))
            self.assertEqual(client.call_count, 1)
        with self.assertRaises(ValueError):
            self.save(self.form(clearToken=True, token=SECRET))
        original = self.vault.read_bytes()
        self.assertFalse(self.save(self.form(clearToken=True))["tokenSaved"])
        self.assertNotEqual(original, self.vault.read_bytes())
        self.save(self.form(token=SECRET))
        self.assertFalse(self.save(self.form(OTHER))["tokenSaved"])
        with self.assertRaises(ValueError):
            cfg.saved_token(self.root, OTHER)
        self.vault.write_bytes(original)  # 手工拷回其它服务器的凭据也不得使用。
        self.assertTrue(cfg.read(self.root)["tokenWarning"])
        with self.assertRaises(ValueError):
            cfg.dispatch_token(self.root, OTHER)

    def test_active_grants_jobs_and_capacity(self):
        self.save(self.form())
        for db in (dict(optimizations={"a": dict(settled=False)}), dict(queueJobs={"b": dict(closed=False)})):
            self.db = db
            with self.assertRaisesRegex(ValueError, "收尾"):
                self.save(self.form(OTHER))
            body = self.form()
            body["policy"]["limits"]["build"] = 1
            # 修改本机并发预算即时生效，不因 JobQueue 在途作业或未结算优化计划被拒绝。
            self.assertEqual(self.save(body)["policy"]["limits"]["build"], 1)
            self.assertEqual(cfg.read(self.root)["policy"]["limits"]["build"], 1)
            self.save(self.form(clearToken=True))
        self.db = dict(optimizations={"a": dict(settled=True)}, queueJobs={"b": dict(closed=True)})
        cfg.capacity.acquire(self.root, "build-test", "a", "build")
        body = self.form()
        body["policy"]["limits"]["solve"] = 1
        saved = self.save(body)
        self.assertEqual(saved["policy"]["limits"]["solve"], 1)
        self.assertEqual(cfg.capacity.snapshot(self.root)["limits"]["solve"], 1)
        cfg.capacity.release(self.root, "build-test")
        self.assertEqual(cfg.capacity.snapshot(self.root)["limits"]["solve"], 1)

    def test_failed_write_rolls_back_earlier_files(self):
        self.config.write_text(json.dumps({"server": SERVER}))
        self.policy.write_text('{"limits":{"cores":12}}')
        before = cfg.stamp(self.root)
        body = self.form(OTHER)
        body["policy"]["limits"]["cores"] = 16
        real_replace = cfg._replace

        def blocked(path, data):
            if path == self.config:
                raise PermissionError("simulated")
            real_replace(path, data)

        with patch.object(cfg, "_replace", side_effect=blocked), self.assertRaisesRegex(ValueError, "原配置"):
            self.save(body)
        self.assertEqual(cfg.stamp(self.root), before)
        self.assertFalse(self.vault.exists())

    def test_policy_only_save_while_runner_active_and_other_changes_still_blocked(self):
        self.save(self.form())
        body = self.form()
        body.pop("token", None)
        body["policy"]["limits"]["solve"] = 1
        saved = cfg.save(self.root, self.db, body, scheduler_running=True)
        self.assertEqual(saved["policy"]["limits"]["solve"], 1)
        with self.assertRaisesRegex(ValueError, "停止本机优化调度"):
            cfg.save(self.root, self.db, self.form(OTHER), scheduler_running=True)
        with self.assertRaisesRegex(ValueError, "停止本机优化调度"):
            cfg.save(self.root, self.db, dict(self.form(), token="new-token"), scheduler_running=True)

    def test_hard_link_rejected(self):
        try:
            os.link(self.record, self.vault)
        except OSError:
            self.skipTest("当前文件系统无法创建硬链接")
        with self.assertRaisesRegex(ValueError, "独立"):
            cfg.read(self.root)
        self.assertEqual(self.record.read_bytes(), b"{}")
