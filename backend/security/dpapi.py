"""Windows DPAPI local-user secret encryption via pure-stdlib ctypes."""

from __future__ import annotations

import base64
import ctypes
import logging
import os
from typing import Any

logger = logging.getLogger("ai_pulse.security.dpapi")

DPAPI_PREFIX = "dpapi:v1:"
CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


_WIN32_APIS: tuple[Any, Any] | None = None
_WIN32_PROBED = False


def _get_win32_apis() -> tuple[Any, Any] | None:
    """Lazily load and configure crypt32 & kernel32 with strict x64-safe argtypes/restypes."""
    global _WIN32_APIS, _WIN32_PROBED
    if _WIN32_PROBED:
        return _WIN32_APIS
    _WIN32_PROBED = True

    if os.name != "nt":
        _WIN32_APIS = None
        return None

    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        blob_ptr = ctypes.POINTER(_DATA_BLOB)

        crypt32.CryptProtectData.argtypes = [
            blob_ptr,            # pDataIn
            ctypes.c_wchar_p,    # szDataDescr
            blob_ptr,            # pOptionalEntropy
            ctypes.c_void_p,     # pvReserved
            ctypes.c_void_p,     # pPromptStruct
            ctypes.c_uint32,     # dwFlags
            blob_ptr,            # pDataOut
        ]
        crypt32.CryptProtectData.restype = ctypes.c_int

        crypt32.CryptUnprotectData.argtypes = [
            blob_ptr,                           # pDataIn
            ctypes.POINTER(ctypes.c_wchar_p),   # ppszDataDescr
            blob_ptr,                           # pOptionalEntropy
            ctypes.c_void_p,                    # pvReserved
            ctypes.c_void_p,                    # pPromptStruct
            ctypes.c_uint32,                    # dwFlags
            blob_ptr,                           # pDataOut
        ]
        crypt32.CryptUnprotectData.restype = ctypes.c_int

        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        _WIN32_APIS = (crypt32, kernel32)
    except Exception as exc:
        logger.warning("Windows DPAPI unavailable: %s", exc)
        _WIN32_APIS = None

    return _WIN32_APIS


def is_dpapi_supported() -> bool:
    """Return True only on Windows when crypt32.dll DPAPI functions are available."""
    if os.name != "nt":
        return False
    return _get_win32_apis() is not None


def is_dpapi_blob(value: Any) -> bool:
    """Return True when value is a DPAPI-encrypted string prefixed with DPAPI_PREFIX."""
    return isinstance(value, str) and value.startswith(DPAPI_PREFIX)


def protect_secret(plaintext: str) -> str:
    """Encrypt a plaintext secret with Windows DPAPI (CurrentUser scope).

    - Empty/whitespace -> returns ""
    - Already a DPAPI blob -> returns as-is (idempotent)
    - Non-Windows / unsupported -> returns plaintext unchanged
    """
    if not isinstance(plaintext, str):
        return ""
    cleaned = plaintext.strip()
    if not cleaned:
        return ""
    if is_dpapi_blob(cleaned):
        return cleaned
    if not is_dpapi_supported():
        return cleaned

    apis = _get_win32_apis()
    if apis is None:
        return cleaned
    crypt32, kernel32 = apis

    raw = cleaned.encode("utf-8")
    in_buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()

    try:
        ok = crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            "AI-Pulse",
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
        if not ok:
            err_code = ctypes.get_last_error()
            logger.warning("DPAPI CryptProtectData failed (winerr=%s); keeping plaintext", err_code)
            return cleaned

        if not out_blob.pbData or out_blob.cbData == 0:
            logger.warning("DPAPI CryptProtectData returned empty buffer; keeping plaintext")
            return cleaned

        cipher_bytes = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        encoded = base64.b64encode(cipher_bytes).decode("ascii")
        return f"{DPAPI_PREFIX}{encoded}"
    except Exception as exc:
        logger.warning("DPAPI protect_secret failed (%s); keeping plaintext", type(exc).__name__)
        return cleaned
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))
        ctypes.memset(in_buf, 0, len(raw))


def unprotect_secret(value: str) -> str:
    """Decrypt a DPAPI-protected secret, transparently passing through legacy plaintext values.

    - Empty -> returns ""
    - Non-DPAPI string -> returns value unchanged (100% backward compatibility)
    - DPAPI blob on unsupported OS or corrupt/wrong-user blob -> logs warning and returns ""
    """
    if not isinstance(value, str) or not value:
        return ""
    if not is_dpapi_blob(value):
        return value
    if not is_dpapi_supported():
        logger.warning("DPAPI secret found in settings but DPAPI is unsupported on this OS; returning empty string")
        return ""

    apis = _get_win32_apis()
    if apis is None:
        logger.warning("DPAPI secret found in settings but crypt32 is unavailable; returning empty string")
        return ""
    crypt32, kernel32 = apis

    payload = value[len(DPAPI_PREFIX):].strip()
    if not payload:
        return ""
    try:
        cipher_bytes = base64.b64decode(payload, validate=True)
    except Exception:
        logger.warning("Malformed base64 payload in DPAPI secret; returning empty string")
        return ""

    if not cipher_bytes:
        return ""

    in_buf = ctypes.create_string_buffer(cipher_bytes, len(cipher_bytes))
    in_blob = _DATA_BLOB(len(cipher_bytes), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()

    try:
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
        if not ok:
            err_code = ctypes.get_last_error()
            logger.warning(
                "DPAPI CryptUnprotectData failed (winerr=%s; settings may be from another Windows user/machine); returning empty string",
                err_code,
            )
            return ""

        if not out_blob.pbData or out_blob.cbData == 0:
            return ""

        plain_bytes = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return plain_bytes.decode("utf-8")
    except UnicodeDecodeError:
        logger.warning("DPAPI decrypted payload is not valid UTF-8; returning empty string")
        return ""
    except Exception as exc:
        logger.warning("DPAPI unprotect_secret failed (%s); returning empty string", type(exc).__name__)
        return ""
    finally:
        if out_blob.pbData:
            if out_blob.cbData > 0:
                ctypes.memset(out_blob.pbData, 0, out_blob.cbData)
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))
