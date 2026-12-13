# 核验只授权 Calc 两个 V6 专用插件的发布者清单。
from __future__ import annotations

import hashlib
from pathlib import Path


CALC_PRIVATE_MANIFEST_NAME = '.nte-calc-plugins.json'
CALC_PRIVATE_MANIFEST_ROLE = 'calc_private_manifest'
CALC_PRIVATE_PLUGIN_PATHS = ('plugins/NTE_PluginHUD.dll', 'plugins/NTE_PluginPerformance.dll')
CALC_PRIVATE_MANIFEST_LIMIT = 128 * 1024
_NATIVE_IMAGE_LIMIT = 64 * 1024 * 1024
_HOST_MARKER = b'NTE_CALC_PRIVATE_PLUGIN_MANIFEST_HOST_V1\0'


def read_calc_private_manifest(path: Path) -> bytes:
    from src.integrations.components._shared_approval_binding import read_bounded_proof_file

    return read_bounded_proof_file(path, limit=CALC_PRIVATE_MANIFEST_LIMIT)


def authenticate_calc_private_manifest(raw: bytes) -> dict[str, tuple[int, str]]:
    return private_manifest_details(raw)[0]


def private_manifest_details(raw: bytes):
    """先验发布者原文，再把权限限制为两个确切的 DLL 且只认 V6。"""
    from src.integrations.components._component_records import MIN_PRIVATE_VERSIONS, read_records
    from src.integrations.components._shared_market_offer import _object

    try:
        if not 0 < len(raw) <= CALC_PRIVATE_MANIFEST_LIMIT:
            raise ValueError('Calc private manifest size')
        records = read_records(_object(raw.decode('utf-8')), MIN_PRIVATE_VERSIONS)
        return {path: r.identity for path, r in records.items()}, records
    except (UnicodeError, RecursionError) as error:
        raise ValueError('malformed Calc private proof') from error


def authenticated_host_supports_private_manifest(
    path: Path, expected: tuple[int, str],
) -> bool:
    """从同一批已验哈希的宿主字节判断能力，不启动 DLL，也不改共用清单格式。"""
    from src.integrations.components._shared_approval_binding import read_bounded_proof_file

    size, digest = expected
    if not 0 < size <= _NATIVE_IMAGE_LIMIT:
        return False
    data = read_bounded_proof_file(path, limit=size, exact_size=True)
    return (_HOST_MARKER in data and b'nte.component/1\n' in data
            and hashlib.sha256(data).hexdigest() == digest)
