# 专用组件发布者身份、签名域及篡改检查。
import hashlib
import struct
import sys

import pytest

from src.integrations.components import _shared_approval_signature as verifier


def test_pinned_key_matches_the_private_v6_publisher_identity():
    assert hashlib.sha256(verifier._CALC_PUBLISHER_KEY).hexdigest() == (
        '2a2e9584fee4e4851598410ed16f6ff380ad337a4af04fc4a1e3075dee7b52e8'
    )


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc uses Windows CNG')
def test_cng_verifies_only_the_pinned_signer_and_private_component_domain(monkeypatch):
    rsa = pytest.importorskip('cryptography.hazmat.primitives.asymmetric.rsa')
    padding = pytest.importorskip('cryptography.hazmat.primitives.asymmetric.padding')
    hashes = pytest.importorskip('cryptography.hazmat.primitives.hashes')
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    numbers = key.public_key().public_numbers()
    exponent, modulus = numbers.e.to_bytes(3, 'big'), numbers.n.to_bytes(384, 'big')
    blob = struct.pack('<6I', 0x31415352, 3072, len(exponent), len(modulus), 0, 0) + exponent + modulus
    payload = b'{ "fixture": 1 }'

    def sign(domain):
        return key.sign(domain + payload, padding.PKCS1v15(), hashes.SHA256())

    detached = sign(b'nte.component/1\n')
    assert not verifier._verify_publisher_signature('nte.component/1', payload, detached)
    # 测试进程临时替换公钥；产品入口没有替换公钥的参数或配置。
    monkeypatch.setattr(verifier, '_CALC_PUBLISHER_KEY', blob)
    assert verifier._verify_publisher_signature('nte.component/1', payload, detached)
    assert not verifier._verify_publisher_signature('nte.component/1', payload, sign(b'NTE_PluginHUD.dll\n'))
    assert not verifier._verify_publisher_signature('nte.component/1', payload.replace(b'1', b'2'), detached)
    assert not verifier._verify_publisher_signature('nte.component/1', payload, bytes([detached[0] ^ 1]) + detached[1:])
    assert not verifier._verify_publisher_signature('nte.component/1', payload, detached[:-1])
    assert not verifier._verify_publisher_signature('nte.component/1', b'', detached)
    assert not verifier._verify_publisher_signature('nte.component/1', b'A' * (verifier.MAX_APPROVAL_PAYLOAD + 1), detached)


def test_unavailable_cng_does_not_authorize_proof(monkeypatch):
    def unavailable(_digest, _signature):
        raise OSError('test fixture: CNG unavailable')

    monkeypatch.setattr(verifier.sys, 'platform', 'win32')
    monkeypatch.setattr(verifier, '_cng_verify', unavailable)
    assert not verifier._verify_publisher_signature('nte.component/1', b'{}', b'A' * 384)
