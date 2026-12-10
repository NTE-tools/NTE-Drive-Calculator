# 只按 Toolkit 已有市场公钥认证离线目录中一条共用整包，不访问网络。
from __future__ import annotations

from base64 import b64decode, b64encode
from dataclasses import dataclass
import json
import re
from types import MappingProxyType
from typing import TYPE_CHECKING, Mapping
from unicodedata import category

from src.integrations.components._shared_approval_signature import APPROVAL_SIGNATURE_BYTES, MAX_APPROVAL_PAYLOAD
from src.integrations.components.native_plugin_bundle import (
    HOT_PLUGIN_DEPLOYMENT_PATHS, TRAINING_DEPLOYMENT_PATHS,
)


if TYPE_CHECKING:
    from src.integrations.components._shared_approval_binding import AuthenticatedSharedApproval


MAX_MARKET_CATALOG = 128 * 1024
MAX_MARKET_ARCHIVE = 256 * 1024 * 1024
MAX_MARKET_MEMBER = 64 * 1024 * 1024
MARKET_COMMIT = re.compile(r'[0-9a-f]{40}\Z')
MARKET_SHA256 = re.compile(r'[0-9a-f]{64}\Z')
SIGNATURE_POLICY = 'calc-publisher-rsa3072-sha256-v1'
_MARKET_KEY_ID = 'official-2026-07'
# 来自 Toolkit 已有市场公钥，不使用证明文件或本机配置指定的公钥。
_MARKET_KEY = bytes.fromhex('b66d57e55f791a3e5dbd20406f150cd170c06ce304b5787d440fe7cf702e7e08')
_ARCHIVE_URL_PREFIX = 'https://dps.o-na-ni.com/mods/v3/packages/nte-shared-v6-'
_SEMVER = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
                     r'(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?'
                     r'(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?\Z')
SHARED_PROXY_PATHS = (*HOT_PLUGIN_DEPLOYMENT_PATHS.values(), *TRAINING_DEPLOYMENT_PATHS.values())
_SHARED_NAMES = frozenset(SHARED_PROXY_PATHS)
_SHARED_DLL_NAMES = frozenset(name for name in _SHARED_NAMES if name.endswith('.dll'))


@dataclass(frozen=True)
class VerifiedSharedMarketOffer:
    version: str
    source_commit: str
    archive_sha256: str | None
    archive_size: int | None
    members: Mapping[str, tuple[int, str]]
    approval_payload: bytes
    approval_signature: bytes
    component_approval: AuthenticatedSharedApproval | None = None

    @property
    def version_order(self) -> tuple:
        # 比较已验签的 UETools SemVer；构建元数据不表示较新版本。
        main, _, prerelease = self.version.split('+', 1)[0].partition('-')
        suffix = tuple((0, int(part)) if part.isdecimal() else (1, part) for part in prerelease.split('.'))
        return (*map(int, main.split('.')), not prerelease, suffix if prerelease else ())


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


def _authenticated_payload(raw: bytes) -> bytes:
    if not 0 < len(raw) <= MAX_MARKET_CATALOG:
        raise ValueError('market catalog size is outside the review limit')
    try:
        envelope = _object(raw.decode('utf-8'))
    except UnicodeDecodeError as error:
        raise ValueError('market catalog is not bounded UTF-8 JSON') from error
    payload = _utf8(envelope.get('payload'), limit=MAX_MARKET_CATALOG)
    entries = envelope.get('signatures')
    if not isinstance(entries, list) or any(
        not isinstance(entry, dict) or not isinstance(entry.get('key_id'), str)
        or not isinstance(entry.get('signature'), str) for entry in entries
    ):
        raise ValueError('market catalog signature list is invalid')
    matching = [entry['signature'] for entry in entries if entry['key_id'] == _MARKET_KEY_ID]
    if len(matching) != 1:
        raise ValueError('market catalog must carry one signature for the pinned market key')
    signature = _fixed_signature(matching[0], size=64)
    # 只在这一条可选的共用核验路径导入，不影响旧包检查或 Calc 启动。
    try:
        from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as error:
        raise ValueError('market signature verifier is unavailable') from error
    try:
        Ed25519PublicKey.from_public_bytes(_MARKET_KEY).verify(signature, payload)
    except (InvalidSignature, UnsupportedAlgorithm) as error:
        raise ValueError('market catalog did not verify under the pinned market key') from error
    return payload


def _sha256(value: object) -> str:
    if not isinstance(value, str) or not MARKET_SHA256.fullmatch(value):
        raise ValueError('invalid market archive or member SHA-256')
    return value


def _members(rows: object, *, names: frozenset[str] = _SHARED_NAMES) -> Mapping[str, tuple[int, str]]:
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
        if (type(size) is not int or not 0 < size <= MAX_MARKET_MEMBER
                or (path.endswith('.sig') and size != APPROVAL_SIGNATURE_BYTES)):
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


def parse_verified_shared_market_offer(raw: bytes) -> VerifiedSharedMarketOffer:
    """验证目录原文与共用条目绑定；不替代 Calc 证明或逐插件验签。"""
    payload = _object(_authenticated_payload(raw).decode('utf-8'))
    published = _utf8(payload.get('published_at'), limit=64).decode('utf-8')
    mods = payload.get('mods')
    if (type(payload.get('schema')) is not int or payload['schema'] not in {5, 6}
            or any(category(ch) == 'Cc' for ch in published) or not isinstance(mods, list) or not 1 <= len(mods) <= 64):
        raise ValueError('market catalog metadata is invalid')
    if 'shared_components' in payload:
        if payload['schema'] != 6 or 'shared_bundle' in payload or 'shared_compatibility_approval' in payload:
            raise ValueError('ambiguous market shared component proofs')
        return _parse_component_proof(payload['shared_components'])
    offer = payload.get('shared_bundle')
    if offer is None:
        raise ValueError('signed market catalog does not offer shared components')
    if (payload['schema'] != 6 or not isinstance(offer, dict)
            or offer.keys() != {'schema', 'version', 'source_commit', 'signature_policy', 'artifact', 'files'}
            or type(offer['schema']) is not int or offer['schema'] != 1 or offer['signature_policy'] != SIGNATURE_POLICY
            or not _valid_version(offer['version'])):
        raise ValueError('unsupported signed market shared offer')
    commit = offer['source_commit']
    artifact = offer['artifact']
    if not isinstance(commit, str) or not MARKET_COMMIT.fullmatch(commit) or commit == '0' * 40:
        raise ValueError('market offer must specify the full UETools commit')
    if (not isinstance(artifact, dict) or artifact.keys() != {'url', 'size', 'sha256'}
            or artifact['url'] != f"{_ARCHIVE_URL_PREFIX}{offer['version']}.zip"
            or type(artifact['size']) is not int or not 0 < artifact['size'] <= MAX_MARKET_ARCHIVE):
        raise ValueError('invalid market archive metadata')
    digest = _sha256(artifact['sha256'])
    members = _members(offer['files'])
    approval = payload.get('shared_compatibility_approval')
    if (not isinstance(approval, dict) or approval.keys() != {'archive_sha256', 'payload', 'signature'}
            or approval['archive_sha256'] != digest):
        raise ValueError('market catalog lacks an approval for this archive')
    return VerifiedSharedMarketOffer(
        offer['version'], commit, digest, artifact['size'], members, _utf8(approval['payload'], limit=MAX_APPROVAL_PAYLOAD),
        _fixed_signature(approval['signature'], size=APPROVAL_SIGNATURE_BYTES),
    )


def _parse_component_proof(proof: object) -> VerifiedSharedMarketOffer:
    from src.integrations.components._shared_approval_binding import authenticate_component_manifest

    if not isinstance(proof, dict) or proof.keys() != {'payload', 'signature'}:
        raise ValueError('invalid shared component proof')
    raw = _utf8(proof['payload'], limit=MAX_APPROVAL_PAYLOAD)
    signature = _fixed_signature(proof['signature'], size=APPROVAL_SIGNATURE_BYTES)
    signed, approval = authenticate_component_manifest(raw, signature)
    members = MappingProxyType({name: (fact['size'], fact['sha256']) for name, fact in signed['members'].items()})
    return VerifiedSharedMarketOffer(signed['version'], signed['source_commit'], None, None,
                                     members, raw, signature, approval)
