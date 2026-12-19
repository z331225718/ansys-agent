"""JobQueue HTTP 边界。每次请求只发一次，派发和清理策略由调用方核验。"""
from __future__ import annotations

import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import tempfile
from urllib.parse import urlencode, urlsplit
import zipfile
import zlib


_ENGINES = {"mock": "PROTOTYPE_MOCK", "real": "REAL"}
_SUMMARY = "_jobqueue_run_summary.json"
_MIB = 1024 ** 2
_MAX_JSON = 64 * _MIB
_MAX_PROBE = 2 * _MIB
_MAX_ZIP = 16 * 1024 * _MIB
_MAX_OUTPUT = 64 * 1024 * _MIB


class ReceiptError(ValueError):
    """可写入工作台的对账提示。只允许本地固定文案和经白名单检查的字段值。"""


def normalize_server(server: str) -> str:
    """只接受单一源，显式保留端口。异常不回显可能误填在地址中的凭据。"""
    try:
        if not isinstance(server, str) or not re.fullmatch(
            r"https?://(?:[a-zA-Z0-9._-]+|\[[0-9a-fA-F:.]+\])(?::[0-9]+)?/?", server, re.I | re.ASCII
        ):
            raise ValueError
        url = urlsplit(server)
        host = url.hostname
        if ":" in host:
            host = f"[{ipaddress.IPv6Address(host)}]"
        elif not host.strip(".") or ".." in host:
            raise ValueError
        if url.port == 0:
            raise ValueError
        port = url.port or (443 if url.scheme == "https" else 80)
        return f"{url.scheme}://{host}:{port}"
    except ValueError:
        raise ValueError("JobQueue 地址须为 http(s)://主机:端口，不含凭据、路径或参数") from None


def _job_id(value) -> int:
    if type(value) not in (int, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)):
        raise ValueError("JobQueue 作业编号无效")
    return int(value)


def _job(data, expected=None) -> dict:
    if not isinstance(data, dict) or "job_id" not in data:
        raise ReceiptError("JobQueue 回执缺少 job_id，请核对原单，禁止重投")
    if type(data["job_id"]) is not int or data["job_id"] <= 0:
        raise ReceiptError("JobQueue 回执 job_id 应为正整数，请核对原单，禁止重投")
    if expected is not None and data["job_id"] != expected:
        raise ReceiptError("JobQueue 回执 job_id 与原单不匹配，禁止重投")
    return data


def _engine(mode):
    if mode not in ("mock", "real"):
        raise ValueError("须显式指定 JobQueue 的 mock 或 real 模式")
    return _ENGINES[mode]


def _unique_dict(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("JSON 字段重复")
    return result


def _ansys_versions(solvers):
    # 与 Master 的版本匹配规则一致。只取标准版号，不把节点安装路径带回面板。
    info = solvers.get("ansys") if isinstance(solvers, dict) else None
    if not isinstance(info, dict) or info.get("installed") is not True:
        return []
    version = info.get("version")
    if not version and isinstance(info.get("exe"), str):
        directory = re.search(r"[/\\](v\d{3})[/\\]", info["exe"], re.I | re.ASCII)
        version = directory.group(1) if directory else ""
    if not isinstance(version, str):
        return []
    match = re.fullmatch(r"v?(?:20)?(\d{2})(?:\.|\s*r\s*)?([12])(?:\.0)*", version.strip(), re.I | re.ASCII)
    return [f"20{match[1]}.{match[2]}"] if match else []


def _check_members(archive):
    """Worker 写入 POSIX 相对路径。即使在非 Windows 系统也拒绝设备名和路径别名。"""
    if len(archive.infolist()) > 100_000:
        raise ValueError("JobQueue 结果包条目过多")
    seen = set()
    total = 0
    for info in archive.infolist():
        name = info.orig_filename.removesuffix("/")
        parts = name.split("/")
        kind = stat.S_IFMT(info.external_attr >> 16)
        if (info.orig_filename != info.filename or re.search(r'[\\:*?"<>|\x00-\x1f]', name)
                or any(not part or part.endswith((" ", ".")) or re.fullmatch(
                    r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]",
                    part.split(".")[0].rstrip(), re.I) for part in parts)
                or kind not in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG)
                or info.external_attr & 0x400 or info.flag_bits & 1
                or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or name.casefold() in seen):
            raise ValueError("JobQueue 结果包存在不安全、重复或不支持的条目")
        seen.add(name.casefold())
        total += info.file_size
        if total > _MAX_OUTPUT or (name == _SUMMARY and info.file_size > _MIB):
            raise ValueError("JobQueue 结果包展开后过大")
    if _SUMMARY not in archive.namelist():
        raise ValueError("JobQueue 结果包缺少运行摘要")


def _unpack(source, folder: Path, jid: int, engine: str) -> dict:
    with zipfile.ZipFile(source) as archive:
        _check_members(archive)
        try:
            summary = json.loads(archive.read(_SUMMARY), object_pairs_hook=_unique_dict)
        except (ValueError, RecursionError):
            raise ValueError("JobQueue 运行摘要无法解析") from None
        if (not isinstance(summary, dict) or type(summary.get("job_id")) is not int
                or summary["job_id"] != jid or summary.get("solver") != "ansys"
                or summary.get("execution_engine") != engine or summary.get("status") != "SUCCEEDED"
                or type(summary.get("exit_code")) is not int or summary["exit_code"] != 0):
            raise ValueError("JobQueue 运行摘要的作业、引擎或成功状态不符")
        folder.mkdir()
        for info in archive.infolist():
            target = folder / info.filename
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst, _MIB)
    return summary


class Client:
    def __init__(self, server, token, *, timeout=30):
        self.server = normalize_server(server)
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
            raise ValueError("JobQueue 令牌缺失或格式无效")
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("JobQueue 超时时间无效")
        self._token = token
        self._timeout = timeout

    def _request(self, path, *, upload=None, output=None, probe=False, json_body=None):
        # http.client 直连配置的实例，不读取代理、不跟随重定向、不自动重发。
        url = urlsplit(self.server)
        connection = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        conn = connection(url.hostname, url.port, timeout=min(self._timeout, 5) if probe else self._timeout)
        headers = {"Authorization": "Bearer " + self._token}
        try:
            if json_body is not None:
                headers["Content-Type"] = "application/json"
                conn.request("POST", path, body=json.dumps(json_body).encode(), headers=headers)
            elif upload is None:
                conn.request("GET", path, headers=headers)
            else:
                archive, fields = upload
                boundary = secrets.token_hex(24)
                prefix = "".join(
                    f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'
                    for key, value in fields.items()
                )
                start = (prefix + f'--{boundary}\r\nContent-Disposition: form-data; name="archive"; '
                         'filename="input.zip"\r\nContent-Type: application/zip\r\n\r\n').encode()
                end = f"\r\n--{boundary}--\r\n".encode()
                with archive.open("rb") as source:
                    size = os.fstat(source.fileno()).st_size
                    headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
                    headers["Content-Length"] = str(len(start) + size + len(end))
                    conn.request("POST", path, body=start, headers=headers)
                    conn.send(source)
                    conn.send(end)
            with conn.getresponse() as response:
                if response.status != 200:
                    if probe and response.status in (401, 403):
                        raise ValueError(f"JobQueue HTTP {response.status}，请检查 API 令牌和 Worker 查看权限")
                    if probe:
                        raise ValueError(f"JobQueue HTTP {response.status}，请核对 Master 地址及接口版本")
                    raise ValueError(f"JobQueue HTTP {response.status}，请核实远端状态")
                limit = _MAX_PROBE if probe else _MAX_JSON if output is None else _MAX_ZIP
                if (response.length or 0) > limit:
                    raise ValueError("JobQueue 响应超出大小限制")
                data = bytearray()
                while chunk := response.read(_MIB):
                    limit -= len(chunk)
                    if limit < 0:
                        raise ValueError("JobQueue 响应超出大小限制")
                    if output is None:
                        data.extend(chunk)
                    else:
                        output.write(chunk)
                if response.length:
                    raise ValueError("JobQueue 响应不完整")
        except (OSError, http.client.HTTPException, UnicodeError, OverflowError):
            if probe:
                raise ValueError("无法连接 JobQueue Master，请检查地址、端口、网络和 HTTPS 证书") from None
            raise ValueError("JobQueue 通信失败，请核对远端状态，勿重复提交") from None
        finally:
            conn.close()
        if output is None:
            try:
                obj = json.loads(data, object_pairs_hook=_unique_dict)
                if isinstance(obj, dict):
                    return obj
            except (ValueError, RecursionError):
                pass
            raise ValueError("JobQueue JSON 回执无效")

    def probe(self) -> dict:
        """Master 对 GET /api/workers 校验 Bearer 令牌。不查询用户资料或作业。"""
        rows = self._request("/api/workers", probe=True).get("workers")
        if not isinstance(rows, list):
            raise ValueError("JobQueue 未返回 Worker 列表，请核对 Master 地址及接口版本")
        workers = []
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("hostname"), str)
                    or row.get("status") not in ("ONLINE", "OFFLINE", "DRAINED")):
                raise ValueError("JobQueue Worker 列表格式无效，请核对接口版本")
            hostname = row["hostname"].strip()
            if not re.fullmatch(r"[\w.-]{1,253}", hostname) or self._token in hostname:
                hostname = "名称不可用"
            cores = row.get("core_capacity", row.get("cpu_cores"))
            ram = row.get("total_ram_gb")
            workers.append(dict(hostname=hostname, status=row["status"], online=row["status"] == "ONLINE",
                                versions=_ansys_versions(row.get("solvers")),
                                cores=cores if type(cores) is int and 0 < cores <= 2**31 - 1 else None,
                                memoryGB=round(ram, 2) if type(ram) in (int, float) and 0 < ram <= 2**31 - 1 else None))
        workers.sort(key=lambda w: not w["online"])
        return dict(workers=workers[:50], online=sum(w["online"] for w in workers), total=len(workers))

    def check_upload_schema(self):
        """在派发标记落盘前检查 Master。仅阻止能确认缺字段的旧上传接口。"""
        try:
            spec = self._request("/openapi.json", probe=True)
            body = spec["paths"]["/api/jobs/submit_upload"]["post"]["requestBody"]
            schema = body["content"]["multipart/form-data"]["schema"]
            if "$ref" in schema:
                ref = schema["$ref"]
                if not isinstance(ref, str) or not ref.startswith("#/components/schemas/"):
                    return
                schema = spec["components"]["schemas"][ref.removeprefix("#/components/schemas/")]
            if any(key in schema for key in ("$ref", "allOf", "anyOf", "oneOf")):
                return
            fields = schema["properties"]
        except (ValueError, KeyError, TypeError):
            # OpenAPI 可被禁用或被代理裁剪。回执仍须完整匹配，不据此补填版本。
            return
        if isinstance(fields, dict) and fields and "solver_version" not in fields:
            raise ReceiptError("未发送。JobQueue Master 的 submit_upload 缺少 solver_version，请升级 Master 后再派发")

    def submit(self, archive: Path, *, name, entry, mode, cores, memory_gb, solver_version, queue,
               selector="", timeout_sec=3600) -> dict:
        _engine(mode)
        if type(timeout_sec) is not int or not 60 <= timeout_sec <= 86400:
            raise ValueError("请指定 60 至 86400 秒的执行时限")
        if mode == "real":
            if not re.fullmatch(r"[\w][\w.-]*:Nominal:[\w][\w.-]*", selector):
                raise ValueError("真实作业必须指定唯一设计和 Setup")
        elif selector:
            raise ValueError("模拟作业不能传求解参数")
        if (type(cores) is not int or not 1 <= cores <= 2**31 - 1
                or type(memory_gb) not in (int, float) or not math.isfinite(memory_gb) or memory_gb < 0.5
                or queue not in ("normal", "high", "batch") or (mode == "mock" and solver_version)
                or not name or not entry or any(not isinstance(v, str) or v.strip() != v
                    or re.search(r"[\x00-\x1f]", v) for v in (name, entry, solver_version))):
            raise ValueError("JobQueue 作业参数无效")
        fields = dict(job_name=name, entry_file=entry, solver="ansys", solver_mode=mode,
                      req_cores=cores, req_ram_gb=memory_gb, solver_version=solver_version,
                      queue=queue, submit_mode="upload", return_mode="outputs_only",
                      extra_args=selector, timeout_sec=timeout_sec)
        reply = self._request("/api/jobs/submit_upload", upload=(archive, fields))
        return _job(reply.get("job"))

    def find(self, name) -> list[dict]:
        """新版先按名称过滤，旧版可能只返回最近 500 项。两者都在本机核对完整名称。"""
        query = urlencode(dict(solver="ansys", job_name=name, limit=500))
        jobs = self._request("/api/jobs?" + query).get("jobs")
        if not isinstance(jobs, list):
            raise ValueError("JobQueue 作业列表无效")
        return [job for job in jobs if _job(job).get("job_name") == name]

    def get(self, job_id) -> dict:
        jid = _job_id(job_id)
        return _job(self._request(f"/api/jobs/{jid}").get("job"), jid)

    def username(self) -> str:
        user = self._request("/api/auth/me").get("user")
        name = user.get("username") if isinstance(user, dict) else None
        if not isinstance(name, str) or not name.strip():
            raise ValueError("JobQueue 未返回当前账号")
        return name

    def ack_purge(self, job_id) -> dict:
        """仅由 queue_staging 在核对已回收轮次后调用。Master 先清缓存再写回执。"""
        jid = _job_id(job_id)
        reply = self._request(f"/api/jobs/{jid}/ack_return",
                              json_body={"return_status": "PULLED_BY_CLI", "purge_staging": True})
        return _job(reply.get("job"), jid)

    def return_ack(self, job_id) -> tuple[dict, dict]:
        jid = _job_id(job_id)
        detail = self._request(f"/api/jobs/{jid}")
        events = detail.get("events")
        if isinstance(events, list):
            for event in reversed(events):
                if not isinstance(event, dict):
                    break
                if event.get("event") == "RETURN_ACK":
                    return _job(detail.get("job"), jid), event
        raise ValueError("JobQueue 未返回交付事件")

    def fetch(self, job_id, destination: Path, *, mode) -> dict:
        jid, engine = _job_id(job_id), _engine(mode)
        destination = destination.absolute()
        try:
            if os.path.lexists(destination) or destination.parent.resolve() != destination.parent:
                raise ValueError("JobQueue 结果目录已存在或上级目录含链接")
            # 在同一磁盘上暂存。回执有误时，连目标路径的上级目录也不创建。
            parent = next(p for p in destination.parents if p.exists())
            with tempfile.TemporaryDirectory(dir=parent, prefix=".jq-") as tmp:
                stage = Path(tmp) / "files"
                with tempfile.TemporaryFile(dir=tmp) as source:
                    self._request(f"/api/jobs/{jid}/result.zip", output=source)
                    summary = _unpack(source, stage, jid, engine)
                if os.path.lexists(destination) or destination.parent.resolve() != destination.parent:
                    raise ValueError("JobQueue 结果目录已存在或上级目录含链接")
                destination.parent.mkdir(parents=True, exist_ok=True)
                stage.rename(destination)
            return summary
        except (OSError, zipfile.BadZipFile, EOFError, RuntimeError, StopIteration, zlib.error):
            raise ValueError("JobQueue 结果包损坏或无法安全写入新目录") from None
