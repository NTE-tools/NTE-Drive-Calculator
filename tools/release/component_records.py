# 共用件可直接用组件声明组装；Calc 专用件仍接收已签记录。
from pathlib import Path
import hashlib
import json

from src.integrations.components._component_records import (
    COMPONENT_SCHEMA, MIN_PRIVATE_VERSIONS, MIN_SHARED_VERSIONS, encode_records, read_records,
)


def component_claim(directory: Path, name: str, version: str, source_commit: str, capabilities) -> dict:
    if name not in MIN_SHARED_VERSIONS and name not in MIN_PRIVATE_VERSIONS:
        raise ValueError('unknown DLL role')
    path = directory / name
    if path.is_symlink() or not path.resolve().is_relative_to(directory.resolve()):
        raise ValueError('redirected component')
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    return dict(schema=COMPONENT_SCHEMA, path=name, version=version, source_commit=source_commit,
                size=path.stat().st_size, sha256=digest, host_protocol=1, plugin_contract=6,
                capture_protocol_version=1, capture_capabilities=sorted(set(capabilities)))


def assemble_manifest(directory: Path, proofs: list[dict], *, shared: bool) -> bytes:
    minimum = MIN_SHARED_VERSIONS if shared else MIN_PRIVATE_VERSIONS
    if shared:
        proofs = [
            {'payload': json.dumps(row, separators=(',', ':'))}
            if isinstance(row, dict) and row.get('schema') == COMPONENT_SCHEMA else row
            for row in proofs
        ]
    records = read_records({'components': proofs}, minimum)
    for name, record in records.items():
        claim = component_claim(directory, name, record.version, record.source_commit, record.capabilities)
        if not record.meets(minimum[name]) or record.identity != (claim['size'], claim['sha256']):
            raise ValueError(f'component does not match version or bytes: {name}')
    return encode_records(records, shared=shared)
