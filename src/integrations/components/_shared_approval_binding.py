# 共用组件清单和实际文件的只读核对；不借用任一客户端的构建哈希。
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat
from typing import BinaryIO, Mapping

from src.integrations.components._component_records import ComponentRecord, MIN_SHARED_VERSIONS, read_records

_CHUNK_BYTES = 1024 * 1024
_REPARSE_POINT = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)


def _plain(path: Path, *, directory: bool = False) -> os.stat_result:
    info = path.lstat()
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not valid or getattr(info, 'st_file_attributes', 0) & _REPARSE_POINT:
        raise ValueError('staging member is not a plain directory or file')
    return info


def _bounded_digest(stream: BinaryIO, size: int) -> str | None:
    checksum = hashlib.sha256()
    while size:
        chunk = stream.read(min(size, _CHUNK_BYTES))
        if not chunk:
            return None
        checksum.update(chunk)
        size -= len(chunk)
    return None if stream.read(1) else checksum.hexdigest()



def read_bounded_proof_file(path: Path, *, limit: int, exact_size: bool = False) -> bytes:
    observed = _plain(path)
    if not 0 < observed.st_size <= limit or (exact_size and observed.st_size != limit):
        raise ValueError('approval input size is outside the review limit')
    with path.open('rb') as stream:
        before = os.fstat(stream.fileno())
        if not os.path.samestat(observed, before) or before.st_size != observed.st_size:
            raise ValueError('approval input was replaced before reading')
        raw = stream.read(before.st_size + 1)
        after = os.fstat(stream.fileno())
        if (len(raw) != before.st_size or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
                or not os.path.samestat(after, _plain(path))):
            raise ValueError('approval input changed while being read')
    return raw


def calc_shared_version_order(value: str) -> tuple:
    """共用组件按 SemVer 比较，构建元数据不算升级。"""
    main, _, prerelease = value.split('+', 1)[0].partition('-')
    suffix = tuple((0, int(part)) if part.isdecimal() else (1, part) for part in prerelease.split('.'))
    return (*map(int, main.split('.')), not prerelease, suffix if prerelease else ())


@dataclass(frozen=True)
class CalcSharedManifest:
    protocol_version: int
    capabilities: frozenset[str]
    members: Mapping[str, tuple[int, str]]
    records: Mapping[str, ComponentRecord]


def authenticate_calc_shared_manifest(envelope: bytes) -> CalcSharedManifest:
    """读取四件独立声明；本地共用声明不证明来源，不采信外层字段的哈希或能力。"""
    from src.integrations.components._shared_market_offer import MAX_MARKET_CATALOG, _object, _utf8

    if not 0 < len(envelope) <= MAX_MARKET_CATALOG:
        raise ValueError('shared manifest envelope size')
    outer = _object(envelope.decode('utf-8'))
    container = _object(_utf8(outer.get('payload'), limit=MAX_MARKET_CATALOG).decode('utf-8'))
    proof = container.get('shared_components')
    if (type(container.get('schema')) is not int or container['schema'] != 6
            or {'shared_bundle', 'shared_compatibility_approval'} & container.keys()
            or not isinstance(proof, dict)):
        raise ValueError('invalid Calc shared manifest envelope')
    records = read_records(proof, MIN_SHARED_VERSIONS)
    return CalcSharedManifest(
        1, frozenset().union(*(r.capabilities for r in records.values())),
        {path: r.identity for path, r in records.items()}, records,
    )
