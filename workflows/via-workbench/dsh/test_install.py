"""只用临时目录及合成的 DSH profile 验证离线安装和卸载。"""
from argparse import Namespace
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = spec_from_file_location("via_installer", Path(__file__).with_name("install.py"))
install = module_from_spec(spec)
spec.loader.exec_module(install)


class InstallationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="过孔工作台 空格-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.profile = self.home / "profiles/web"
        self.profile.mkdir(parents=True)
        self.package = self.profile / "package.json"
        self.original = b'{"dependencies":{"old":"1"},"dsh":{"profile":{"bundles":["old"]}}}\r\n'
        self.package.write_bytes(self.original)
        self.patch = self.profile / "cordis.patch.yml"
        self.patch.write_text("- insert:\n    - id: another\n", encoding="utf-8")
        self.link = self.profile / "node_modules" / install.NAME
        self.bundle = self.profile / install.BUNDLE
        self.root = self.home / "repo"
        self.source = self.root / "workflows/via-workbench/dsh"
        self.source.mkdir(parents=True)
        self.source.joinpath("package.json").write_bytes(install.encode({"name": install.NAME, "version": "1.1.0"}))
        self.source.joinpath("cordis.patch.yml").write_bytes(
            b'- insert:\n    - id: via-workbench\n      dir: __SKILL_DIR__\n')
        self.source.joinpath("index.js").write_bytes(b"host")
        self.source.joinpath("client.js").write_bytes(b"client")
        self.source.parent.joinpath("web").mkdir()
        for name in ("serve.py", "fast_model.py", "build_watch.py", "build_diagnostics.py",
                     "fast_setup.py", "serdes_112g.json", "capacity.py", "via_queue.py", "jq_client.py",
                     "optimizer.py", "opt_curves.py", "board_ground.py", "board_native.py",
                     "result_storage.py", "queue_staging.py", "web/report.js",
                     "memory_host.py", "memory_candidates.py", "memory_v1.py",
                     "round_curves.py", "round_plots.py", "agent_run.py", "ground_patch.py", "ground_patch_edb.py",
                     "final_report.py", "tdr_flatness.py",
                     "local_solve.py", "solve_probe.py", *install.IMPEDANCE,
                     "queue_config.py", "queue_vault.py", "queue_runner.py", "web/queue-settings.js", "web/queue-settings.css"):
            asset = self.source.parent / name
            asset.parent.mkdir(parents=True, exist_ok=True)
            asset.touch()
        self.skills = self.root / ".agents/skills"
        for name in (install.INITIAL, install.OPTIMIZE):
            skill = self.skills / name
            skill.mkdir(parents=True)
            (skill / "SKILL.md").touch()
            (skill / "WORKFLOW.md").touch()
        (self.skills / install.OPTIMIZE / "references").mkdir()
        for name in ("config.example.xml", "check_config.py", "radius_limit.py", "reuse_layers.py",
                     "quantize.py", "tdr_locate.py", "references/tdr-location.md",
                     "references/reuse.md", "references/ground-patch.md"):
            (self.skills / install.OPTIMIZE / name).touch()
        mock = patch.multiple(install, HERE=self.source, ROOT=self.root)
        mock.start()
        self.addCleanup(mock.stop)

    def call_installer(self, command, **kwargs):
        args = dict(command=command, home=self.home, profile="web", port=None, data_dir=None)
        return install.run(Namespace(**{**args, **kwargs}))

    def test_impedance_files_are_in_release_and_required_before_install(self):
        bundle_spec = spec_from_file_location("via_bundle", Path(__file__).resolve().parents[1] / "bundle.py")
        bundle = module_from_spec(bundle_spec)
        bundle_spec.loader.exec_module(bundle)
        self.assertTrue(set(install.IMPEDANCE).issubset(bundle.WORKBENCH))
        for name in ("memory_host.py","memory_candidates.py","memory_v1.py","stackup_source.py", "impedance_calc/engine.py", "native/bin/impedance_engine_bridge.exe"):
            item = self.source.parent / name
            item.unlink()
            with self.subTest(file=name), self.assertRaisesRegex(ValueError, "缺少 " + name):
                self.call_installer("install")
            self.assertEqual(self.package.read_bytes(), self.original)
            self.assertFalse(self.bundle.exists())
            item.touch()

    def test_packaged_service_starts_from_extracted_copy(self):
        import subprocess
        import sys
        import zipfile
        here = Path(__file__).resolve().parents[1]
        spec = spec_from_file_location("release_bundle", here / "bundle.py")
        release = module_from_spec(spec)
        spec.loader.exec_module(release)
        archive = self.home / "offline.zip"
        release.pack(archive, here.parents[1] / ".agents/skills")
        with zipfile.ZipFile(archive) as contents:
            contents.extractall(self.home)
        root = self.home / release.ROOT
        cwd = root / "workflows/via-workbench"
        with patch.multiple(install, HERE=cwd/"dsh", ROOT=root):
            service = self.call_installer("install")["service"]
            self.assertEqual(Path(service["root"]),root)
            subprocess.run([sys.executable,"-E","-s","-c",
                "import serve,sync,memory_host,workflow,memory_candidates,ground_patch_edb,final_report; "
                "s=serve.WorkbenchServer(0); s.server_close()"],cwd=cwd,check=True,timeout=20)

    def test_project_scope_is_opt_in_and_revocable(self):
        installed = self.call_installer("install")
        self.assertNotIn("projectRoot", installed["service"])
        scoped = self.call_installer("install", project_root=self.root)
        self.assertEqual(scoped["service"]["projectRoot"], str(self.root.resolve()))
        self.assertTrue(self.call_installer("check")["current"])
        cleared = self.call_installer("install", clear_project_root=True)
        self.assertNotIn("projectRoot", cleared["service"])

    def test_round_trip(self):
        prior_patch = self.patch.read_bytes()
        self.assertFalse(self.call_installer("check")["installed"])
        self.assertFalse(self.bundle.exists())
        data = self.home / "模型与记录"
        data.mkdir()
        record = data / "workbench.json"
        record.write_bytes(b"history")
        outcome = self.call_installer("install", port=9192, data_dir=data)
        self.assertTrue(outcome["changed"])
        self.assertTrue(self.call_installer("check")["current"])
        self.assertFalse(self.call_installer("install")["changed"])
        self.assertEqual(self.link.resolve(), self.bundle)
        self.assertEqual(json.loads((self.link / "service.json").read_bytes()), outcome["service"])
        self.assertEqual(outcome["service"]["dataDir"], str(data))
        self.assertEqual(outcome["service"]["port"], 9192)
        self.assertEqual(outcome["service"]["root"], str(self.root))
        template = (self.link / "cordis.patch.yml").read_text(encoding="utf-8")
        self.assertEqual(json.loads(template.split("dir: ")[1]), str(self.root / ".agents/skills"))
        pkg = json.loads(self.package.read_bytes())
        self.assertEqual(pkg["dsh"]["profile"]["bundles"], ["old", install.NAME])
        self.assertEqual(pkg["dependencies"][install.NAME], install.DEP)
        self.assertTrue(self.call_installer("uninstall")["changed"])
        self.assertEqual(self.package.read_bytes(), self.original)
        self.assertEqual(self.patch.read_bytes(), prior_patch)
        self.assertEqual(record.read_bytes(), b"history")
        self.assertFalse(self.bundle.exists())
        self.assertFalse(install.exists(self.link))
        self.assertFalse(self.call_installer("uninstall")["changed"])

    def test_upgrade_repair_and_unrelated_edits(self):
        self.call_installer("install")
        install.disconnect(self.link, self.bundle)
        self.assertFalse(self.call_installer("check")["current"])
        self.call_installer("install")
        (self.source / "index.js").write_bytes(b"new")
        (self.source / "package.json").write_bytes(install.encode({"name": install.NAME, "version": "1.2.0"}))
        check = self.call_installer("check")
        self.assertFalse(check["current"])
        self.assertEqual((check["sourceVersion"], check["installedVersion"]), ("1.2.0", "1.1.0"))
        self.assertEqual(check["installedRoot"], str(self.root))
        self.call_installer("install")
        self.assertEqual((self.link / "index.js").read_bytes(), b"new")
        pkg = json.loads(self.package.read_bytes())
        pkg["dependencies"]["other"] = "local"
        pkg["dsh"]["profile"]["bundles"].append("other")
        self.package.write_bytes(install.encode(pkg))
        self.call_installer("uninstall")
        clean = json.loads(self.package.read_bytes())
        self.assertEqual(clean["dsh"]["profile"]["bundles"], ["old", "other"])
        self.assertEqual(clean["dependencies"], {"old": "1", "other": "local"})

    def test_incomplete_preset_stops_install_and_upgrade_but_allows_uninstall(self):
        preset = self.source.parent / "serdes_112g.json"
        preset.unlink()
        with self.assertRaisesRegex(ValueError, "serdes_112g"):
            self.call_installer("install")
        self.assertFalse(self.bundle.exists())
        preset.touch()
        self.call_installer("install")
        preset.unlink()
        for command in ("check", "install"):
            with self.assertRaisesRegex(ValueError, "serdes_112g"):
                self.call_installer(command)
        self.assertTrue(self.call_installer("uninstall")["changed"])
        self.assertEqual(self.package.read_bytes(), self.original)

    def test_requires_two_isolated_skills(self):
        for name in (install.INITIAL, install.OPTIMIZE):
            entry = self.skills / name / "SKILL.md"
            entry.unlink()
            with self.assertRaisesRegex(ValueError, name):
                self.call_installer("install")
            entry.touch()
        extra = self.skills / "private-skill"
        extra.mkdir()
        (extra / "SKILL.md").touch()
        with self.assertRaisesRegex(ValueError, "private-skill"):
            self.call_installer("install")
        self.assertEqual(self.package.read_bytes(), self.original)
        self.assertFalse(self.bundle.exists())

    def test_check_detects_additional_skills_without_blocking_uninstall(self):
        self.call_installer("install")
        nested = self.skills / install.INITIAL / "references"
        nested.mkdir()
        (nested / "SKILL.md").touch()
        with self.assertRaisesRegex(ValueError, "其他 Skill"):
            self.call_installer("check")
        self.call_installer("uninstall")
        self.assertEqual(self.package.read_bytes(), self.original)
        self.assertTrue((nested / "SKILL.md").is_file())

    def test_desktop_and_web_are_independent(self):
        desktop = self.home / "profiles/desktop"
        desktop.mkdir()
        (desktop / "package.json").write_bytes(self.original)
        other = desktop / "node_modules/@local/dsh-another-plugin"
        other.mkdir(parents=True)
        (other / "index.js").write_bytes(b"unrelated")
        web = self.call_installer("install")
        web_pkg = self.package.read_bytes()
        desk = self.call_installer("install", profile="desktop")
        self.assertNotEqual(web["service"]["dataDir"], desk["service"]["dataDir"])
        for result in (web, desk):
            data = Path(result["service"]["dataDir"])
            data.mkdir(parents=True)
            (data / "workbench.json").write_bytes(b"history")
        self.assertTrue(self.call_installer("check", profile="desktop")["current"])
        self.call_installer("uninstall", profile="desktop")
        self.assertEqual((desktop / "package.json").read_bytes(), self.original)
        self.assertEqual((other / "index.js").read_bytes(), b"unrelated")
        self.assertEqual(self.package.read_bytes(), web_pkg)
        self.assertTrue(self.call_installer("check")["current"])
        self.call_installer("uninstall")
        for result in (web, desk):
            self.assertEqual((Path(result["service"]["dataDir"]) / "workbench.json").read_bytes(), b"history")

    def test_foreign_modules_are_untouched(self):
        self.link.mkdir(parents=True)
        for op in ("install", "uninstall"):
            with self.assertRaises(ValueError):
                self.call_installer(op)
        self.assertTrue(self.link.is_dir())
        self.assertEqual(self.package.read_bytes(), self.original)

    def test_refuse_overwriting_user_plugin_edits(self):
        self.call_installer("install")
        (self.link / "index.js").write_bytes(b"local")
        for op in ("install", "uninstall", "check"):
            with self.assertRaises(ValueError):
                self.call_installer(op)
        self.assertEqual((self.link / "index.js").read_bytes(), b"local")
        (self.link / "index.js").write_bytes(b"host")
        self.call_installer("uninstall")

    def test_missing_profile_patch_conflict_and_bad_port(self):
        with self.assertRaises(ValueError):
            self.call_installer("install", profile="desktop")
        with self.assertRaises(ValueError):
            self.call_installer("install", port=65536)
        self.patch.write_text("- insert:\n    - id: via-workbench\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.call_installer("install")
        self.assertEqual(self.package.read_bytes(), self.original)
        self.assertFalse(self.bundle.exists())

    def test_rollback_if_package_is_locked(self):
        atomic = install.atomic

        def locked(path, data):
            if path == self.package:
                raise PermissionError("locked")
            atomic(path, data)

        with patch.object(install, "atomic", side_effect=locked), self.assertRaises(PermissionError):
            self.call_installer("install")
        self.assertEqual(self.package.read_bytes(), self.original)
        self.assertFalse(self.bundle.exists())
        self.assertFalse(install.exists(self.link))
        self.assertFalse((self.profile / install.MANIFEST).exists())


if __name__ == "__main__":
    unittest.main()
