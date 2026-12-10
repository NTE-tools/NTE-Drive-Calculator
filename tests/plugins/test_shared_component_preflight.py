# 验证共用组件暂存的字节一致性，不运行插件、不模拟签名真实性。
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import pytest

from src.integrations.components._shared_market_offer import SHARED_PROXY_PATHS
from src.integrations.components.native_plugin_bundle import SPLIT_PLUGIN_LAYOUT, native_deployment_paths
from tests.plugins.native_plugin_v3_fixture import add_split_roles, write_metadata
from tests.plugins.test_native_plugin_bundle import make_bundle, write_manifest
from src.integrations.components import _shared_approval_binding as approval_binding
from tools.release.check_shared_component_files import (
    ApprovalReview, check_shared_component_files, check_verified_market_archive, main,
)


def _reference_and_stage(tmp_path, *, training=True, variant=b'', include_private=False) -> tuple[Path, Path]:
    root, payload = make_bundle(tmp_path)
    metadata = add_split_roles(root, payload)
    if training:
        payload['roles']['training_plugin'] = 'native/plugins/NTE_PluginTraining.dll'
        payload['roles']['training_signature'] = 'native/plugins/NTE_PluginTraining.dll.sig'
    stage = tmp_path / 'stage'
    (stage / 'plugins').mkdir(parents=True)
    for role, relative in native_deployment_paths(SPLIT_PLUGIN_LAYOUT, payload['roles']).items():
        source = payload['roles'][role]
        path = root / source
        if relative.endswith('.sig'):
            path.write_bytes(bytes([len(role)]) * 384)
        elif role == 'training_plugin':
            path.write_bytes(b'training fixture')
        if variant and role in {'host', 'user_plugin', 'hud_plugin'}:
            path.write_bytes(path.read_bytes() + variant)
        data = path.read_bytes()
        payload['file_sizes'][source] = len(data)
        payload['files'][source] = hashlib.sha256(data).hexdigest()
        if path.name in metadata['protection']['binaries']:
            metadata['protection']['binaries'][path.name]['sha256'] = payload['files'][source]
        if include_private or relative in SHARED_PROXY_PATHS:
            (stage / relative).write_bytes(data)
    if training:
        record = deepcopy(metadata['protection']['binaries']['NTE_PluginHUD.dll'])
        record['sha256'] = payload['files'][payload['roles']['training_plugin']]
        record['notice']['component'] = 'NTE_PluginTraining'
        metadata['protection']['binaries']['NTE_PluginTraining.dll'] = record
    write_metadata(root, payload, metadata)
    write_manifest(root, payload)
    return root, stage


def test_preflight_matches_exact_shared_files_without_modifying_them(tmp_path):
    reference, stage = _reference_and_stage(tmp_path)
    before = {path.relative_to(stage): path.read_bytes() for path in stage.rglob('*') if path.is_file()}
    assert check_shared_component_files(reference, stage) == 7
    assert {path.relative_to(stage): path.read_bytes() for path in stage.rglob('*') if path.is_file()} == before


def test_preflight_requires_declared_source_agreement_when_checked(tmp_path):
    reference, stage = _reference_and_stage(tmp_path)
    assert check_shared_component_files(reference, stage, market_source_commit='a' * 40) == 7
    with pytest.raises(ValueError, match='declare different UETools source commits'):
        check_shared_component_files(reference, stage, market_source_commit='b' * 40)
    for incomplete in ('a' * 7, 'A' * 40, '0' * 40):
        with pytest.raises(ValueError, match='expected the full UETools commit'):
            check_shared_component_files(reference, stage, market_source_commit=incomplete)


@pytest.mark.parametrize('case', ['missing', 'changed', 'wrong_case', 'extra', 'calc_private', 'not_file', 'game_directory'])
def test_preflight_rejects_mixed_or_unexpected_staging(tmp_path, case):
    reference, stage = _reference_and_stage(tmp_path)
    sidecar = stage / 'plugins/NTE_PluginCombat.dll.sig'
    if case == 'missing':
        sidecar.unlink()
    elif case == 'changed':
        sidecar.write_bytes(bytes(384))
    elif case == 'wrong_case':
        renamed = sidecar.with_name('temporary-name')
        sidecar.rename(renamed)
        renamed.rename(sidecar.with_name(sidecar.name.lower()))
    elif case == 'extra':
        (stage / 'plugins/unknown.dll').write_bytes(b'not part of this candidate')
    elif case == 'calc_private':
        (stage / 'plugins/NTE_PluginHUD.dll').write_bytes(b'not a market member')
    elif case == 'not_file':
        sidecar.unlink()
        sidecar.mkdir()
    else:
        (stage / 'HTGame.exe').write_bytes(b'inert marker, never executed')
    with pytest.raises(ValueError):
        check_shared_component_files(reference, stage)


def test_preflight_does_not_treat_a_valid_old_layout_as_full_shared_release(tmp_path):
    reference, stage = _reference_and_stage(tmp_path, training=False)
    with pytest.raises(ValueError, match='lacks the signed Training pair'):
        check_shared_component_files(reference, stage)


def _write_market_fixture(archive: Path, stage: Path, *, compression=ZIP_STORED) -> str:
    with ZipFile(archive, 'w', compression=compression) as output:
        for name in sorted(SHARED_PROXY_PATHS):
            output.write(stage / name, name)
    return hashlib.sha256(archive.read_bytes()).hexdigest()


def test_release_check_binds_original_market_archive_and_members(tmp_path):
    reference, stage = _reference_and_stage(tmp_path)
    archive = tmp_path / 'market.zip'
    digest = _write_market_fixture(archive, stage)

    def check(sha256: str):
        return check_verified_market_archive(
            reference, reference, archive, market_source_commit='a' * 40, market_sha256=sha256,
        )

    initial = check(digest)
    assert initial.member_count == 7
    plugin_lines = [
        f'plugins/{path.name} {hashlib.sha256(path.read_bytes()).hexdigest()}\n'
        for path in sorted((stage / 'plugins').iterdir(), key=lambda path: path.name)
    ]
    assert len(plugin_lines) == 6
    assert initial.publisher_pairs_sha256 == hashlib.sha256(
        ('nte.publisher-pairs.v1\n' + ''.join(plugin_lines)).encode('ascii'),
    ).hexdigest()
    rewritten = _write_market_fixture(archive, stage, compression=ZIP_DEFLATED)
    assert rewritten != digest
    with pytest.raises(ValueError, match='archive differs from the verified SHA-256'):
        check(digest)
    assert check(rewritten) == initial

    target = stage / 'plugins/NTE_PluginTraining.dll.sig'
    target.write_bytes(bytes(384))
    changed = _write_market_fixture(archive, stage)
    with pytest.raises(ValueError, match='market member SHA-256 differs from reference'):
        check(changed)


def test_release_check_rejects_removed_baseline_capabilities_with_identical_files(tmp_path):
    baseline_dir, candidate_dir = tmp_path / 'old', tmp_path / 'new'
    baseline_dir.mkdir()
    candidate_dir.mkdir()
    baseline, _ = _reference_and_stage(baseline_dir)
    candidate, stage = _reference_and_stage(candidate_dir)
    manifest = baseline / 'component-bundle.json'
    payload = json.loads(manifest.read_text(encoding='utf-8'))
    payload['capabilities'] += ['performance.overlay.v1', 'calc.quick_wheel.v2']
    write_manifest(baseline, payload)
    archive = tmp_path / 'market.zip'
    digest = _write_market_fixture(archive, stage)

    def check():
        return check_verified_market_archive(
            candidate, baseline, archive, market_source_commit='a' * 40, market_sha256=digest,
        )

    with pytest.raises(ValueError, match='candidate omits Calc baseline capabilities: calc.quick_wheel.v2, performance.overlay.v1'):
        check()
    write_manifest(candidate, payload)
    assert check().member_count == 7


def test_market_cli_labels_parity_without_claiming_publisher_verification(tmp_path, monkeypatch, capsys):
    reference, stage = _reference_and_stage(tmp_path)  # 惰性假签名可通过字节比对，不代表可加载。
    archive = tmp_path / 'market.zip'
    digest = _write_market_fixture(archive, stage)
    monkeypatch.setattr(sys, 'argv', [
        'check_shared_component_files', '--reference', str(reference), '--calc-baseline', str(reference),
        '--market-archive', str(archive), '--market-source-commit', 'a' * 40, '--market-sha256', digest,
    ])
    assert main() == 0
    result = capsys.readouterr().out
    assert 'Component file parity passed: 7 files' in result
    assert 'publisher_pairs_sha256=' in result
    assert 'Publisher signatures not verified by this byte-parity check.' in result


@pytest.fixture
def approval_review(tmp_path, monkeypatch):
    reference, stage = _reference_and_stage(tmp_path, variant=b'changed component fixture')
    archive = tmp_path / 'reviewed-market.zip'
    archive_sha256 = _write_market_fixture(archive, stage)
    directories = (stage, stage / 'plugins')
    members = {
        path.relative_to(stage).as_posix(): {'size': path.stat().st_size,
                                            'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
        for directory in directories for path in directory.iterdir() if path.is_file()
    }
    calc_client = ('2.4.0', tmp_path / 'calc-client-fixture.exe', tmp_path / 'nte-core.exe')
    toolkit_client = ('0.4.8', tmp_path / 'toolkit-client-fixture.exe')
    calc_client[1].write_bytes(b'inert reviewed Calc client')
    calc_client[2].write_bytes(b'inert reviewed Calc capture Core')
    toolkit_client[1].write_bytes(b'inert reviewed Toolkit client')
    payload = {
        'schema': 'nte.shared-component-approval/1',
        'source_commit': 'a' * 40,
        'market_archive_sha256': archive_sha256,
        'host': {'host_protocol': 1, 'plugin_contract': 6,
                 'signature_policy': 'calc-publisher-rsa3072-sha256-v1'},
        'capture_protocol_version': 1,
        'capture_capabilities': sorted(json.loads((reference / 'component-bundle.json').read_bytes())['capabilities']),
        'members': members,
        'clients': {
            'calc': [{'version': '2.3.0', 'desktop_sha256': '3' * 64, 'core_sha256': '1' * 64},
                     {'version': calc_client[0],
                      'desktop_sha256': hashlib.sha256(calc_client[1].read_bytes()).hexdigest(),
                      'core_sha256': hashlib.sha256(calc_client[2].read_bytes()).hexdigest()}],
            'toolkit': [{'version': toolkit_client[0],
                         'desktop_sha256': hashlib.sha256(toolkit_client[1].read_bytes()).hexdigest()}],
        },
    }
    approval = tmp_path / 'approval.json'
    signature_path = tmp_path / 'approval.json.sig'
    fixture_signature = b'S' * 384

    def check(raw, *, signed_payload=None, sidecar=fixture_signature, calc=calc_client, toolkit=toolkit_client):
        approval.write_bytes(raw)
        signature_path.write_bytes(sidecar)
        # 此夹具核对内容绑定；真正验签在独立 Windows CNG 用例中覆盖。
        expected = raw if signed_payload is None else signed_payload
        monkeypatch.setattr(approval_binding, 'verify_approval_signature',
                            lambda original, sig: original == expected and sig == fixture_signature)
        return check_verified_market_archive(
            reference, reference, archive, market_source_commit='a' * 40, market_sha256=archive_sha256,
            approval=ApprovalReview(approval, signature_path, calc, toolkit),
        )

    return payload, check, calc_client, toolkit_client


def test_review_binds_exact_publisher_bytes_and_selected_client_builds(tmp_path, approval_review):
    payload, check, calc, toolkit = approval_review
    raw = json.dumps(payload).encode()
    digest = hashlib.sha256(raw).hexdigest()
    assert check(raw).approval_payload_sha256 == digest
    portable = tmp_path / 'portable'
    portable.mkdir()
    for installed in calc[1:]:
        (portable / installed.name).write_bytes(installed.read_bytes())
    assert check(
        raw, calc=(calc[0], portable / calc[1].name, portable / calc[2].name),
    ).approval_payload_sha256 == digest
    # 即使同一版本名也不改认另一构建；也不按版本大小自动放行下一版。
    other_artifact = tmp_path / 'other-calc-client-fixture.exe'
    other_artifact.write_bytes(b'another client with the same version label')
    other_core = tmp_path / 'other' / 'nte-core.exe'
    other_core.parent.mkdir()
    other_core.write_bytes(b'another capture Core beside the same Calc executable')
    for selected in (
        {'calc': (calc[0], other_artifact, calc[2])}, {'calc': (calc[0], calc[1], other_core)},
        {'toolkit': ('0.4.9', toolkit[1])},
    ):
        with pytest.raises(ValueError, match='does not cover the selected'):
            check(raw, **selected)
    for selected in ({'signed_payload': raw + b'\n'}, {'sidecar': b'T' + b'S' * 383}):
        with pytest.raises(ValueError, match='approval signature did not verify'):
            check(raw, **selected)
    with pytest.raises(ValueError, match='approval input size'):
        check(raw, sidecar=b'S' * 383)
    with pytest.raises(ValueError, match='approval input size'):
        check(raw + b' ' * (64 * 1024))


def test_new_shared_approval_cannot_drop_an_installed_toolkit_build(approval_review, monkeypatch):
    payload, _, calc, _ = approval_review
    proof = payload['clients']['toolkit'][0]
    toolkit = (proof['version'], proof['desktop_sha256'])
    other = ('0.4.7', '2' * 64)
    expected = approval_binding.ApprovalExpectation(
        payload['source_commit'], payload['market_archive_sha256'],
        {path: (entry['size'], entry['sha256']) for path, entry in payload['members'].items()},
        payload['capture_protocol_version'], frozenset(payload['capture_capabilities']),
    )
    signature = b'S' * 384

    def require(*builds):
        raw = json.dumps(payload).encode()
        monkeypatch.setattr(approval_binding, 'verify_approval_signature',
                            lambda original, sidecar: original == raw and sidecar == signature)
        return approval_binding.match_signed_approval(
            (raw, signature), expected, calc, required_toolkit_builds=frozenset(builds),
        )

    assert require(toolkit)
    for missing in ((toolkit[0], '9' * 64), other):
        with pytest.raises(ValueError, match='previously approved Toolkit build'):
            require(toolkit, missing)
    payload['clients']['toolkit'].append({'version': other[0], 'desktop_sha256': other[1]})
    assert require(toolkit, other)


@pytest.mark.parametrize('case,expected', [
    ('source', 'different source or market archive'),
    ('archive', 'different source or market archive'),
    ('host', 'different host, protocol or capability'),
    ('host_bool', 'different host, protocol or capability'),
    ('capture_protocol', 'different host, protocol or capability'),
    ('capability', 'different host, protocol or capability'),
    ('member_sha256', 'exact component sizes and bytes'),
    ('member_size_type', 'exact component sizes and bytes'),
    ('member_missing', 'exact component sizes and bytes'),
    ('client_missing', 'list both clients'),
    ('archive_client_identity', 'invalid approved client build'),
    ('calc_core_missing', 'invalid approved client build'),
    ('duplicate_client', 'invalid or duplicate approved client'),
    ('duplicate_json', 'duplicate JSON fields'),
])
def test_approval_signature_alone_does_not_override_binding(approval_review, case, expected):
    payload, check, _, _ = approval_review
    if case == 'source':
        payload['source_commit'] = 'b' * 40
    elif case == 'archive':
        payload['market_archive_sha256'] = 'c' * 64
    elif case == 'host':
        payload['host']['plugin_contract'] = 5
    elif case == 'host_bool':
        payload['host']['host_protocol'] = True
    elif case == 'capture_protocol':
        payload['capture_protocol_version'] = 2
    elif case == 'capability':
        payload['capture_capabilities'].pop()
    elif case == 'member_sha256':
        payload['members']['d3d12.dll']['sha256'] = 'b' * 64
    elif case == 'member_size_type':
        payload['members']['d3d12.dll']['size'] = float(payload['members']['d3d12.dll']['size'])
    elif case == 'member_missing':
        payload['members'].pop('plugins/NTE_PluginTraining.dll.sig')
    elif case == 'client_missing':
        payload['clients'].pop('toolkit')
    elif case == 'archive_client_identity':
        toolkit = payload['clients']['toolkit'][0]
        toolkit['artifact_sha256'] = toolkit.pop('desktop_sha256')
    elif case == 'calc_core_missing':
        payload['clients']['calc'][1].pop('core_sha256')
    elif case == 'duplicate_client':
        payload['clients']['calc'].append(payload['clients']['calc'][0])
    raw = json.dumps(payload).encode()
    if case == 'duplicate_json':
        raw = raw.replace(b'"host_protocol": 1', b'"host_protocol": 2, "host_protocol": 1')
    with pytest.raises(ValueError, match=expected):
        check(raw)


@pytest.mark.parametrize('extra', [[], ['--verified-approval-sha256', 'c' * 64]])
def test_partial_or_digest_only_approval_does_not_fall_back_to_archive_parity(monkeypatch, extra):
    monkeypatch.setattr(sys, 'argv', [
        'check_shared_component_files', '--reference', 'candidate', '--calc-baseline', 'baseline',
        '--market-archive', 'archive.zip', '--market-source-commit', 'a' * 40, '--market-sha256', 'b' * 64,
        '--approval-payload', 'approval.json', *extra,
    ])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
