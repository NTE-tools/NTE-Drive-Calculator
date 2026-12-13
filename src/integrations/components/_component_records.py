# 共用件逐个绑定版本、接口与文件摘要；仅专用件仍需发布者签名。
from __future__ import annotations

from dataclasses import dataclass
import json
import re

from src.integrations.components._shared_approval_signature import (
    APPROVAL_SIGNATURE_BYTES, MAX_APPROVAL_PAYLOAD, _verify_publisher_signature,
)

COMPONENT_SCHEMA = 'nte.component/1'
MIN_SHARED_VERSIONS = {
    'd3d12.dll': '6.1.1',
    'plugins/NTE_PluginCombat.dll': '6.1.0',
    'plugins/NTE_PluginUser.dll': '6.1.0',
    'plugins/NTE_PluginTraining.dll': '6.1.0',
}
MIN_PRIVATE_VERSIONS = {
    'plugins/NTE_PluginHUD.dll': '6.1.0',
    'plugins/NTE_PluginPerformance.dll': '6.1.0',
}


@dataclass(frozen=True)
class ComponentRecord:
    version: str
    source_commit: str
    identity: tuple[int, str]
    capabilities: frozenset[str]
    payload: str
    signature: str | None

    def meets(self, minimum: str) -> bool:
        from src.integrations.components._shared_approval_binding import calc_shared_version_order
        return calc_shared_version_order(self.version) >= calc_shared_version_order(minimum)


def read_records(proof: dict, required: dict[str, str]) -> dict[str, ComponentRecord]:
    from src.integrations.components._shared_market_offer import (
        _fixed_signature, _members, _object, _utf8, _valid_version,
    )

    items = proof.get('components')
    if proof.keys() != {'components'} or not isinstance(items, list) or len(items) != len(required):
        raise ValueError('invalid component record count')
    result = {}
    shared = required.keys() == MIN_SHARED_VERSIONS.keys()
    expected_fields = {'payload'} if shared else {'payload', 'signature'}
    for item in items:
        if not isinstance(item, dict) or item.keys() != expected_fields:
            raise ValueError('invalid component proof')
        raw = _utf8(item['payload'], limit=MAX_APPROVAL_PAYLOAD)
        if not shared:
            sig = _fixed_signature(item['signature'], size=APPROVAL_SIGNATURE_BYTES)
            if not _verify_publisher_signature(COMPONENT_SCHEMA, raw, sig):
                raise ValueError('component signature did not verify')
        row = _object(item['payload'])
        if row.keys() != {'schema', 'path', 'size', 'sha256', 'version', 'source_commit',
                          'host_protocol', 'plugin_contract', 'capture_protocol_version', 'capture_capabilities'}:
            raise ValueError('component fields')
        name, commit, caps = row['path'], row['source_commit'], row['capture_capabilities']
        if (row['schema'] != COMPONENT_SCHEMA or not isinstance(name, str) or name not in required or name in result
                or not _valid_version(row['version']) or not isinstance(commit, str)
                or not re.fullmatch('[0-9a-f]{40}', commit) or commit == '0' * 40
                or any(type(row[k]) is not int or row[k] != v for k, v in (
                    ('host_protocol', 1), ('plugin_contract', 6), ('capture_protocol_version', 1)))
                or not isinstance(caps, list) or not all(isinstance(c, str) and c for c in caps)
                or sorted(set(caps)) != caps):
            raise ValueError('invalid component role, version or interface')
        facts = {key: row[key] for key in ('path', 'size', 'sha256')}
        identity = _members([facts], names=frozenset({name}))[name]
        result[name] = ComponentRecord(row['version'], commit, identity, frozenset(caps),
                                       item['payload'], item.get('signature'))
    return result


def encode_records(records: dict[str, ComponentRecord], *, shared: bool) -> bytes:
    # 不复制 DPS 外层市场签名；组合后的本地文件不是原来的市场目录。
    rows = []
    for _, record in sorted(records.items()):
        row = {'payload': record.payload}
        if shared and record.signature is not None:
            raise ValueError('unexpected signature on a shared component')
        if record.signature is not None:
            row['signature'] = record.signature
        elif not shared:
            raise ValueError('missing private component signature')
        rows.append(row)
    proof = {'components': rows}
    document = {'payload': json.dumps({'schema': 6, 'shared_components': proof}, separators=(',', ':'))} if shared else proof
    return json.dumps(document, separators=(',', ':')).encode()
