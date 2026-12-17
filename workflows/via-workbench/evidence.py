"""共享输入校验。记录来自工程师或 Agent 的依据，不推断外部仿真状态。"""
import re


def require(condition, msg):
    if not condition:
        raise ValueError(msg)


def text(body, key, label, optional=False):
    value = body.get(key, "")
    require(isinstance(value, str) and len(value) <= 2000, f"请核对{label}，最长 2000 字")
    value = value.strip()
    require(optional or value, f"请填写{label}")
    return value


def evidence(body, key, label, optional=False):
    value = text(body, key, label, optional)
    if not value:
        return value
    compact = re.sub(r"[\s.,。!！?？…_—\-，/]+", "", value).casefold()
    require(compact and compact not in {
        "tbd", "todo", "na", "none", "null", "unknown", "pending",
        "待定", "待填", "待确认", "待核实", "待核对", "待补", "待补充",
        "未知", "未确认", "尚未确认", "未完成", "未执行", "暂无", "无",
    }, f"{label}仍是占位内容。请记录实际依据，未完成时可先写备注。")
    return value
