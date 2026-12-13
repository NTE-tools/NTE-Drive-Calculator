# 共用和专用清单的有界 JSON、签名编码、文件身份及版本字段校验。
from __future__ import annotations

from base64 import b64decode, b64encode
import json
import re
from types import MappingProxyType
from typing import Mapping

from src.integrations.components._component_records import MIN_SHARED_VERSIONS

MAX_MARKET_CATALOG = 128 * 1024
MAX_MARKET_ARCHIVE = 256 * 1024 * 1024
MAX_MARKET_MEMBER = 64 * 1024 * 1024
MARKET_SHA256 = re.compile(r'[0-9a-f]{64}\Z')
_SEMVER = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
                     r'(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?'
                     r'(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?\Z')
SHARED_PROXY_PATHS = tuple(MIN_SHARED_VERSIONS)
_SHARED_DLL_NAMES = frozenset(SHARED_PROXY_PATHS)


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('market catalog has duplicate JSON fields')
    return fields


def _invalid_constant(_value):
    raise ValueError('market catalog has a non-JSON constant')


def _object(raw: str) -> dict:
    try:
        data = json.loads(raw, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError('market catalog is not bounded UTF-8 JSON') from error
    if not isinstance(data, dict):
        raise ValueError('market catalog object expected')
    return data


def _utf8(value: object, *, limit: int) -> bytes:
    if not isinstance(value, str):
        raise ValueError('market signed text field is missing')
    try:
        raw = value.encode('utf-8')
    except UnicodeError as error:
        raise ValueError('market signed text must be UTF-8') from error
    if not 0 < len(raw) <= limit:
        raise ValueError('market signed text size is outside the review limit')
    return raw


def _fixed_signature(value: object, *, size: int) -> bytes:
    if not isinstance(value, str) or len(value) != 4 * ((size + 2) // 3):
        raise ValueError('invalid market signature field length')
    try:
        raw = b64decode(value, validate=True)
    except ValueError as error:
        raise ValueError('invalid market signature field encoding') from error
    if len(raw) != size or b64encode(raw).decode('ascii') != value:
        raise ValueError('invalid market signature field encoding')
    return raw


def _sha256(value: object) -> str:
    if not isinstance(value, str) or not MARKET_SHA256.fullmatch(value):
        raise ValueError('invalid market archive or member SHA-256')
    return value


def _members(rows: object, *, names: frozenset[str] = _SHARED_DLL_NAMES) -> Mapping[str, tuple[int, str]]:
    if not isinstance(rows, list) or len(rows) != len(names):
        raise ValueError('market offer must name the exact shared component set')
    result = {}
    total = 0
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {'path', 'size', 'sha256'}:
            raise ValueError('invalid market member record')
        path, size = row['path'], row['size']
        if not isinstance(path, str) or path not in names or path in result:
            raise ValueError('noncanonical or duplicate market member path')
        if type(size) is not int or not 0 < size <= MAX_MARKET_MEMBER:
            raise ValueError('invalid market member size')
        result[path] = (size, _sha256(row['sha256']))
        total += size
    if total > MAX_MARKET_ARCHIVE:
        raise ValueError('market members exceed the size limit')
    return MappingProxyType(result)


def _valid_version(value: object) -> bool:
    match = _SEMVER.fullmatch(value) if isinstance(value, str) and len(value) <= 128 else None
    if match is None or any(int(part) >= 2 ** 64 for part in match.groups()[:3]):
        return False
    return all(not (part.isdecimal() and len(part) > 1 and part.startswith('0'))
               for part in (match[4] or '').split('.'))
