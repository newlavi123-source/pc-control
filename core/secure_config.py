"""Protect local credentials with the current Windows user's DPAPI key.

Plaintext configurations remain readable for migration. Writes on Windows always
protect secrets; decryption failures never fall back to an empty password.
"""
from __future__ import annotations

import base64
import copy
import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path

PREFIX = "dpapi:v1:"
SECRET_FIELDS = ("token", "relay_token")


class CredentialStorageError(RuntimeError):
    """Credentials cannot be accessed under the current Windows account."""


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(data: bytes, decrypt: bool = False) -> bytes:
    if os.name != "nt":
        raise CredentialStorageError("Windows is required to open protected credentials")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    fn.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    incoming = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    outgoing = _Blob()
    # CRYPTPROTECT_UI_FORBIDDEN; deliberately omit LOCAL_MACHINE scope.
    if not fn(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing)):
        raise CredentialStorageError("Cannot access protected credentials with this Windows account")
    try:
        return ctypes.string_at(outgoing.data, outgoing.size)
    finally:
        kernel.LocalFree(outgoing.data)


def decode_config(data: dict) -> dict:
    result = copy.deepcopy(data)
    for key in SECRET_FIELDS:
        value = result.get(key)
        if isinstance(value, str) and value.startswith(PREFIX):
            try:
                raw = base64.b64decode(value[len(PREFIX):], validate=True)
                result[key] = _dpapi(raw, decrypt=True).decode("utf-8")
            except (ValueError, UnicodeError) as exc:
                raise CredentialStorageError("Protected credentials are damaged") from exc
    return result


def encode_config(data: dict) -> dict:
    result = copy.deepcopy(data)
    for key in SECRET_FIELDS:
        value = result.get(key)
        if os.name == "nt" and isinstance(value, str) and value:
            if value.startswith(PREFIX):
                # Validate, rather than silently preserving an unreadable secret.
                decode_config({key: value})
            else:
                result[key] = PREFIX + base64.b64encode(_dpapi(value.encode("utf-8"))).decode("ascii")
    return result


def read_config(path: Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("config.json must contain a JSON object")
    return decode_config(data)
