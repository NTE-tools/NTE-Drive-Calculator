# 共用证明必须同时绑定发布者、完整组件、宿主契约和实际客户端。
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import BinaryIO, Mapping

from src.integrations.components._shared_approval_signature import (
    APPROVAL_SCHEMA, MANIFEST_SCHEMA, verify_approval_signature, verify_manifest_signature,
)
from src.integrations.components._shared_market_offer import MARKET_SHA256 as _MARKET_SHA256, SIGNATURE_POLICY


_CHUNK_BYTES = 1024 * 1024
_REPARSE_POINT = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
_CLIENT_VERSION = re.compile(r'[0-9][0-9A-Za-z.+-]{0,63}\Z')
_MAX_CLIENT_EXECUTABLE = 4 * 1024 * 1024 * 1024
_CATALOG_ONLY_POLICY = 'calc-publisher-manifest-rsa3072-sha256-v1'
_SHARED_HOST_PROFILE = {
    'host_protocol': 1,
    'plugin_contract': 6,
    'signature_policy': SIGNATURE_POLICY,
}


@dataclass(frozen=True)
class ApprovalExpectation:
    source_commit: str
    archive_sha256: str
    members: Mapping[str, tuple[int, str]]
    capture_protocol_version: int | None
    capture_capabilities: frozenset[str]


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


def _unique_approval_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('approval payload has duplicate JSON fields')
    return fields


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


def _authenticated_approval_payload(raw: bytes, signature: bytes) -> tuple[dict, str]:
    if not verify_approval_signature(raw, signature):
        raise ValueError('approval signature did not verify under the pinned Calc publisher key')
    return _approval_payload(raw, APPROVAL_SCHEMA, {'source_commit', 'market_archive_sha256'})


def _approval_payload(raw: bytes, schema: str, identity_fields: set[str]) -> tuple[dict, str]:
    try:
        payload = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_approval_fields)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError('approval payload is not bounded UTF-8 JSON') from error
    if not isinstance(payload, dict) or set(payload) != {
        'schema', 'host', 'capture_protocol_version', 'capture_capabilities', 'members', 'clients', *identity_fields,
    } or payload['schema'] != schema:
        raise ValueError('unsupported approval payload schema')
    return payload, hashlib.sha256(raw).hexdigest()


def _client_executable_sha256(executable: Path) -> str:
    observed = _plain(executable)
    if executable.suffix.casefold() != '.exe' or not 0 < observed.st_size <= _MAX_CLIENT_EXECUTABLE:
        raise ValueError('expected a bounded reviewed client executable, not an installer archive')
    with executable.open('rb') as stream:
        before = os.fstat(stream.fileno())
        if not os.path.samestat(observed, before) or observed.st_size != before.st_size:
            raise ValueError('reviewed client executable was replaced before reading')
        digest = _bounded_digest(stream, before.st_size)
        after = os.fstat(stream.fileno())
        if (digest is None or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
                or not os.path.samestat(after, _plain(executable))):
            raise ValueError('reviewed client executable changed while being read')
    return digest


def _client_execution_identity(client: tuple[str, Path] | tuple[str, Path, Path]) -> tuple[str, ...]:
    version, *executables = client
    if not _CLIENT_VERSION.fullmatch(version):
        raise ValueError('expected the reviewed client version')
    return (version, *(_client_executable_sha256(executable) for executable in executables))


@dataclass(frozen=True)
class AuthenticatedSharedApproval:
    digest: str
    protocol_version: int
    capabilities: frozenset[str]
    calc_builds: frozenset[tuple[str, ...]]
    toolkit_builds: frozenset[tuple[str, ...]]



def authenticate_shared_approval(
    proof: tuple[bytes, bytes], *, source_commit: str, archive_sha256: str, members: Mapping[str, tuple[int, str]],
) -> AuthenticatedSharedApproval:
    """核对签名与整套绑定；不接触本机客户端，也不决定能否换套。"""
    payload, digest = _authenticated_approval_payload(*proof)
    if payload['source_commit'] != source_commit or payload['market_archive_sha256'] != archive_sha256:
        raise ValueError('approval covers a different source or market archive')
    return _approval_claims(payload, digest, members, SIGNATURE_POLICY)


def authenticate_component_manifest(raw: bytes, signature: bytes) -> tuple[dict, AuthenticatedSharedApproval]:
    """验发布者原文后才读取四个角色。清单不引用组件归档。"""
    from src.integrations.components._shared_market_offer import _SHARED_DLL_NAMES, _members, _valid_version

    if not verify_manifest_signature(raw, signature):
        raise ValueError('component manifest signature did not verify')
    payload, digest = _approval_payload(raw, MANIFEST_SCHEMA, {'version', 'source_commit'})
    if not _valid_version(payload['version']):
        raise ValueError('invalid shared manifest version')
    if not isinstance(payload['source_commit'], str) or not re.fullmatch(r'[0-9a-f]{40}', payload['source_commit']) \
            or payload['source_commit'] == '0' * 40:
        raise ValueError('invalid shared manifest source')
    signed = payload['members']
    if not isinstance(signed, dict) or signed.keys() != _SHARED_DLL_NAMES or any(
        not isinstance(fact, dict) or fact.keys() != {'size', 'sha256'} for fact in signed.values()
    ):
        raise ValueError('manifest must name exactly the four shared DLLs')
    members = _members([{'path': name, **fact} for name, fact in signed.items()], names=_SHARED_DLL_NAMES)
    return payload, _approval_claims(payload, digest, members, _CATALOG_ONLY_POLICY)


def _approval_claims(
    payload: dict, digest: str, members: Mapping[str, tuple[int, str]], signature_policy: str,
) -> AuthenticatedSharedApproval:
    host = payload['host']
    protocol = payload['capture_protocol_version']
    if (host != {**_SHARED_HOST_PROFILE, 'signature_policy': signature_policy}
            or type(host['host_protocol']) is not int or type(host['plugin_contract']) is not int
            or type(protocol) is not int):
        raise ValueError('approval covers different host, protocol or capability declarations')
    capabilities = payload['capture_capabilities']
    if (not isinstance(capabilities, list) or any(not isinstance(value, str) for value in capabilities)
            or capabilities != sorted(set(capabilities))):
        raise ValueError('approval covers different host, protocol or capability declarations')
    signed_members = payload['members']
    if not isinstance(signed_members, dict) or signed_members.keys() != members.keys() or any(
        signed_members[name] != {'size': size, 'sha256': sha256} or type(signed_members[name]['size']) is not int
        for name, (size, sha256) in members.items()
    ):
        raise ValueError('approval does not cover the exact component sizes and bytes')
    clients = payload['clients']
    if not isinstance(clients, dict) or clients.keys() != {'calc', 'toolkit'}:
        raise ValueError('approval must list both clients')
    return AuthenticatedSharedApproval(
        digest, protocol, frozenset(capabilities),
        _approved_builds(clients['calc'], ('version', 'desktop_sha256', 'core_sha256')),
        _approved_builds(clients['toolkit'], ('version', 'desktop_sha256')),
    )


def _approved_builds(entries: object, fields: tuple[str, ...]) -> frozenset[tuple[str, ...]]:
    # 运行时会重算客户端身份；外层安装器或压缩包的哈希不参与匹配。
    approved: set[tuple[str, ...]] = set()
    if not isinstance(entries, list) or not 1 <= len(entries) <= 32:
        raise ValueError('approval must list explicit reviewed client builds')
    for entry in entries:
        if not isinstance(entry, dict) or entry.keys() != set(fields):
            raise ValueError('invalid approved client build')
        version, *hashes = (entry[field] for field in fields)
        identity = (version, *hashes)
        if (not isinstance(version, str) or not _CLIENT_VERSION.fullmatch(version)
                or any(not isinstance(value, str) or not _MARKET_SHA256.fullmatch(value) for value in hashes)
                or identity in approved):
            raise ValueError('invalid or duplicate approved client build')
        approved.add(identity)
    return frozenset(approved)


def match_signed_approval(
    proof: tuple[bytes, bytes], expected: ApprovalExpectation,
    calc_client: tuple[str, Path, Path], toolkit_client: tuple[str, Path] | None = None, *,
    allow_more_capabilities: bool = False, expected_calc_core_sha256: str | None = None,
    required_toolkit_builds: frozenset[tuple[str, ...]] = frozenset(),
) -> str:
    """核对本客户端、目标整套与换套时仍需保留的已签 Toolkit 构建。"""
    approval = authenticate_shared_approval(
        proof, source_commit=expected.source_commit, archive_sha256=expected.archive_sha256, members=expected.members,
    )
    if approval.protocol_version != expected.capture_protocol_version or not (
        expected.capture_capabilities <= approval.capabilities if allow_more_capabilities
        else expected.capture_capabilities == approval.capabilities
    ):
        raise ValueError('approval covers different host, protocol or capability declarations')
    return match_component_clients(
        approval, calc_client, toolkit_client, expected_calc_core_sha256=expected_calc_core_sha256,
        required_toolkit_builds=required_toolkit_builds,
    )


def match_component_clients(
    approval: AuthenticatedSharedApproval,
    calc_client: tuple[str, Path, Path], toolkit_client: tuple[str, Path] | None,
    *, expected_calc_core_sha256: str | None,
    required_toolkit_builds: frozenset[tuple[str, ...]] = frozenset(),
) -> str:
    calc = _client_execution_identity(calc_client)
    if expected_calc_core_sha256 is not None and calc[-1] != expected_calc_core_sha256:
        raise ValueError('executed capture Core does not match the verified Calc bundle')
    if calc not in approval.calc_builds:
        raise ValueError('approval does not cover the selected calc client build')
    if toolkit_client is not None and _client_execution_identity(toolkit_client) not in approval.toolkit_builds:
        raise ValueError('approval does not cover the selected toolkit client build')
    if not required_toolkit_builds <= approval.toolkit_builds:
        raise ValueError('approval omits a previously approved Toolkit build for this installed shared set')
    return approval.digest
