# 使用 Calc 共用套发布者公钥核验兼容证明，独立于逐插件签名。
from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import sys


APPROVAL_SCHEMA = 'nte.shared-component-approval/1'
MANIFEST_SCHEMA = 'nte.shared-component-approval/2'
MAX_APPROVAL_PAYLOAD = 64 * 1024
APPROVAL_SIGNATURE_BYTES = 384
_SYSTEM32 = 0x00000800  # LOAD_LIBRARY_SEARCH_SYSTEM32
_PKCS1 = 0x00000002  # BCRYPT_PAD_PKCS1

# 与 UETools 的 calc_shared_v6_publisher_key.h 同一公钥；不改变旧插件或市场验签。
_CALC_PUBLISHER_KEY = bytes.fromhex(
    '52534131000c000003000000800100000000000000000000010001c6fb8f7b5d0728647a40107f4b723c'
    '895ce602fde1ad93130b7db64c531cc868a9d994cf65961316b3660ca2f39b479d110ac5c3d0f9bc9157'
    '73de06872105a2faee9183b3be7a2e692e49659712525a2537dbc4201aa2e455dca62fe0b351c14288bd'
    '89b1ae7c6383d4d8416d4f084125989e4940cdbd9b3700f7925f4683e6d960c288e92d174f8caa572491'
    '25f50ef2083af0f94afbde092d11a4a6e66e2b32e5e8f1b6b3800a44695c4c35449b957ca7c0d4b0f6d8'
    'e3e917a6ff15cd06ee51214a6f74c97d9a67f9ec00944f97b1b800f3111acd2bbcea6bb32bc28cfca81e'
    'd05f5766d55519f9fb1b64ec51f8ddc596fd29fd9fd0d79dcfd01f1d0240c7d44943fb71252801df08e6'
    '515fca74ff3d28053e143ecad49a9f01632403c981e7c64a4d8fbfb1b6169b39c052423bdc9d0813c1f0'
    '9bf74fa6128c9d364c4a2e90f53b69d6d0912604f2af6f57c9b566eb7ac7ff2e50a5763ff61f33cd8008'
    'd626a0a5a334ba7a62bef15531ed78f789f585ed1a2dbba48effe384675d351531'
)


class _Pkcs1Padding(ctypes.Structure):
    _fields_ = [('algorithm', wintypes.LPCWSTR)]


def _cng_verify(digest: bytes, signature: bytes) -> bool:
    bcrypt = ctypes.WinDLL('bcrypt.dll', winmode=_SYSTEM32)
    handle = wintypes.HANDLE
    size = wintypes.ULONG
    address = ctypes.c_void_p
    for name, arguments in (
        ('BCryptOpenAlgorithmProvider', (ctypes.POINTER(handle), wintypes.LPCWSTR, wintypes.LPCWSTR, size)),
        ('BCryptImportKeyPair', (handle, handle, wintypes.LPCWSTR, ctypes.POINTER(handle), address, size, size)),
        ('BCryptVerifySignature', (handle, ctypes.POINTER(_Pkcs1Padding), address, size, address, size, size)),
        ('BCryptDestroyKey', (handle,)),
        ('BCryptCloseAlgorithmProvider', (handle, size)),
    ):
        method = getattr(bcrypt, name)
        method.argtypes = arguments
        method.restype = ctypes.c_long  # NTSTATUS

    provider = handle()
    if bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(provider), 'RSA', None, 0) != 0:
        return False
    try:
        key = handle()
        blob = ctypes.create_string_buffer(_CALC_PUBLISHER_KEY, len(_CALC_PUBLISHER_KEY))
        if bcrypt.BCryptImportKeyPair(provider, None, 'RSAPUBLICBLOB', ctypes.byref(key), blob, len(blob), 0) != 0:
            return False
        try:
            padding = _Pkcs1Padding('SHA256')
            hashed = ctypes.create_string_buffer(digest, len(digest))
            detached = ctypes.create_string_buffer(signature, len(signature))
            return bcrypt.BCryptVerifySignature(
                key, ctypes.byref(padding), hashed, len(hashed), detached, len(detached), _PKCS1,
            ) == 0
        finally:
            bcrypt.BCryptDestroyKey(key)
    finally:
        bcrypt.BCryptCloseAlgorithmProvider(provider, 0)


def verify_approval_signature(payload: bytes, signature: bytes) -> bool:
    """只认证原始字节和旧证明用途，不改变旧签名口径。"""
    return _verify_publisher_signature(APPROVAL_SCHEMA, payload, signature)


def verify_manifest_signature(payload: bytes, signature: bytes) -> bool:
    """清单签名使用独立用途前缀，旧审批和插件签名不能跨用途使用。"""
    return _verify_publisher_signature(MANIFEST_SCHEMA, payload, signature)


def _verify_publisher_signature(schema: str, payload: bytes, signature: bytes) -> bool:
    if (sys.platform != 'win32' or not 0 < len(payload) <= MAX_APPROVAL_PAYLOAD
            or len(signature) != APPROVAL_SIGNATURE_BYTES):
        return False
    # 用途前缀绑定原文，不通过 JSON 重排、解析外部摘要或尝试其他签名策略补救。
    digest = hashlib.sha256((schema + '\n').encode('ascii') + payload).digest()
    try:
        return _cng_verify(digest, signature)
    except (OSError, AttributeError):
        return False
