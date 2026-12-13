# 逐件清单只提供共享文件身份，不接受历史双签、旁签或客户端绑定作为运行凭据。
from base64 import b64encode
from hashlib import sha256
import json
import struct

import pytest

from src.integrations.components import _shared_approval_signature as publisher
from src.integrations.components._component_records import COMPONENT_SCHEMA, MIN_SHARED_VERSIONS
from src.integrations.components._shared_approval_binding import authenticate_calc_shared_manifest
from src.integrations.components._calc_private_manifest import authenticate_calc_private_manifest
from tests.plugins.test_shared_component_preflight import _reference_and_stage


def _sha(path):
    return sha256(path.read_bytes()).hexdigest()


def _calc_envelope(proof):
    return json.dumps({'payload': json.dumps({'schema': 6, 'shared_components': proof})}).encode()


def claim(name, facts, version='6.1.2', caps=()):
    return dict(schema=COMPONENT_SCHEMA, path=name, **facts, version=version, source_commit='a' * 40,
                host_protocol=1, plugin_contract=6, capture_protocol_version=1, capture_capabilities=sorted(caps))


def shared_rows(common):
    rows = []
    for name, facts in common['members'].items():
        caps = common['capture_capabilities'] if name.endswith('Combat.dll') else []
        version = common.get('versions', {}).get(name, common['version'])
        rows.append({'payload': json.dumps(claim(name, facts, version, caps))})
    return {'components': rows}


@pytest.fixture
def private_signer(tmp_path, monkeypatch):
    hashes = pytest.importorskip('cryptography.hazmat.primitives.hashes')
    rsa = pytest.importorskip('cryptography.hazmat.primitives.asymmetric.rsa')
    padding = pytest.importorskip('cryptography.hazmat.primitives.asymmetric.padding')
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    numbers = key.public_key().public_numbers()
    blob = struct.pack('<6I', 0x31415352, 3072, 3, 384, 0, 0)
    blob += numbers.e.to_bytes(3, 'big') + numbers.n.to_bytes(384, 'big')
    monkeypatch.setattr(publisher, '_CALC_PUBLISHER_KEY', blob)

    def sign(data):
        text = json.dumps(data)
        raw = (COMPONENT_SCHEMA + '\n' + text).encode()
        signature = key.sign(raw, padding.PKCS1v15(), hashes.SHA256())
        return {'payload': text, 'signature': b64encode(signature).decode()}

    app, _ = _reference_and_stage(tmp_path, variant=b'candidate', include_private=True)
    return app, sign


@pytest.mark.parametrize('case', ['signed_row', 'old_envelope', 'combined', 'duplicate', 'unknown',
                                  'no_training', 'sidecar', 'invalid_version', 'wrong_protocol',
                                  'wrong_contract', 'missing_version', 'oversize', 'bad_hash', 'bad_commit'])
def test_only_current_shared_records_are_accepted(case):
    claims = [claim(name, dict(size=10, sha256='b' * 64)) for name in MIN_SHARED_VERSIONS]

    def records():
        return {'components': [{'payload': json.dumps(c)} for c in claims]}

    assert set(authenticate_calc_shared_manifest(_calc_envelope(records())).records) == MIN_SHARED_VERSIONS.keys()
    old = {'payload': '{}', 'signature': b64encode(bytes(384)).decode()}
    if case == 'old_envelope':
        with pytest.raises(ValueError):
            authenticate_calc_private_manifest(json.dumps(old).encode())
        proof = old
    elif case == 'combined':
        proof = {**records(), **old}
    elif case == 'signed_row':
        proof = records()
        proof['components'][0]['signature'] = old['signature']
    else:
        if case == 'duplicate':
            claims[0] = claims[1]
        elif case == 'no_training':
            claims.pop()
        elif case == 'missing_version':
            del claims[0]['version']
        else:
            claims[0].update({
                'unknown': dict(path='plugins/NTE_PluginHUD.dll'),
                'sidecar': dict(path='plugins/NTE_PluginCombat.dll.sig'),
                'invalid_version': dict(version='6.1'),
                'wrong_protocol': dict(host_protocol=True),
                'wrong_contract': dict(plugin_contract=5),
                'oversize': dict(size=2 ** 30),
                'bad_hash': dict(sha256='x' * 64),
                'bad_commit': dict(source_commit='0' * 40),
            }[case])
        proof = records()
    with pytest.raises(ValueError):
        authenticate_calc_shared_manifest(_calc_envelope(proof))
