# 本机全局更新凭据存储：使用 Windows DPAPI 非明文持久化，不随账号切换或导出。
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
from threading import RLock

from src.integrations.preferences.json_store import MAX_PREFERENCES_BYTES, PreferencesError, atomic_bytes, decode_json


_CREDENTIAL_KEYS = frozenset({"mirror_cdk", "sponsor_key"})
_ENTROPY = b"NTE-Drive-Calc:update-credentials:v1"
_DPAPI_PREFIX = "dpapi:v1:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _protect_bytes(raw: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DataBlob(len(raw), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    ent_buf = ctypes.create_string_buffer(_ENTROPY, len(_ENTROPY))
    ent_blob = _DataBlob(len(_ENTROPY), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DataBlob()
    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    ):
        raise OSError("DPAPI protect failed")  # ui-text: internal
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _unprotect_bytes(raw: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DataBlob(len(raw), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    ent_buf = ctypes.create_string_buffer(_ENTROPY, len(_ENTROPY))
    ent_blob = _DataBlob(len(_ENTROPY), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DataBlob()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    ):
        raise OSError("DPAPI unprotect failed")  # ui-text: internal
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _encode_secret(text: str) -> str:
    cipher = _protect_bytes(text.encode("utf-8"))
    return _DPAPI_PREFIX + base64.b64encode(cipher).decode("ascii")


def _decode_secret(token: object) -> str:
    if not isinstance(token, str) or not token.startswith(_DPAPI_PREFIX):
        return ""
    try:
        cipher = base64.b64decode(token[len(_DPAPI_PREFIX):].encode("ascii"), validate=True)
        return _unprotect_bytes(cipher).decode("utf-8").strip()
    except (ValueError, UnicodeError, OSError):
        return ""


class UpdateCredentialsStore:
    """管理本机全局更新凭据（Mirror CDK / 赞助 Key），磁盘仅存 DPAPI 密文。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()
        self._lock = RLock()

    def _read_entries(self) -> dict[str, str]:
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(MAX_PREFERENCES_BYTES + 1)
        except FileNotFoundError:
            return {}
        except OSError:
            return {}
        if len(raw) > MAX_PREFERENCES_BYTES:
            return {}
        try:
            parsed = decode_json(raw)
        except PreferencesError:
            return {}
        if not isinstance(parsed, dict) or parsed.get("format_version") != 1:
            return {}
        entries = parsed.get("entries")
        if not isinstance(entries, dict):
            return {}
        return {
            key: value
            for key, value in entries.items()
            if key in _CREDENTIAL_KEYS and isinstance(value, str) and value.startswith(_DPAPI_PREFIX)
        }

    def load_all(self) -> dict[str, str]:
        with self._lock:
            entries = self._read_entries()
            return {key: _decode_secret(entries.get(key)) for key in sorted(_CREDENTIAL_KEYS)}

    def get(self, key: str) -> str:
        if key not in _CREDENTIAL_KEYS:
            raise ValueError(f"unsupported credential key: {key}")  # ui-text: internal
        with self._lock:
            return _decode_secret(self._read_entries().get(key))

    def set(self, key: str, value: str) -> str:
        if key not in _CREDENTIAL_KEYS:
            raise ValueError(f"unsupported credential key: {key}")  # ui-text: internal
        cleaned = str(value or "").strip()
        with self._lock:
            entries = self._read_entries()
            if cleaned:
                entries[key] = _encode_secret(cleaned)
            else:
                entries.pop(key, None)
            payload = {"format_version": 1, "entries": dict(sorted(entries.items()))}
            data = (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
            if len(data) > MAX_PREFERENCES_BYTES:
                raise PreferencesError("too_large")
            atomic_bytes(self.path, data)
            return cleaned

    def migrate_legacy_mirror_cdk(self, legacy_cdk: str) -> bool:
        """若本机全局尚无 Mirror CDK 且旧账号设置中有值，则一次性迁移为非明文保存。"""
        cleaned = str(legacy_cdk or "").strip()
        if not cleaned:
            return False
        with self._lock:
            if self.get("mirror_cdk"):
                return False
            self.set("mirror_cdk", cleaned)
            return True
