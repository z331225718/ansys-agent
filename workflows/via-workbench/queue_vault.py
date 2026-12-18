"""JobQueue 令牌只经当前 Windows 用户的 DPAPI 加密，文件由设置面板管理。"""
from __future__ import annotations

import ctypes
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import re
import sys


_UI_FORBIDDEN = 0x1
_INVALID = "JobQueue 令牌格式无效，请输入 1 至 4096 个不含空格的可打印 ASCII 字符"
_UNAVAILABLE = "无法使用 Windows 用户加密，请在本机调度器环境中提供 VIA_JOBQUEUE_TOKEN"
_UNREADABLE = "无法解密 JobQueue 令牌，请核对当前 Windows 用户、记录目录和服务器地址，或重新输入令牌"


class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]


@lru_cache(maxsize=1)
def _functions():
    # 加密和解密的第二个参数分别为描述和接收描述的指针，此处均传 NULL。
    crypt = ctypes.WinDLL("crypt32.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    encrypt, decrypt = crypt.CryptProtectData, crypt.CryptUnprotectData
    ptr = ctypes.POINTER(_Blob)
    for fn in (encrypt, decrypt):
        fn.argtypes = [ptr, ctypes.c_void_p, ptr, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ptr]
        fn.restype = ctypes.c_int
    free = ctypes.WinDLL("kernel32.dll", winmode=0x800).LocalFree
    free.argtypes, free.restype = [ctypes.c_void_p], ctypes.c_void_p
    return encrypt, decrypt, free


def available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        _functions()
    except (OSError, AttributeError):
        return False
    return True


def _crypt(root: Path, server: str, data: bytes, *, decrypt: bool) -> bytes:
    if not available():
        raise ValueError(_UNAVAILABLE)
    failure = _UNREADABLE if decrypt else "当前 Windows 用户无法加密 JobQueue 令牌，请检查本机用户配置"
    try:
        encrypt, unprotect, free = _functions()
        # 地址由调用方规范化。只要记录目录、协议、主机或端口改变，旧密文就不可复用。
        if not isinstance(root, Path) or not root.is_absolute() or not isinstance(server, str) or not server:
            raise ValueError
        scope = os.path.normcase(str(root.resolve())).encode("utf-8") + b"\0" + server.encode("ascii")
        entropy = hashlib.sha256(b"via-workbench/jobqueue/v1\0" + scope).digest()
        key, buf = ctypes.create_string_buffer(entropy), ctypes.create_string_buffer(data)
        salt = _Blob(len(entropy), ctypes.addressof(key))
        source = _Blob(len(data), ctypes.addressof(buf))
        result = _Blob()
        try:
            fn = unprotect if decrypt else encrypt
            if not fn(source, None, salt, None, None, _UI_FORBIDDEN, result) or not result.data:
                raise ValueError
            return ctypes.string_at(result.data, result.size)
        finally:
            ctypes.memset(buf, 0, len(data))
            if result.data:
                ctypes.memset(result.data, 0, result.size)
                free(result.data)
    except (OSError, ValueError, RuntimeError, ctypes.ArgumentError):
        raise ValueError(failure) from None


def protect(root: Path, server: str, token: str) -> bytes:
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,4096}", token):
        raise ValueError(_INVALID)
    sealed = _crypt(root, server, token.encode("ascii"), decrypt=False)
    # CryptUnprotectData 允许密文尾部带多余字节，单独记录长度以拒绝粘连的记录。
    return len(sealed).to_bytes(4, "little") + sealed


def reveal(root: Path, server: str, blob: bytes) -> str:
    if (not isinstance(blob, bytes) or not 4 < len(blob) <= 65536
            or int.from_bytes(blob[:4], "little") != len(blob) - 4):
        raise ValueError(_UNREADABLE)
    raw = _crypt(root, server, blob[4:], decrypt=True)
    if not re.fullmatch(rb"[!-~]{1,4096}", raw):
        raise ValueError(_UNREADABLE)
    return raw.decode("ascii")
