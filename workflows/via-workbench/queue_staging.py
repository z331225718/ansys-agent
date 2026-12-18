"""只确认本次计划已授权、已在工作台回收的非最佳轮次。"""
import math
import re

from evidence import require
from jq_client import normalize_server
import via_queue


_ERRORS = (KeyError, TypeError, AttributeError, ArithmeticError, ValueError, OSError, RuntimeError)


def _check_local(row):
    ticket = row["intentId"]
    require(row.get("purgeStaging") is True and row["storage"]["state"] == "removed"
            and row["bestOnly"] is True and re.fullmatch("[0-9a-f]{32}", row["runId"])
            and row["closed"] is True and row["fetched"] is True and row["state"] == "SUCCEEDED"
            and row["mode"] in ("mock", "real") and re.fullmatch("[0-9a-f]{32}", ticket)
            and row["name"] == "via-" + ticket and type(row["jobId"]) is int and row["jobId"] > 0
            and normalize_server(row["server"]) == row["server"], "未授权或作业未核实")
    sizes, hashes = row["outputSizes"], row["outputHashes"]
    require(isinstance(sizes, dict) and isinstance(hashes, dict) and sizes.keys() == hashes.keys()
            and sizes["_jobqueue_run_summary.json"] > 0
            and sum(name.lower().endswith(".s4p") for name in sizes) == 1
            and all(type(size) is int and size >= 0 and re.fullmatch("[0-9a-f]{64}", hashes[name])
                    for name, size in sizes.items()), "已回收文件清单不完整")


def _check_job(row, job, owner):
    via_queue._check_remote(row, job)
    # Master 的管理员可以操作别人的作业。自动回收只允许同一提交账号。
    require(job["submit_user"] == owner and job["submit_mode"] == "upload" and job["operator_dir"] == ""
            and job["return_mode"] == "outputs_only" and job["status"] == "SUCCEEDED"
            and job["cancel_requested"] is False and type(job["exit_code"]) is int and job["exit_code"] == 0
            and job["result_zip_path"].replace("\\", "/").endswith(f'/staging/{row["jobId"]}/result.zip'),
            "作业归属、终态或暂存方式不符")
    files, sizes = job["returned_files"], row["outputSizes"]
    require(isinstance(files, list) and len(files) == len(sizes)
            and all(type(item["size"]) is int for item in files)
            and {item["path"]: item["size"] for item in files} == sizes, "远端结果清单变化")


def purge(manager, row):
    """调用方已持久化非最佳判定及待核对标记。只尝试一次，不根据超时推断结果。"""
    try:
        _check_local(row)
        client, config = manager._connect(row)
        require(client.server == config["server"] == row["server"], "队列实例变化")
        owner = client.username()
        require(isinstance(owner, str) and owner.strip(), "缺少作业提交账号")
        job = client.get(row["jobId"])
        _check_job(row, job, owner)
        require(job["return_status"] == "READY_FOR_DOWNLOAD" and job["returned_at"] is None,
                "作业不在待交付状态")
    except _ERRORS:
        raise ValueError("未能确认 JobQueue 授权、归属或结果清单，未发送清理请求") from None

    try:
        receipt = client.ack_purge(row["jobId"])
        _check_job(row, receipt, owner)
        stamp = receipt["returned_at"]
        require(receipt["return_status"] == "PULLED_BY_CLI" and receipt["result_zip_path"] == job["result_zip_path"]
                and type(stamp) in (int, float) and math.isfinite(stamp) and stamp >= job["created_at"],
                "回执未确认交付")
        # 仅拉回与同时清理的回执相同。Master 在 RETURN_ACK 事件中记录是否清理。
        current, event = client.return_ack(row["jobId"])
        _check_job(row, current, owner)
        require(all(current[k] == receipt[k] for k in ("returned_at", "return_status", "result_zip_path"))
                and type(event["ts"]) in (int, float)
                and math.isfinite(event["ts"]) and event["ts"] >= stamp
                and event["detail"].endswith("(PULLED_BY_CLI, staging_purged=True)"), "缺少清理确认")
    except _ERRORS:
        raise ValueError("JobQueue 清理回执未确认，请核对原作业，勿重复发送") from None
