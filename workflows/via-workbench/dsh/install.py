"""为已有的本机 DSH Web 或 Desktop profile 离线注册过孔工作台。"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
NAME = "@local/dsh-via-workbench"
BUNDLE = "hfss-via-workbench-bundle"
DEP = "link:" + BUNDLE
MANIFEST = ".hfss-via-workbench-install.json"
FILES = ("package.json", "cordis.patch.yml", "index.js", "client.js")
IMPEDANCE = ("board_impedance.py", "stackup_source.py", "pair_geometry.py", "impedance_match.py", "layer_names.py",
             "impedance_calc/__init__.py", "impedance_calc/engine.py", "impedance_calc/stackup.py",
             "impedance_calc/units.py", "native/build.ps1", "native/engine_bridge.cpp",
             "native/bin/impedance_engine_bridge.exe")
INITIAL = "hfss-via-opt-initial-modeling"
OPTIMIZE = "hfss-via-optimization"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def exists(path):
    return os.path.lexists(path)


def linked(path):
    if not exists(path):
        return False
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def checked_skills():
    """DSH 会扫描整个提供目录，故仅接受独立的两项 Skill 发布目录。"""
    directory = ROOT / ".agents" / "skills"
    tip = "请从独立的 codex/si-channel-skill 分支或完整分发包安装"
    required = {
        INITIAL: ("SKILL.md", "WORKFLOW.md"),
        OPTIMIZE: ("SKILL.md", "WORKFLOW.md", "check_config.py", "config.example.xml", "radius_limit.py",
                   "reuse_layers.py", "quantize.py", "tdr_locate.py", "references/tdr-location.md",
                   "references/reuse.md", "references/ground-patch.md"),
    }
    require(not linked(directory.parent) and not linked(directory), f"Skill 路径为链接，{tip}")
    for name, files in required.items():
        for filename in files:
            path = directory / name / filename
            require(path.is_file(), f"缺少 {path}，{tip}")
    for entry in directory.iterdir():
        if entry.is_dir():
            require(entry.name in required, f"发现其他目录 {entry.name}，{tip}")
    for entry in directory.rglob("*"):
        require(not linked(entry), f"Skill 目录含链接 {entry}，{tip}")
        if entry.name.casefold() == "skill.md":
            require(entry.parent in (directory / INITIAL, directory / OPTIMIZE),
                    f"发现其他 Skill {entry}，{tip}")
    return directory


def connect(link, target):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def disconnect(link, target):
    require(linked(link) and link.resolve() == target, f"链接目标已变化，保留 {link}")
    if os.name == "nt" and not link.is_symlink():
        link.rmdir()  # 只拆除 Junction
    else:
        link.unlink()


def atomic(path, data):
    if data is None:
        path.unlink()
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
        except OSError:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def replace(undo, path, before, after):
    current = path.read_bytes() if exists(path) and not linked(path) else None
    require(current == before and not linked(path), f"安装期间文件发生变化，保留 {path}")
    if before != after:
        atomic(path, after)
        undo.callback(atomic, path, before)


def hashes(files):
    return {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}


def profile_fields(package):
    deps = package.setdefault("dependencies", {})
    bundles = package["dsh"]["profile"]["bundles"]
    require(isinstance(deps, dict) and isinstance(bundles, list), "DSH profile 的依赖或插件列表结构异常")
    return deps, bundles


def run(args):
    home = args.home.expanduser().resolve()
    profile = home / "profiles" / args.profile
    package = profile / "package.json"
    bundle = profile / BUNDLE
    link = profile / "node_modules" / NAME
    marker = profile / MANIFEST
    require(package.is_file(), f"请先用 DSH 初始化 {args.profile} 配置，找不到 {package}")
    for path in (profile.parent, profile, package, marker, bundle, link.parent.parent, link.parent):
        require(not linked(path), f"目标路径为链接，停止修改 {path}")
    original = package.read_bytes()
    pkg = json.loads(original)
    require(isinstance(pkg, dict), "DSH package.json 格式异常")
    deps, bundles = profile_fields(pkg)
    installed = exists(marker)
    result = dict(profile=str(profile), installed=installed, changed=False)
    before = {}
    manifest = None
    registered = exists(link)
    if installed:
        manifest = marker.read_bytes()
        saved = json.loads(manifest)
        require(saved["name"] == NAME and bundle.is_dir(), f"插件清单与目录不符 {marker}")
        require(deps.get(NAME) == DEP and bundles.count(NAME) == 1, "插件注册已被其他工具改动，请检查 profile 的 package.json")
        if registered:
            require(linked(link) and link.resolve() == bundle, f"已有其他同名模块，保留 {link}")
        for name in (*FILES, "service.json"):
            path = bundle / name
            require(path.is_file() and not linked(path), f"安装文件缺失或指向其他文件 {path}")
            before[name] = path.read_bytes()
        require(hashes(before) == saved["hashes"], "已安装的插件文件有本地改动，请备份并恢复后重试")
        previous = json.loads(before["service.json"])
    else:
        require(not (exists(bundle) or registered or NAME in deps or NAME in bundles),
                f"同名插件未由本安装器管理，保留原有配置 {profile}")
        previous = {}
        if args.command != "install":
            return result

    removing = args.command == "uninstall"
    if removing:
        del deps[NAME]
        bundles.remove(NAME)
        initial = saved["original"].encode("utf-8")
        first = json.loads(initial)
        if "dependencies" not in first and not deps:
            pkg.pop("dependencies")
        updated = initial if first == pkg else encode(pkg)
        after, metadata = {}, None
    else:
        for name in ("serve.py", "fast_model.py", "build_watch.py", "build_diagnostics.py",
                     "fast_setup.py", "serdes_112g.json", "capacity.py", "via_queue.py", "jq_client.py",
                     "optimizer.py", "opt_curves.py", "board_ground.py", "board_native.py",
                     "result_storage.py", "queue_staging.py", "web/report.js",
                     "memory_host.py", "memory_candidates.py", "memory_v1.py",
                     "round_curves.py", "round_plots.py", "agent_run.py", "ground_patch.py", "ground_patch_edb.py",
                     "final_report.py", "tdr_flatness.py",
                     "local_solve.py", "solve_probe.py", *IMPEDANCE,
                     "queue_config.py", "queue_vault.py", "queue_runner.py", "web/queue-settings.js", "web/queue-settings.css"):
            require((HERE.parent / name).is_file(), f"工作台不完整，缺少 {name}")
        skill_dir = json.dumps(str(checked_skills()), ensure_ascii=False)
        after = {name: (HERE / name).read_bytes() for name in FILES}
        require(json.loads(after["package.json"])["name"] == NAME, "插件包名不匹配")
        template = after["cordis.patch.yml"].decode("utf-8")
        require(template.count("__SKILL_DIR__") == 1, "插件缺少唯一的 Skill 路径占位符")
        after["cordis.patch.yml"] = template.replace("__SKILL_DIR__", skill_dir).encode("utf-8")
        patch = profile / "cordis.patch.yml"
        if patch.is_file():
            ids = re.findall(r"""(?m)^\s*-?\s*id:\s*["']?([-\w]+)""", after["cordis.patch.yml"].decode())
            override = patch.read_text(encoding="utf-8-sig")
            require(NAME not in override and not any(
                re.search(r"""(?m)^\s*-?\s*id:\s*["']?""" + re.escape(row) + r"""["']?(?:\s|$)""", override)
                for row in ids), f"{patch} 已有同名插件，请避免重复加载")
        data = args.data_dir or Path(previous.get("dataDir", home / "hfss-via-workbench" / args.profile))
        data = data.expanduser().resolve()
        require(not data.is_relative_to(profile), "任务目录应放在 DSH profile 外，避免升级时丢失")
        port = args.port if args.port is not None else previous.get("port", 0)
        require(type(port) is int and 0 <= port <= 65535, "端口须在 0 到 65535 之间")
        service = dict(python=sys.executable, root=str(ROOT), dataDir=str(data), port=port)
        project = getattr(args, "project_root", None)
        if project:
            project = project.expanduser().resolve()
            require(project.is_dir() and project.parent != project, "请选择具体的可信工程目录")
            service["projectRoot"] = str(project)
        elif not getattr(args, "clear_project_root", False) and previous.get("projectRoot"):
            service["projectRoot"] = previous["projectRoot"]
        result.update(service=service, sourceVersion=json.loads(after["package.json"]).get("version"))
        if args.command == "check":
            result.update(installedVersion=json.loads(before["package.json"]).get("version"),
                          installedRoot=previous.get("root"), installedPython=previous.get("python"))
        after["service.json"] = encode(service)
        if not installed:
            deps[NAME] = DEP
            bundles.append(NAME)
        updated = original if installed else encode(pkg)
        metadata = encode(dict(name=NAME, hashes=hashes(after),
                               original=saved["original"] if installed else original.decode("utf-8")))
        if args.command == "check":
            result.update(current=registered and after == before, linked=registered)
            return result
        if registered and before == after:
            return dict(result, current=True)

    with ExitStack() as undo:
        if removing:
            replace(undo, package, original, updated)
            if registered:
                disconnect(link, bundle)
                undo.callback(connect, link, bundle)
        elif not installed:
            bundle.mkdir()
            undo.callback(bundle.rmdir)
        for name in (*FILES, "service.json"):
            replace(undo, bundle / name, before.get(name), after.get(name))
        if removing:
            if not any(bundle.iterdir()):
                bundle.rmdir()
                undo.callback(bundle.mkdir)
        elif not registered:
            link.parent.mkdir(parents=True, exist_ok=True)
            connect(link, bundle)
            undo.callback(disconnect, link, bundle)
            require(link.resolve() == bundle, "插件目录链接验证失败")
        replace(undo, marker, manifest, metadata)
        if not removing:
            replace(undo, package, original, updated)
        undo.pop_all()
    return dict(result, installed=not removing, changed=True, restartRequired=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("install", "check", "uninstall"))
    parser.add_argument("--profile", choices=("desktop", "web"), default="desktop")
    parser.add_argument("--home", type=Path, default=Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh"))
    parser.add_argument("--data-dir", type=Path)
    access = parser.add_mutually_exclusive_group()
    access.add_argument("--project-root", type=Path, help="仅在指定目录内自动查找签收工程同目录的 config.xml")
    access.add_argument("--clear-project-root", action="store_true", help="撤回自动查找工程配置的授权")
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    try:
        result = run(args)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.error(f"操作中止，请检查 DSH 配置和插件文件。{exc}")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(args.command == "check" and not result.get("current"))


if __name__ == "__main__":
    sys.exit(main())
