# 用两把彼此独立的临时密钥验证市场、Calc 证明和实际组件的绑定。
from base64 import b64encode
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from shutil import copytree
import struct
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.app.version import __version__
from src.domain.preferences.work_mode import CheckState
from src.integrations.components import _shared_approval_signature as publisher
from src.integrations.components import _shared_market_offer as market
from src.integrations.components import shared_catalog_discovery as discovery
from src.integrations.components.native_plugin_bundle import inspect_native_plugin_bundle
from src.services.work_modes import runtime as work_mode_runtime
from src.services.work_modes.service import WorkModeService
from src.services.work_modes.sync_preflight import decide_sync_enable
from tests.plugins.test_shared_component_preflight import _reference_and_stage, _write_market_fixture
from tests.plugins.test_native_plugin_bundle import write_manifest
from tools.release.check_shared_component_files import check_signed_market_archive, main


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _base64(raw: bytes) -> str:
    return b64encode(raw).decode('ascii')


@pytest.fixture
def signed_market_fixture(tmp_path, monkeypatch):
    hashes = pytest.importorskip('cryptography.hazmat.primitives.hashes')
    ed = pytest.importorskip('cryptography.hazmat.primitives.asymmetric.ed25519')
    padding = pytest.importorskip('cryptography.hazmat.primitives.asymmetric.padding')
    rsa = pytest.importorskip('cryptography.hazmat.primitives.asymmetric.rsa')
    package, stage = _reference_and_stage(tmp_path, variant=b'inert signed candidate B', include_private=True)
    archive = tmp_path / 'candidate.zip'
    digest = _write_market_fixture(archive, stage)
    reference = json.loads((package / 'component-bundle.json').read_bytes())
    calc = ('2.4.0', tmp_path / 'calc-fixture.exe', tmp_path / 'calc-core-fixture.exe')
    toolkit = ('0.4.8', tmp_path / 'toolkit-fixture.exe')
    for role, path in zip(('Calc', 'Capture Core', 'DPS Toolkit'), (*calc[1:], toolkit[1]), strict=True):
        path.write_bytes(role.encode('ascii'))

    market_key = ed.Ed25519PrivateKey.generate()
    approval_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    numbers = approval_key.public_key().public_numbers()
    blob = struct.pack('<6I', 0x31415352, 3072, 3, 384, 0, 0)
    blob += numbers.e.to_bytes(3, 'big') + numbers.n.to_bytes(384, 'big')
    original_market_key = market._MARKET_KEY
    original_publisher_key = publisher._CALC_PUBLISHER_KEY
    monkeypatch.setattr(market, '_MARKET_KEY', market_key.public_key().public_bytes_raw())
    monkeypatch.setattr(publisher, '_CALC_PUBLISHER_KEY', blob)
    members = {name: {'size': (stage / name).stat().st_size, 'sha256': _sha(stage / name)}
               for name in market.SHARED_PROXY_PATHS}
    proof = {
        'schema': 'nte.shared-component-approval/1',
        'source_commit': 'a' * 40,
        'market_archive_sha256': digest,
        'host': {'host_protocol': 1, 'plugin_contract': 6,
                 'signature_policy': 'calc-publisher-rsa3072-sha256-v1'},
        'capture_protocol_version': 1,
        'capture_capabilities': sorted(reference['capabilities']),
        'members': members,
        'clients': {
            'calc': [{'version': calc[0], 'desktop_sha256': _sha(calc[1]), 'core_sha256': _sha(calc[2])}],
            'toolkit': [{'version': toolkit[0], 'desktop_sha256': _sha(toolkit[1])}],
        },
    }
    def sign_approval(fields):
        proof_text = json.dumps(fields, indent=1) + '\n'
        signature = approval_key.sign(
            (fields['schema'] + '\n').encode('ascii') + proof_text.encode('utf-8'),
            padding.PKCS1v15(), hashes.SHA256(),
        )
        proof = {'payload': proof_text, 'signature': _base64(signature)}
        if fields['schema'] == 'nte.shared-component-approval/1':
            proof['archive_sha256'] = fields['market_archive_sha256']
        return proof
    localized = {'name': 'fixture', 'summary': 'ordinary market entry'}
    ordinary = {
        'component': 'plugin', 'id': 'sample', 'version': '1.0.0', 'author': 'fixture', 'bindings': ['combat'],
        'localizations': {key: localized for key in ('en', 'zh-CN', 'ja')},
        'artifact': {'url': 'https://dps.o-na-ni.com/mods/v3/packages/sample-1.0.0.dll', 'size': 8, 'sha256': 'b' * 64},
    }
    offer = {
        'schema': 6, 'published_at': '2026-11-29', 'mods': [ordinary],
        'shared_bundle': {
            'schema': 1, 'version': '6.1.0-rc.1', 'source_commit': 'a' * 40,
            'signature_policy': 'calc-publisher-rsa3072-sha256-v1',
            'artifact': {'url': 'https://dps.o-na-ni.com/mods/v3/packages/nte-shared-v6-6.1.0-rc.1.zip',
                         'size': archive.stat().st_size, 'sha256': digest},
            'files': [{'path': name, **facts} for name, facts in members.items()],
        },
        'shared_compatibility_approval': sign_approval(proof),
    }
    catalog = tmp_path / 'catalog.json'

    def signed_bytes(offer, *, altered=False):
        raw = json.dumps(offer, ensure_ascii=False, indent=1)
        signature = market_key.sign(raw.encode('utf-8'))
        return json.dumps({
            'payload': raw + (' ' if altered else ''),
            'signatures': [{'key_id': 'official-2026-07', 'signature': _base64(signature)}],
        }, ensure_ascii=False).encode('utf-8')

    def check(offer, *, altered=False, selected_calc=calc):
        catalog.write_bytes(signed_bytes(offer, altered=altered))
        return check_signed_market_archive(
            package, package, archive, catalog, calc_client=selected_calc, toolkit_client=toolkit,
        )

    return (offer, check, signed_bytes, package, archive, catalog, calc, toolkit,
            original_market_key, original_publisher_key, sign_approval)


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
def test_both_original_signatures_and_exact_bytes_are_required(signed_market_fixture, monkeypatch):
    offer, check, _, _, archive, _, calc, _, original_market_key, original_publisher_key, _ = signed_market_fixture
    verified = check(offer)
    assert verified.market_catalog_signature_verified
    assert verified.member_count == 7
    expected = offer['shared_compatibility_approval']['payload'].encode('utf-8')
    assert verified.approval_payload_sha256 == hashlib.sha256(expected).hexdigest()
    with pytest.raises(ValueError, match='publisher key'):
        with monkeypatch.context() as original:
            original.setattr(publisher, '_CALC_PUBLISHER_KEY', original_publisher_key)
            check(offer)
    with pytest.raises(ValueError, match='market key'):
        with monkeypatch.context() as original:
            original.setattr(market, '_MARKET_KEY', original_market_key)
            check(offer)
    calc[2].write_bytes(b'another capture Core')
    with pytest.raises(ValueError, match='selected calc client'):
        check(offer)
    calc[2].write_bytes(b'Capture Core')
    original = archive.read_bytes()
    archive.write_bytes(original + b'X')
    with pytest.raises(ValueError, match='archive size differs from the signed market offer'):
        check(offer)
    archive.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    with pytest.raises(ValueError, match='archive differs from the verified SHA-256'):
        check(offer)


@pytest.mark.parametrize('case,message', [
    ('tampered_market', 'pinned market key'),
    ('old_without_offer', 'does not offer shared components'),
    ('version_range', 'unsupported signed market shared offer'),
    ('archive_mismatch', 'lacks an approval for this archive'),
    ('wrong_member_digest', 'exact Calc reference members'),
    ('noncanonical', 'noncanonical or duplicate market member path'),
    ('duplicate_member', 'noncanonical or duplicate market member path'),
    ('bad_base64', 'invalid market signature field encoding'),
])
def test_market_authentication_and_identity_fail_closed(signed_market_fixture, case, message):
    good, check, *_ = signed_market_fixture
    offer = deepcopy(good)
    if case == 'old_without_offer':
        offer.pop('shared_bundle')
        offer.pop('shared_compatibility_approval')
        offer['schema'] = 5
    elif case == 'version_range':
        offer['shared_bundle']['version'] = '6.01.0'
    elif case == 'archive_mismatch':
        offer['shared_compatibility_approval']['archive_sha256'] = 'b' * 64
    elif case == 'wrong_member_digest':
        offer['shared_bundle']['files'][0]['sha256'] = 'b' * 64
    elif case == 'noncanonical':
        offer['shared_bundle']['files'][0]['path'] = offer['shared_bundle']['files'][0]['path'].upper()
    elif case == 'duplicate_member':
        offer['shared_bundle']['files'][0] = offer['shared_bundle']['files'][1]
    elif case == 'bad_base64':
        field = offer['shared_compatibility_approval']
        field['signature'] = '@' + field['signature'][1:]
    with pytest.raises(ValueError, match=message):
        check(offer, altered=case == 'tampered_market')


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
def test_market_signer_cannot_replace_calc_approval(signed_market_fixture):
    offer, check, *_ = signed_market_fixture
    changed = deepcopy(offer)
    changed['shared_compatibility_approval']['payload'] += ' '
    with pytest.raises(ValueError, match='publisher key'):
        check(changed)


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
@pytest.mark.parametrize('outside_field', [None, '--market-sha256'])
def test_cli_never_substitutes_externally_supplied_identity(signed_market_fixture, monkeypatch, capsys, outside_field):
    offer, _, sign, package, archive, catalog, calc, toolkit, *_ = signed_market_fixture
    catalog.write_bytes(sign(offer))
    arguments = [
        'check_shared_component_files', '--reference', str(package), '--calc-baseline', str(package),
        '--market-archive', str(archive), '--market-catalog', str(catalog),
        '--calc-client', *map(str, calc), '--toolkit-client', *map(str, toolkit),
    ]
    if outside_field:
        monkeypatch.setattr(sys, 'argv', [*arguments, outside_field, _sha(archive)])
        with pytest.raises(SystemExit) as error:
            main()
        assert error.value.code == 2
        assert 'do not supply outside proof fields' in capsys.readouterr().err
    else:
        monkeypatch.setattr(sys, 'argv', arguments)
        assert main() == 0
        result = capsys.readouterr().out
        assert 'Calc publisher approval signature verified' in result
        assert 'Toolkit market catalog signature verified; individual plugin signatures not checked.' in result


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
def test_single_catalog_requires_exact_installed_bytes(signed_market_fixture, tmp_path,
                                                                          monkeypatch, capsys):
    newer, _, sign_market, bundle, newer_archive, _, calc, toolkit, _, _, sign_approval = signed_market_fixture
    new_stage = tmp_path / 'stage'
    live_copy = tmp_path / 'portable-stage'
    copytree(new_stage, live_copy)
    changed_component = 'plugins/NTE_PluginCombat.dll'
    new_bytes = (new_stage / changed_component).read_bytes()
    old_path = live_copy / changed_component
    old_bytes = new_bytes[:1] + b' older fixture with a different length'
    old_path.write_bytes(old_bytes)
    older_archive = tmp_path / 'previous.zip'
    older_digest = _write_market_fixture(older_archive, live_copy)
    older = deepcopy(newer)
    old_artifact = older['shared_bundle']['artifact']
    old_artifact['size'], old_artifact['sha256'] = older_archive.stat().st_size, older_digest
    old_members = older['shared_bundle']['files']
    next(row for row in old_members if row['path'] == changed_component).update(
        size=len(old_bytes), sha256=_sha(old_path),
    )
    proof = json.loads(older['shared_compatibility_approval']['payload'])
    proof['market_archive_sha256'] = older_digest
    proof['members'][changed_component] = {'size': len(old_bytes), 'sha256': _sha(old_path)}
    older['shared_compatibility_approval'] = sign_approval(proof)
    catalog = live_copy / discovery.SHARED_CATALOG_NAME
    catalog.write_bytes(sign_market(older))
    # 不带压缩包、不知道 Toolkit 安装位置，也没有本机安装登记。
    older_archive.unlink()
    newer_archive.unlink()
    baseline = inspect_native_plugin_bundle(bundle)
    original = {path: (_sha(path), path.stat().st_mtime_ns) for path in live_copy.rglob('*') if path.is_file()}
    found = discovery.inspect_shared_catalogs_in_directory(live_copy, baseline, calc_client=calc)
    assert found.catalog_name == catalog.name and found.market_offer.archive_sha256 == older_digest
    monkeypatch.setattr(sys, 'argv', [
        'check_shared_component_files', '--reference', str(bundle), '--staged-shared-directory', str(live_copy),
        '--calc-client', *map(str, calc), '--toolkit-client', *map(str, toolkit),
    ])
    assert main() == 0
    assert f'local_catalog={catalog.name}' in capsys.readouterr().out
    assert original == {path: (_sha(path), path.stat().st_mtime_ns)
                        for path in live_copy.rglob('*') if path.is_file()}

    # 只换一件不匹配旧清单；同一清单位置换成对应的新原件后才可复用。
    old_path.write_bytes(new_bytes)
    with pytest.raises(ValueError, match='no local signed market'):
        discovery.inspect_shared_catalogs_in_directory(live_copy, baseline, calc_client=calc)
    catalog.write_bytes(sign_market(newer))
    result = discovery.inspect_shared_catalogs_in_directory(live_copy, baseline, calc_client=calc)
    assert result.market_offer.archive_sha256 == newer['shared_bundle']['artifact']['sha256']
    (live_copy / 'plugins/NTE_PluginHUD.dll.sig').write_bytes(b'X' * 384)
    # 私有文件不属于市场证明；Calc 就绪/部署分别由原有随包身份判定。
    assert discovery.inspect_shared_catalogs_in_directory(live_copy, baseline, calc_client=calc) == result


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
@pytest.mark.parametrize('case', ['pending', 'wrong_core', 'missing_capability', 'spoofed_catalog', 'during_hash'])
def test_local_catalog_does_not_bypass_existing_identity_and_update_gates(signed_market_fixture, tmp_path,
                                                                         monkeypatch, case):
    offer, _, sign_market, bundle, _, _, calc, _, *_ = signed_market_fixture
    directory = tmp_path / 'stage'
    catalog = directory / discovery.SHARED_CATALOG_NAME
    catalog.write_bytes(sign_market(offer, altered=case == 'spoofed_catalog'))
    baseline = inspect_native_plugin_bundle(bundle)
    if case == 'pending':
        (directory / '.nte-shared-switch').write_bytes(b'pending, not interpreted')
    elif case == 'wrong_core':
        calc[2].write_bytes(b'a different Capture Core with the same version')
    elif case == 'missing_capability':
        baseline = replace(baseline, native_capabilities=baseline.native_capabilities | {'new.required.v1'})
    elif case == 'during_hash':
        original = discovery._read_signed_target
        def change_after_read(path, *args, **kwargs):
            observed = original(path, *args, **kwargs)
            replacement = path.with_name('new-file')
            replacement.write_bytes(b'a different signed-layout member')
            replacement.replace(path)
            return observed
        monkeypatch.setattr(discovery, '_read_signed_target', change_after_read)

    with pytest.raises(ValueError, match={
        'pending': 'unfinished component update',
        'during_hash': 'changed while verifying components',
    }.get(case, 'no local signed market')):
        discovery.inspect_shared_catalogs_in_directory(directory, baseline, calc_client=calc)


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
@pytest.mark.parametrize('known_predecessor', [False, True])
def test_calc_runtime_reuses_reviewed_portable_files_without_taking_ownership(
    signed_market_fixture, tmp_path, monkeypatch, known_predecessor,
):
    offer, _, sign_market, _, _, _, calc_fixture, _, _, _, sign_approval = signed_market_fixture
    shared_members = tmp_path / 'stage'
    baseline_root = tmp_path / 'calc-a'
    baseline_root.mkdir()
    application, owned_members = _reference_and_stage(
        baseline_root, variant=b'old Calc bundled set A', include_private=True,
    )
    for relative in discovery._CALC_PRIVATE_PATHS:
        (shared_members / relative).write_bytes((owned_members / relative).read_bytes())
    assert (owned_members / 'd3d12.dll').read_bytes() != (shared_members / 'd3d12.dll').read_bytes()
    if known_predecessor:
        manifest = json.loads((application / 'component-bundle.json').read_bytes())
        manifest['upgrade_from_sets'] = [{
            p.relative_to(shared_members).as_posix(): _sha(p)
            for p in shared_members.rglob('*') if p.is_file()
        }]
        write_manifest(application, manifest)
    bundled = inspect_native_plugin_bundle(application)
    core = application / bundled.roles['core']
    desktop = calc_fixture[1]
    approved = json.loads(offer['shared_compatibility_approval']['payload'])
    approved['clients']['calc'] = [{
        'version': __version__, 'desktop_sha256': _sha(desktop), 'core_sha256': _sha(core),
    }]
    offer['shared_compatibility_approval'] = sign_approval(approved)
    inert_game_exe = shared_members / 'HTGame.exe'
    inert_game_exe.write_bytes(b'inert marker, never launched')
    policy = WorkModeService(tmp_path / 'settings.json')
    policy.select_mode('medium', risk_confirmed=True)
    policy.set_game_executable(str(inert_game_exe))
    policy.set_cleanup_pending(False)
    policy.enable_auto_sync_after_preflight()
    native = SimpleNamespace(close=MagicMock(), inspect=MagicMock(), battle_active=False)
    runtime = work_mode_runtime.WorkModeRuntime(
        policy=policy, native_session=native,
        loader=SimpleNamespace(active_payload_sha256='', snapshot=lambda: SimpleNamespace(phase='stopped')),
        application_root=application, config_dir=tmp_path / 'config', game_running=lambda: False,
    )
    # 模拟发行程序路径，但保持真实 Calc/市场验签、清单、文件检查和工作模式逻辑。
    monkeypatch.setattr(discovery, '_runtime_desktop_executable', lambda: desktop, raising=False)
    monkeypatch.setattr(work_mode_runtime, 'npcap_installation_present', lambda: False)
    monkeypatch.setattr(work_mode_runtime, 'resolve_nte_core_executable', lambda: calc_fixture[2])
    monkeypatch.setattr(work_mode_runtime, 'monotonic', lambda: 100)
    deploy = MagicMock(side_effect=AssertionError('approved shared files must not trigger automatic replacement'))
    monkeypatch.setattr(work_mode_runtime, 'deploy_native_plugin', deploy)
    full_check = MagicMock(wraps=discovery.inspect_shared_catalogs_in_directory)
    monkeypatch.setattr(discovery, 'inspect_shared_catalogs_in_directory', full_check)

    absent = runtime.tick(preview=True)
    assert absent.component_deployment_conflict is not known_predecessor
    assert absent.native_load.files is False
    signed_slot = shared_members / discovery.SHARED_CATALOG_NAME
    signed_slot.write_bytes(sign_market(offer))
    valid = runtime.tick()
    assert valid.native_load.files is True and valid.component_update_state == CheckState.AVAILABLE
    assert '无需重新部署' in valid.component_update_detail
    assert decide_sync_enable(policy.settings, policy.deployment_record, valid).ready
    assert valid.native_load.pipe is None and valid.native_load.handshake is None and valid.native_inventory.ready is None
    assert runtime._native_deployed.files_compatible is False  # 不改变随附包或归属事实。
    assert full_check.call_count == 2  # 同路径补凭据后未等 15 秒。
    observed = {path: (_sha(path), path.stat().st_mtime_ns)
                for path in shared_members.rglob('*') if path.is_file()}
    assert runtime.tick(preview=True).native_load.files is True
    assert full_check.call_count == 2
    assert observed == {path: (_sha(path), path.stat().st_mtime_ns)
                        for path in shared_members.rglob('*') if path.is_file()}
    assert not policy.deployment_record
    deploy.assert_not_called()
    native.inspect.assert_not_called()

    pending = shared_members / '.nte-shared-switch'
    pending.write_bytes(b'fixture unfinished')
    blocked = runtime.tick(preview=True)
    assert blocked.component_switch_pending and blocked.native_load.files is None
    pending.unlink()
    assert runtime.tick(preview=True).native_load.files is True

    old_desktop = desktop.read_bytes()
    desktop.write_bytes(b'another desktop build with the same version')
    denied = runtime.tick(preview=True)
    assert denied.native_load.files is False
    assert denied.component_deployment_conflict is not known_predecessor
    desktop.write_bytes(old_desktop)
    assert runtime.tick(preview=True).native_load.files is True
    signed_slot.write_bytes(sign_market(offer, altered=True))
    assert runtime.tick(preview=True).native_load.files is False
    signed_slot.write_bytes(sign_market(offer))
    assert runtime.tick(preview=True).native_load.files is True
    # Calc 自己的组件暂时缺失：不把业务报成就绪，也不覆盖已核验的四个共用 DLL。
    private_hud = shared_members / 'plugins/NTE_PluginHUD.dll'
    private_hud_bytes = private_hud.read_bytes()
    private_hud.unlink()
    assert runtime.tick(preview=True).native_load.files is False
    assert runtime._shared_proxy.reusable is True
    deploy.assert_not_called()
    private_hud.write_bytes(private_hud_bytes)
    assert runtime.tick(preview=True).native_load.files is True

    training_signature = shared_members / 'plugins' / 'NTE_PluginTraining.dll.sig'
    training_signature.write_bytes(bytes([training_signature.read_bytes()[0] ^ 1]) + training_signature.read_bytes()[1:])
    assert runtime.tick(preview=True).native_load.files is False
    deploy.assert_not_called()

@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
@pytest.mark.parametrize('outcome', [
    'success', 'reuse_older', 'old_toolkit_uncovered', 'manifest_write_failed',
    'same_version', 'installed_newer', 'unapproved_client', 'mixed', 'bad_signature', 'unknown_private',
])
def test_proxy_update_keeps_existing_toolkit_supported_and_changes_only_approved_members(
    signed_market_fixture, tmp_path, monkeypatch, outcome,
):
    from src.integrations.components import native_files

    offer, _, sign_market, application, _, _, calc, _, _, _, sign_approval = signed_market_fixture
    bundle = inspect_native_plugin_bundle(application)
    live = tmp_path / 'stage'
    dll = 'plugins/NTE_PluginCombat.dll'
    sig = dll + '.sig'
    hud = 'plugins/NTE_PluginHUD.dll'
    paths = {dll, sig, discovery.SHARED_CATALOG_NAME}
    if outcome == 'unknown_private':
        (live / hud).write_bytes(b'unknown inert Calc HUD')
    (live / dll).write_bytes(b'older inert combat component')
    (live / sig).write_bytes(b'x' * 384)
    archive = tmp_path / 'old-candidate.zip'
    old_sha = _write_market_fixture(archive, live)
    old_offer = deepcopy(offer)
    old_version = {'same_version': '6.1.0-rc.1+old', 'installed_newer': '6.1.0'}.get(outcome, '6.0.10')
    old_offer['shared_bundle']['version'] = old_version
    old_offer['shared_bundle']['artifact'].update(size=archive.stat().st_size, sha256=old_sha,
        url=f'https://dps.o-na-ni.com/mods/v3/packages/nte-shared-v6-{old_version}.zip')
    claims = json.loads(offer['shared_compatibility_approval']['payload'])
    claims['clients']['calc'] = [{
        'version': __version__, 'desktop_sha256': _sha(calc[1]), 'core_sha256': bundle.files[bundle.roles['core']],
    }]
    old_claims = deepcopy(claims)
    old_claims['market_archive_sha256'] = old_sha
    if outcome not in {'reuse_older', 'unapproved_client'}:
        old_claims['capture_capabilities'].pop()
    if outcome == 'unapproved_client':
        old_claims['clients']['calc'][0]['desktop_sha256'] = 'd' * 64
        claims['clients']['calc'].extend(old_claims['clients']['calc'])
    for member in old_offer['shared_bundle']['files']:
        path = member['path']
        if path in {dll, sig}:
            facts = {'size': (live / path).stat().st_size, 'sha256': _sha(live / path)}
            member.update(facts)
            old_claims['members'][path] = facts
    old_offer['shared_compatibility_approval'] = sign_approval(old_claims)
    manifest = live / discovery.SHARED_CATALOG_NAME
    manifest.write_bytes(sign_market(old_offer, altered=outcome == 'bad_signature'))
    if outcome == 'mixed':
        (live / sig).write_bytes(b't' * 384)
    (live / 'plugins/DPS_only.dll').write_bytes(b'inert DPS-only file')

    if outcome == 'old_toolkit_uncovered':
        claims['clients']['toolkit'][0]['desktop_sha256'] = '0' * 64
    offer['shared_compatibility_approval'] = sign_approval(claims)
    candidate = (application / bundle.roles['host']).parent / manifest.name
    candidate.write_bytes(sign_market(offer))
    executable = live / 'HTGame.exe'
    executable.write_bytes(b'inert marker, never launched')
    before = {path.relative_to(live).as_posix(): _sha(path) for path in live.rglob('*') if path.is_file()}
    monkeypatch.setattr(discovery, '_runtime_desktop_executable', lambda: calc[1])

    def deploy():
        return native_files.deploy_native_plugin(
            application_root=application, game_executable_path=executable,
            operation_guard=lambda _: None, game_running=lambda: False,
        )

    if outcome == 'manifest_write_failed':
        original_replace = native_files._replace_file

        def fail_manifest(source, target, *args, **kwargs):
            if target == manifest and kwargs['suffix'] == '.new':
                raise OSError('fixture manifest write failure')
            return original_replace(source, target, *args, **kwargs)

        monkeypatch.setattr(native_files, '_replace_file', fail_manifest)
    if outcome == 'success':
        result = deploy()
        assert discovery.SHARED_CATALOG_NAME not in result.managed_files
        assert manifest.read_bytes() == candidate.read_bytes()
        for relative in paths - {manifest.name}:
            role = next(name for name, value in bundle.deployment_paths.items() if value == relative)
            assert _sha(live / relative) == bundle.files[bundle.roles[role]]
    elif outcome == 'reuse_older':
        result = deploy()
        assert not result.managed_files
        assert not discovery.shared_proxy_package_changes(application, bundle, live)
    else:
        with pytest.raises(native_files.EquipmentPluginDeploymentError):
            deploy()
    after = {name: _sha(live / name) for name in before}
    expected_changes = paths if outcome == 'success' else set()
    assert {name for name in before if before[name] != after[name]} == expected_changes
    assert not native_files.has_pending_native_update(live)


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
@pytest.mark.parametrize('outcome', ['fill', 'unknown_private', 'preserved_changed'])
def test_signed_calc_private_fill_never_replaces_shared_set(signed_market_fixture, tmp_path, monkeypatch, outcome):
    from src.integrations.components import native_files

    offer, _, sign_market, application, _, _, calc, _, _, _, sign_approval = signed_market_fixture
    bundle = inspect_native_plugin_bundle(application)
    approval = json.loads(offer['shared_compatibility_approval']['payload'])
    approval['clients']['calc'] = [{
        'version': __version__, 'desktop_sha256': _sha(calc[1]), 'core_sha256': bundle.files[bundle.roles['core']],
    }]
    offer['shared_compatibility_approval'] = sign_approval(approval)
    game = tmp_path / 'stage'
    exe = game / 'HTGame.exe'
    exe.write_bytes(b'inert marker')
    (game / discovery.SHARED_CATALOG_NAME).write_bytes(sign_market(offer))
    (game / 'plugins/DPS_only.dll').write_bytes(b'inert Toolkit-only component')
    missing = ('plugins/NTE_PluginHUD.dll', 'plugins/NTE_PluginPerformance.dll.sig')
    for path in missing:
        (game / path).unlink()
    if outcome == 'unknown_private':
        (game / 'plugins/NTE_PluginHUD.dll.sig').write_bytes(b'?' * 384)
    monkeypatch.setattr(discovery, '_runtime_desktop_executable', lambda: calc[1])

    def facts():
        return {p.relative_to(game).as_posix(): (_sha(p), p.stat().st_mtime_ns)
                for p in game.rglob('*') if p.is_file() and p.name != '.nte-proxy.lock'}

    before = facts()
    if outcome == 'preserved_changed':
        original_replace = native_files._replace_file
        shared = game / 'd3d12.dll'

        def change_preserved(*args, **kwargs):
            original_replace(*args, **kwargs)
            shared.write_bytes(b'concurrent unknown component')

        monkeypatch.setattr(native_files, '_replace_file', change_preserved)
    args = dict(application_root=application, game_executable_path=exe,
                operation_guard=lambda _: None, game_running=lambda: False)
    if outcome == 'fill':
        policy = WorkModeService(tmp_path / 'settings.json')
        policy.select_mode('medium', risk_confirmed=True)
        policy.set_game_executable(str(exe))
        policy.set_cleanup_pending(False)
        policy.enable_auto_sync_after_preflight()
        native = SimpleNamespace(close=MagicMock(), inspect=MagicMock(), battle_active=False)
        runtime = work_mode_runtime.WorkModeRuntime(
            policy=policy, native_session=native,
            loader=SimpleNamespace(active_payload_sha256='', snapshot=lambda: SimpleNamespace(phase='stopped')),
            application_root=application, config_dir=tmp_path / 'config', game_running=lambda: False,
        )
        monkeypatch.setattr(work_mode_runtime, 'npcap_installation_present', lambda: False)
        monkeypatch.setattr(work_mode_runtime, 'resolve_nte_core_executable', lambda: calc[2])
        assert not runtime.tick(preview=True).native_load.files
        runtime.tick()
        assert runtime.tick(preview=True).native_load.files
        assert set(policy.deployment_record['managed_files']) == set(missing)
        assert not native_files.deploy_native_plugin(**args).managed_files
        assert not discovery.shared_proxy_package_changes(application, bundle, game)
    else:
        with pytest.raises(native_files.EquipmentPluginDeploymentError):
            native_files.deploy_native_plugin(**args)
    after = facts()
    assert set(after) - set(before) == (set(missing) if outcome == 'fill' else set())
    assert {p for p, fact in before.items() if after[p] != fact} == (
        {'d3d12.dll'} if outcome == 'preserved_changed' else set()
    )
    assert not native_files.has_pending_native_update(game)


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
@pytest.mark.parametrize('installed', ['empty', 'same_without_catalog', 'unknown', 'mixed'])
def test_shared_catalog_first_publication_keeps_calc_deployment_protection(
    signed_market_fixture, tmp_path, monkeypatch, installed,
):
    from src.integrations.components import native_files
    from src.integrations.components.inspection import inspect_deployed_native_plugin

    offer, _, sign_market, application, _, _, calc, _, _, _, sign_approval = signed_market_fixture
    bundle = inspect_native_plugin_bundle(application)
    locked_core = bundle.files[bundle.roles['core']]
    approval = json.loads(offer['shared_compatibility_approval']['payload'])
    approval['clients']['calc'] = [{
        'version': __version__, 'desktop_sha256': _sha(calc[1]), 'core_sha256': locked_core,
    }]
    offer['shared_compatibility_approval'] = sign_approval(approval)
    (application / bundle.roles['host']).parent.joinpath(discovery.SHARED_CATALOG_NAME).write_bytes(sign_market(offer))
    monkeypatch.setattr(discovery, '_runtime_desktop_executable', lambda: calc[1])

    game = tmp_path / 'game'
    game.mkdir()
    exe = game / 'HTGame.exe'
    exe.write_bytes(b'inert marker')
    sentinel = game / 'user-preferences.ini'
    sentinel.write_bytes(b'untouched')
    if installed in {'same_without_catalog', 'mixed'}:
        copytree(tmp_path / 'stage', game, dirs_exist_ok=True)
    if installed in {'unknown', 'mixed'}:
        (game / 'd3d12.dll').write_bytes(b'unrecognized fixture')
    before = {f.relative_to(game).as_posix(): _sha(f) for f in game.rglob('*') if f.is_file()}
    deploy_args = dict(application_root=application, game_executable_path=exe,
                       operation_guard=lambda _: None, game_running=lambda: False)
    if installed == 'empty':
        observed = inspect_deployed_native_plugin(application_root=application, game_executable_path=exe)
        deploy_args['expected_existing_files'] = {p: (v.sha256 if v.present else None) for p,v in observed.files.items()}
    if installed in {'unknown', 'mixed'}:
        with pytest.raises(native_files.NativeComponentExistingSetUnverified):
            native_files.deploy_native_plugin(**deploy_args)
        assert not (game / discovery.SHARED_CATALOG_NAME).exists()
        assert all(_sha(game / path) == checksum for path,checksum in before.items())
    else:
        passes = native_files.deploy_native_plugin(**deploy_args)
        assert passes.deployed_sha256
        assert (game / discovery.SHARED_CATALOG_NAME).read_bytes() == sign_market(offer)
        assert discovery.SHARED_CATALOG_NAME not in passes.managed_files
        assert all(_sha(game / path) == checksum for path,checksum in before.items())
    assert not native_files.has_pending_native_update(game)
    assert sentinel.read_bytes() == b'untouched'


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
def test_signed_manifest_checks_four_dlls_without_detached_signatures(signed_market_fixture, tmp_path):
    offer, _, sign_market, application, _, _, calc, toolkit, _, _, sign_approval = signed_market_fixture
    bundle = inspect_native_plugin_bundle(application)
    live = tmp_path / 'manifest-only'
    catalog = live / discovery.SHARED_CATALOG_NAME
    legacy = offer.pop('shared_compatibility_approval')
    offer.pop('shared_bundle')
    proof = json.loads(legacy['payload'])
    proof.pop('market_archive_sha256')
    proof['schema'] = publisher.MANIFEST_SCHEMA
    proof['version'] = '6.1.0'
    proof['host']['signature_policy'] = 'calc-publisher-manifest-rsa3072-sha256-v1'
    proof['members'] = {name: facts for name, facts in proof['members'].items() if name.endswith('.dll')}
    paths = {path: role for role, path in bundle.deployment_paths.items()}
    for path in proof['members']:
        target = live / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((application / bundle.roles[paths[path]]).read_bytes())
    offer['shared_components'] = sign_approval(proof)
    catalog.write_bytes(sign_market(offer))

    def read():
        return discovery.inspect_shared_catalogs_in_directory(live, bundle, calc_client=calc, toolkit_client=toolkit)

    assert read().market_offer.archive_sha256 is None
    assert not tuple(live.rglob('*.sig'))

    combat = 'plugins/NTE_PluginCombat.dll'
    target = live / combat
    original = target.read_bytes()
    replaced = bytes([original[0] ^ 1]) + original[1:]
    target.write_bytes(replaced)
    with pytest.raises(ValueError):
        read()

    hashes_before = {name: _sha(live / name) for name in proof['members'] if name != combat}
    proof['members'][combat] = {'size': len(replaced), 'sha256': _sha(target)}
    proof['version'] = '6.1.1'
    offer['shared_components'] = sign_approval(proof)
    catalog.write_bytes(sign_market(offer))
    assert read().market_offer.version == '6.1.1'
    assert hashes_before == {name: _sha(live / name) for name in hashes_before}

    offer['shared_components']['payload'] += ' '
    catalog.write_bytes(sign_market(offer))  # Market attestation does not replace the Calc signature.
    with pytest.raises(ValueError):
        read()


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
@pytest.mark.parametrize('other_tool_updated', [False, True])
def test_manifest_only_deployment_uses_verified_compatibility(
    signed_market_fixture, tmp_path, monkeypatch, other_tool_updated,
):
    from src.integrations.components import native_files

    offer, _, sign_market, application, _, _, calc, toolkit, _, _, sign_approval = signed_market_fixture
    bundle = inspect_native_plugin_bundle(application)
    live = tmp_path / 'stage'
    catalog = live / discovery.SHARED_CATALOG_NAME
    proof = json.loads(offer.pop('shared_compatibility_approval')['payload'])
    offer.pop('shared_bundle')
    proof.pop('market_archive_sha256')
    proof.update(schema=publisher.MANIFEST_SCHEMA, version='6.1.1')
    proof['host']['signature_policy'] = 'calc-publisher-manifest-rsa3072-sha256-v1'
    proof['members'] = {key: value for key, value in proof['members'].items() if key.endswith('.dll')}
    proof['clients']['calc'] = [{
        'version': __version__, 'desktop_sha256': _sha(calc[1]), 'core_sha256': bundle.files[bundle.roles['core']],
    }]
    for temp_signature in live.rglob('*.sig'):
        if temp_signature.with_suffix('').relative_to(live).as_posix() in proof['members']:
            temp_signature.unlink()
    changed = 'plugins/NTE_PluginCombat.dll'
    dll = live / changed
    candidate = (application / bundle.roles['host']).parent / catalog.name
    offer['shared_components'] = sign_approval(proof)
    if other_tool_updated:
        # DPS changed Combat, while this Calc still carries the older DLL and no replacement proof.
        dll.write_bytes(b'compatible DLL published by DPS')
        proof['members'][changed] = {'size': dll.stat().st_size, 'sha256': _sha(dll)}
        offer['shared_components'] = sign_approval(proof)
        catalog.write_bytes(sign_market(offer))
    else:
        # The installed manifest lacks one new Calc capability; the approved new manifest still covers DPS.
        candidate.write_bytes(sign_market(offer))
        first = deepcopy(proof)
        first['version'] = '6.1.0'
        first['capture_capabilities'].pop()
        dll.write_bytes(b'prior working Combat')
        first['members'][changed] = {'size': dll.stat().st_size, 'sha256': _sha(dll)}
        offer['shared_components'] = sign_approval(first)
        catalog.write_bytes(sign_market(offer))

    game = live / 'HTGame.exe'
    game.write_bytes(b'inert marker; never executed')
    monkeypatch.setattr(discovery, '_runtime_desktop_executable', lambda: calc[1])
    calc = (__version__, calc[1], application / bundle.roles['core'])
    snapshot = lambda: {p.relative_to(live).as_posix(): _sha(p) for p in live.rglob('*') if p.is_file()}
    before = snapshot()
    result = native_files.deploy_native_plugin(
        application_root=application, game_executable_path=game,
        operation_guard=lambda _: None, game_running=lambda: False,
    )
    after = snapshot()
    # Existing implementation may create its normal directory lease. Compare component payloads.
    assert {path for path in before if before[path] != after.get(path)} == (
        set() if other_tool_updated else {changed, catalog.name}
    )
    assert set(result.managed_files) == (set() if other_tool_updated else {changed})
    assert not any((live / (path + '.sig')).exists() for path in proof['members'])
    assert discovery.inspect_shared_catalogs_in_directory(
        live, bundle, calc_client=calc, toolkit_client=toolkit,
    ).market_offer.version == '6.1.1'
