"""API Key 安全存储。

优先使用 Windows DPAPI（CryptProtectData）：
    - 密文绑定当前 Windows 用户账户
    - 换机器 / 换账户自动失效，比明文 + 混淆强得多
    - 不需要用户额外设置任何东西

非 Windows 或 DPAPI 调用失败时，降级为「机器码派生的可逆混淆」，
并在密文前缀标记 ENC0，界面上会提示当前处于降级模式。

密文前缀：
    ENC1:  DPAPI（安全）
    ENC0:  降级混淆（仅防明文肉眼可见）
"""

import base64
import hashlib
import os
import uuid

PREFIX_DPAPI = "ENC1:"
PREFIX_FALLBACK = "ENC0:"

# =========================================================
# Windows DPAPI
# =========================================================

_DPAPI_OK = False

if os.name == "nt":
    try:
        import ctypes
        from ctypes import wintypes

        class _DATA_BLOB(ctypes.Structure):
            _fields_ = [
                ("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char)),
            ]

        _crypt32 = ctypes.WinDLL("crypt32.dll", use_last_error=True)
        _kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)

        _crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB),   # pDataIn
            ctypes.c_wchar_p,             # szDataDescr
            ctypes.POINTER(_DATA_BLOB),   # pOptionalEntropy
            ctypes.c_void_p,              # pvReserved
            ctypes.c_void_p,              # pPromptStruct
            wintypes.DWORD,               # dwFlags
            ctypes.POINTER(_DATA_BLOB),   # pDataOut
        ]
        _crypt32.CryptProtectData.restype = wintypes.BOOL

        _crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB),
            ctypes.POINTER(ctypes.c_wchar_p),
            ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DATA_BLOB),
        ]
        _crypt32.CryptUnprotectData.restype = wintypes.BOOL

        _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        _kernel32.LocalFree.restype = ctypes.c_void_p

        _DPAPI_OK = True

    except Exception:
        _DPAPI_OK = False


CRYPTPROTECT_UI_FORBIDDEN = 0x01


def _dpapi_protect(raw: bytes) -> bytes:
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()

    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "workbuddy-copywriting",
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(raw: bytes) -> bytes:
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()

    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(out_blob.pbData)


# =========================================================
# 降级方案：机器码派生的字节混淆
# =========================================================

def _fallback_key() -> bytes:
    seed = f"{uuid.getnode()}|xuyang-copywriting-v1".encode("utf-8")
    return hashlib.sha256(seed).digest()


def _xor(data: bytes) -> bytes:
    key = _fallback_key()
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


# =========================================================
# 对外接口
# =========================================================

def is_secure(cipher: str = None) -> bool:
    """是否处于 DPAPI 安全模式。传入已保存密文时，按实际存储前缀判断是否真正经过 DPAPI 加密。"""
    if cipher:
        return str(cipher).startswith(PREFIX_DPAPI)
    return _DPAPI_OK


def protect(plain: str) -> str:
    """加密字符串，返回带前缀的 base64 密文。DPAPI 异常时写告警日志后再降级。"""
    if not plain:
        return ""
    raw = str(plain).encode("utf-8")

    if _DPAPI_OK:
        try:
            return PREFIX_DPAPI + base64.b64encode(_dpapi_protect(raw)).decode("ascii")
        except Exception as e:
            try:
                import logger
                logger.log_warning("[security] Windows DPAPI 加密失败，已降级为本地混淆存储：%s" % e)
            except Exception:
                pass

    return PREFIX_FALLBACK + base64.b64encode(_xor(raw)).decode("ascii")


def unprotect(cipher: str) -> str:
    """解密。任何异常都返回空串，避免因为解密失败导致程序起不来。"""
    if not cipher:
        return ""

    try:
        if cipher.startswith(PREFIX_DPAPI):
            if not _DPAPI_OK:
                return ""
            blob = base64.b64decode(cipher[len(PREFIX_DPAPI):])
            return _dpapi_unprotect(blob).decode("utf-8")

        if cipher.startswith(PREFIX_FALLBACK):
            blob = base64.b64decode(cipher[len(PREFIX_FALLBACK):])
            return _xor(blob).decode("utf-8")

        # 历史明文数据直接返回
        return cipher

    except Exception:
        return ""


def masked(plain: str) -> str:
    """把 Key 显示成 sk-xxxx****xxxxxxxx 的形式，用于界面回显。"""
    if not plain:
        return ""
    s = str(plain)
    if len(s) <= 10:
        return "*" * len(s)
    return f"{s[:6]}{'*' * 8}{s[-4:]}"
