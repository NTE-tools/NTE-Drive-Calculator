# 核对免安装环境下的整套复用；只在临时目录写入惰性夹具。
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.integrations.components.inspection import automatic_deployment_files_ok, inspect_deployed_native_plugin
from src.integrations.components import native_files
from src.integrations.components.environment import EquipmentPluginDeploymentError
from src.integrations.components.native_plugin_bundle import (
    HOT_PLUGIN_LAYOUT, SPLIT_PLUGIN_LAYOUT, inspect_native_plugin_bundle, native_deployment_paths,
)
from src.integrations.components.native_update_intent import has_pending_native_update
from src.services.work_modes.inspection import build_work_mode_report
from src.services.work_modes.runtime import WorkModeRuntime
from src.services.work_modes.service import WorkModeService
from src.services.work_modes.sync_preflight import decide_sync_enable
from tests.plugins.test_native_plugin_v3 import split_bundle


def _installed_split(tmp_path: Path) -> tuple[Path, Path]:
    application, payload, _ = split_bundle(tmp_path)
    executable = tmp_path / 'game/HTGame.exe'
    executable.parent.mkdir()
    executable.write_bytes(b'inert marker')
    for role, relative in native_deployment_paths(payload['layout'], payload['roles']).items():
        target = executable.parent / relative
        target.parent.mkdir(exist_ok=True)
        target.write_bytes((application / payload['roles'][role]).read_bytes())
    return application, executable


def _rename_component_case(path: Path, alternate: str) -> None:
    intermediate = path.with_name('case-temporary')
    path.replace(intermediate)
    intermediate.replace(path.with_name(alternate))


def _recorded_signed_set(executable: Path, files: dict[str, str | None]) -> dict[str, object]:
    return {'game_executable': str(executable), 'managed_files': {
        name: digest for name, digest in files.items() if digest is not None
    }}


@pytest.mark.parametrize('automatic', [False, True])
@pytest.mark.parametrize('candidate_training', [False, True])
def test_recognition_catalog_does_not_authorize_replacement(
    tmp_path, automatic, candidate_training,
):
    from src.integrations.components.shared_catalog_discovery import SHARED_CATALOG_NAME
    from tests.plugins.test_native_plugin_bundle import write_manifest
    from tests.plugins.test_shared_component_preflight import _reference_and_stage

    _, directory = _reference_and_stage(tmp_path / 'old', include_private=True)
    application, _ = _reference_and_stage(tmp_path / 'new', training=candidate_training, variant=b'new bytes')
    selected_names = set(inspect_native_plugin_bundle(application).deployment_paths.values())
    originals = {item.relative_to(directory).as_posix(): item.read_bytes()
                 for item in directory.rglob('*') if item.is_file()}
    members = {name: (len(data), hashlib.sha256(data).hexdigest()) for name, data in originals.items()}
    old_hashes = {name: members[name][1] for name in selected_names}
    manifest = json.loads((application / 'component-bundle.json').read_bytes())
    manifest['upgrade_from_sets'] = [old_hashes]
    write_manifest(application, manifest)

    executable = directory / 'HTGame.exe'
    executable.write_bytes(b'inert marker')
    catalog = directory / SHARED_CATALOG_NAME
    catalog.write_bytes(b'isolated test marker, no signing key')
    arguments = {'expected_existing_files': old_hashes} if automatic else {}
    with pytest.raises(EquipmentPluginDeploymentError) as exc:
        native_files.deploy_native_plugin(
            application_root=application, game_executable_path=executable,
            operation_guard=lambda _action: None, game_running=lambda: False, **arguments,
        )
    assert isinstance(exc.value, native_files.NativeComponentExistingSetUnverified)
    assert {name: (directory / name).read_bytes() for name in originals} == originals
    assert catalog.read_bytes() == b'isolated test marker, no signing key'
    assert not has_pending_native_update(directory)


def test_signed_manual_deploy_preserves_unknown_complete_set(tmp_path):
    application, executable = _installed_split(tmp_path)
    game = executable.parent
    bundle = inspect_native_plugin_bundle(application)
    old = {name: f'another complete synthetic set: {name}'.encode() for name in bundle.deployment_paths.values()}
    for name, data in old.items():
        (game / name).write_bytes(data)
    with pytest.raises(EquipmentPluginDeploymentError, match='已保留现场文件'):
        native_files.deploy_native_plugin(
            application_root=application, game_executable_path=executable,
            operation_guard=lambda _: None, game_running=lambda: False, cleanup_legacy_proxy=True,
        )
    assert {name: (game / name).read_bytes() for name in old} == old
    assert not list(game.glob('.nte-deploy-backup-*'))


def test_signed_manual_deploy_never_overwrites_files_changed_after_inspection(tmp_path, monkeypatch):
    application, executable = _installed_split(tmp_path)
    game = executable.parent
    bundle = inspect_native_plugin_bundle(application)
    before = {name: (game / name).read_bytes() for name in bundle.deployment_paths.values()}
    member = 'plugins/NTE_PluginHUD.dll'
    inspect = native_files.inspect_deployed_native_plugin

    def change_after_read(*args, **kwargs):
        result = inspect(*args, **kwargs)
        (game / member).write_bytes(b'newly appeared bytes')
        return result

    monkeypatch.setattr(native_files, 'inspect_deployed_native_plugin', change_after_read)
    with pytest.raises(EquipmentPluginDeploymentError, match='后发生变化'):
        native_files.deploy_native_plugin(
            application_root=application, game_executable_path=executable,
            operation_guard=lambda _: None, game_running=lambda: False, cleanup_legacy_proxy=True,
        )
    expected = {**before, member: b'newly appeared bytes'}
    assert {name: (game / name).read_bytes() for name in before} == expected
    assert not list(game.glob('.nte-deploy-backup-*'))


@pytest.mark.parametrize('action', ['deploy', 'cleanup'])
@pytest.mark.parametrize('relative,alternate', [
    ('d3d12.dll', 'D3D12.DLL'),
    ('plugins', 'Plugins'),
    ('plugins/NTE_PluginHUD.dll.sig', 'nte_pluginhud.dll.sig'),
])
def test_signed_manual_operations_preserve_noncanonical_names(tmp_path, relative, alternate, action):
    application, executable = _installed_split(tmp_path)
    game = executable.parent
    args = dict(application_root=application, game_executable_path=executable, game_running=lambda: False)
    _rename_component_case(game / relative, alternate)
    unrelated = game / 'unrelated.dat'
    unrelated.write_bytes(b'not a component')

    def files():
        return {p.relative_to(game).as_posix(): p.read_bytes()
                for p in game.rglob('*') if p.is_file() and p.name != '.nte-proxy.lock'}

    before = files()
    if action == 'deploy':
        with pytest.raises(EquipmentPluginDeploymentError, match='已保留现场文件'):
            native_files.deploy_native_plugin(
                **args, operation_guard=lambda _: None, cleanup_legacy_proxy=True,
            )
    else:
        result = native_files.cleanup_manual_native_plugin(
            **args, managed_files={},
        )
        assert result.status == 'conflict'
    assert files() == before
    assert not list(game.glob('.nte-deploy-backup-*'))


def test_signed_cleanup_record_without_bundled_manifest_does_not_override_names(tmp_path):
    application, executable = _installed_split(tmp_path)
    bundle = inspect_native_plugin_bundle(application)
    recorded = {relative: bundle.files[bundle.roles[role]] for role, relative in bundle.deployment_paths.items()}
    game = executable.parent
    target = game / 'plugins/NTE_PluginHUD.dll.sig'
    _rename_component_case(target, target.name.lower())
    bundle.manifest_path.unlink()

    result = native_files.cleanup_manual_native_plugin(
        application_root=application, game_executable_path=executable,
        managed_files=recorded, game_running=lambda: False,
    )
    assert result.status == 'conflict'
    assert (game / 'd3d12.dll').is_file()
    assert target.name.lower() in {p.name for p in target.parent.iterdir()}


@pytest.mark.parametrize('action', ['inspect', 'deploy', 'cleanup'])
def test_case_sensitive_pending_calc_intent_protects_shared_files(tmp_path, action):
    application, executable = _installed_split(tmp_path)
    game = executable.parent
    args = dict(application_root=application, game_executable_path=executable, game_running=lambda: False)
    backup = game / '.nte-deploy-backup-case-fixture'
    backup.mkdir()
    if os.name == 'nt':
        case_sensitive = subprocess.run(
            ['fsutil.exe', 'file', 'setCaseSensitiveInfo', str(backup), 'enable'],
            capture_output=True, timeout=10, check=False,
        )
        if case_sensitive.returncode:
            pytest.skip('scratch filesystem cannot enable case-sensitive names')
    (backup / 'notes.txt').write_bytes(b'unrelated')
    assert not has_pending_native_update(game)
    marker = backup / 'Cold-Update.JSON'
    marker.write_bytes(b'not trusted as a recovery plan')
    assert not (backup / 'cold-update.json').exists()

    bundle = inspect_native_plugin_bundle(application)
    before = {name: (game / name).read_bytes() for name in bundle.deployment_paths.values()}
    if action == 'deploy':
        with pytest.raises(EquipmentPluginDeploymentError, match='已保留现场'):
            native_files.deploy_native_plugin(**args, operation_guard=lambda _: None, cleanup_legacy_proxy=True)
    elif action == 'cleanup':
        result = native_files.cleanup_manual_native_plugin(
            **args, managed_files={},
        )
        assert result.status == 'conflict'
    else:
        assert has_pending_native_update(game)
    assert {name: (game / name).read_bytes() for name in before} == before
    assert marker.read_bytes() == b'not trusted as a recovery plan'


@pytest.mark.parametrize('case', ['canonical', 'plugin-name', 'plugins-directory', 'link', 'linked-directory', 'missing'])
def test_signed_layout_reuse_checks_actual_canonical_path(tmp_path, case):
    application, executable = _installed_split(tmp_path)
    game = executable.parent
    relative = 'plugins/NTE_PluginHUD.dll.sig'
    sidecar = game / relative
    data = sidecar.read_bytes()
    if case == 'plugin-name':
        _rename_component_case(sidecar, sidecar.name.lower())
    elif case == 'plugins-directory':
        _rename_component_case(sidecar.parent, 'Plugins')
    elif case == 'link':
        external = tmp_path / 'outside.sig'
        external.write_bytes(data)
        sidecar.unlink()
        try:
            sidecar.symlink_to(external)
        except OSError as error:
            pytest.skip(f'fixture cannot create a symbolic link: {error.errno}')
    elif case == 'linked-directory':
        external = sidecar.parent.rename(tmp_path / 'outside-plugins')
        try:
            sidecar.parent.symlink_to(external, target_is_directory=True)
        except OSError as error:
            pytest.skip(f'fixture cannot create a directory symbolic link: {error.errno}')
    elif case == 'missing':
        sidecar.unlink()

    result = inspect_deployed_native_plugin(application_root=application, game_executable_path=executable)
    assert result.bundle_ready
    assert result.files_compatible is (case == 'canonical')
    assert automatic_deployment_files_ok(result, layout=SPLIT_PLUGIN_LAYOUT) is (case in {'canonical', 'missing'})
    assert result.files[relative].present is (case != 'missing')  # 异常路径不是可填补的空位。
    assert not result.files[relative].matches_record
    if case != 'canonical':
        assert not result.files[relative].sha256
        assert not result.files[relative].matches_predecessor


def test_wrong_length_without_previous_identity_never_counts_as_reusable(tmp_path):
    application, executable = _installed_split(tmp_path)
    relative = 'plugins/NTE_PluginHUD.dll'
    old_bytes = b'previous synthetic component, a different declared length'
    (executable.parent / relative).write_bytes(old_bytes)
    result = inspect_deployed_native_plugin(application_root=application, game_executable_path=executable)
    assert not result.files_compatible and result.files[relative].present
    assert result.files[relative].size_bytes == len(old_bytes)
    assert not result.files[relative].sha256
    recorded = {relative: hashlib.sha256(old_bytes).hexdigest()}
    result = inspect_deployed_native_plugin(
        application_root=application, game_executable_path=executable,
        deployment_record={'game_executable': str(executable), 'managed_files': recorded},
    )
    assert not result.files_compatible and result.files[relative].matches_record
    with (executable.parent / relative).open("r+b") as stream:
        stream.truncate(64 * 1024 * 1024 + 1)
    result = inspect_deployed_native_plugin(
        application_root=application, game_executable_path=executable,
        deployment_record={'game_executable': str(executable), 'managed_files': recorded},
    )
    assert result.files[relative].present and not result.files[relative].sha256
    assert not result.files[relative].matches_record


@pytest.mark.parametrize('recorded', [False, True])
def test_background_cleanup_only_removes_recorded_portable_components(tmp_path, recorded):
    application, executable = _installed_split(tmp_path)
    bundle = inspect_native_plugin_bundle(application)
    before = {relative: (executable.parent / relative).read_bytes()
              for relative in bundle.deployment_paths.values()}
    managed = {name: hashlib.sha256(data).hexdigest() for name, data in before.items()} if recorded else {}
    result = native_files.cleanup_native_plugin(
        game_executable_path=executable, managed_files=managed, game_running=lambda: False,
    )
    assert result.status == 'cleaned'
    if recorded:
        assert not any((executable.parent / relative).exists() for relative in before)
    else:
        assert all((executable.parent / relative).read_bytes() == data for relative, data in before.items())


@pytest.mark.parametrize('manual', [False, True])
@pytest.mark.parametrize('evidence, allowed', [
    ('selected', True), ('other', False), ('unbound', False),
    ('mixed', False), ('reviewed_set', True), ('crossed_sets', False), ('reviewed_v2', True),
    ('partial_old', False),
])
def test_signed_proxy_upgrade_needs_one_complete_predecessor(tmp_path, evidence, allowed, manual):
    application, selected = _installed_split(tmp_path)
    target = selected.parent / 'd3d12.dll'
    old = b'old inert bytes identical in both game directories'
    target.write_bytes(old)
    other = tmp_path / 'other-game/HTGame.exe'
    other.parent.mkdir()
    other.write_bytes(b'inert executable marker')
    (other.parent / target.name).write_bytes(old)
    bundle = inspect_native_plugin_bundle(application)
    paths = tuple(bundle.deployment_paths.values())
    previous = {name: hashlib.sha256((selected.parent / name).read_bytes()).hexdigest() for name in paths}
    record = {'loading_method': 'proxy', 'deployment_layout': SPLIT_PLUGIN_LAYOUT}
    if evidence not in {'reviewed_set', 'crossed_sets', 'reviewed_v2'}:
        record['managed_files'] = previous
    if evidence != 'unbound':
        record['game_executable'] = str(other if evidence == 'other' else selected)
    if evidence == 'partial_old':
        for relative in previous.keys() - {target.name}:
            (selected.parent / relative).unlink()
    if evidence in {'mixed', 'reviewed_set', 'crossed_sets', 'reviewed_v2'}:
        manifest = application / 'component-bundle.json'
        payload = json.loads(manifest.read_text(encoding='utf-8'))
        hud = 'plugins/NTE_PluginHUD.dll'
        alternate = b'old synthetic HUD from a different bundle'
        (selected.parent / hud).write_bytes(alternate)
        alternate_hash = hashlib.sha256(alternate).hexdigest()
        if evidence in {'mixed', 'crossed_sets'}:
            payload['upgrade_from'] = {target.name: [previous[target.name]], hud: [alternate_hash]}
        if evidence == 'reviewed_set':
            payload['upgrade_from_sets'] = [{**previous, hud: alternate_hash}]
        elif evidence == 'crossed_sets':
            payload['upgrade_from_sets'] = [
                previous, {**previous, target.name: 'a' * 64, hud: alternate_hash},
            ]
        elif evidence == 'reviewed_v2':
            v2_paths = set(native_deployment_paths(HOT_PLUGIN_LAYOUT).values())
            for relative in previous.keys() - v2_paths:
                (selected.parent / relative).unlink()
            payload['upgrade_from_sets'] = [{name: previous[name] for name in v2_paths}]
        manifest.write_text(json.dumps(payload), encoding='utf-8')
    if manual:
        before = {relative: (selected.parent / relative).read_bytes() for relative in paths
                  if (selected.parent / relative).is_file()}
        args = dict(application_root=application, game_executable_path=selected,
                    operation_guard=lambda _: None, game_running=lambda: False,
                    cleanup_legacy_proxy=True, deployment_record=record)
        if allowed:
            result = native_files.deploy_native_plugin(**args)
            assert set(result.managed_files) == set(paths)
            assert inspect_deployed_native_plugin(
                application_root=application, game_executable_path=selected,
            ).files_compatible
        else:
            with pytest.raises(native_files.NativeComponentExistingSetUnverified, match='已保留现场文件'):
                native_files.deploy_native_plugin(**args)
            assert {relative: (selected.parent / relative).read_bytes() for relative in paths
                    if (selected.parent / relative).is_file()} == before
            assert not list(selected.parent.glob('.nte-deploy-backup-*'))
        return
    policy = WorkModeService(tmp_path / 'settings.json')
    policy.select_mode('medium', risk_confirmed=True)
    policy.set_cleanup_pending(False)
    policy.set_game_executable(str(selected))
    policy.update_deployment(record)
    policy.enable_auto_sync_after_preflight()
    native = SimpleNamespace(battle_active=False, close=MagicMock())
    runtime = WorkModeRuntime(
        policy=policy, native_session=native,
        loader=SimpleNamespace(active_payload_sha256='', snapshot=lambda: SimpleNamespace(phase='stopped')),
        application_root=application, config_dir=tmp_path / 'config', game_running=lambda: False,
    )
    runtime._inspect_component_files(game_path=str(selected), running=False)
    with patch('src.services.work_modes.runtime.deploy_native_plugin',
               side_effect=EquipmentPluginDeploymentError('fixture never writes')) as deploy:
        runtime._automatic_deploy(False)
    assert deploy.called is allowed
    if not allowed:
        native.close.assert_not_called()
    assert target.read_bytes() == (other.parent / target.name).read_bytes() == old


@pytest.mark.parametrize('conflict', [False, True])
def test_signed_portable_layout_never_writes_on_match_or_unknown_same_name(tmp_path, conflict):
    application, executable = _installed_split(tmp_path)
    target = executable.parent / 'd3d12.dll'
    if conflict:
        original = target.read_bytes()
        target.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    before = target.read_bytes()
    policy = WorkModeService(tmp_path / 'settings.json')
    policy.select_mode('medium', risk_confirmed=True)
    policy.set_cleanup_pending(False)
    policy.set_game_executable(str(executable))
    policy.update_deployment({'loading_method': 'proxy'})
    policy.enable_auto_sync_after_preflight()
    native = SimpleNamespace(battle_active=False, close=MagicMock())
    runtime = WorkModeRuntime(
        policy=policy, native_session=native,
        loader=SimpleNamespace(snapshot=lambda: SimpleNamespace(phase='stopped')),
        application_root=application, config_dir=tmp_path / 'config', game_running=lambda: False,
    )
    runtime._bundle = inspect_native_plugin_bundle(application)
    runtime._native_deployed = inspect_deployed_native_plugin(
        application_root=application, game_executable_path=executable,
        bundle_inspection=runtime._bundle,
    )
    with patch('src.services.work_modes.runtime.deploy_native_plugin') as deploy:
        runtime._automatic_deploy(False)
        with patch.object(runtime, '_inspect_component_files', return_value=False):
            probe = runtime.tick(preview=True)
    deploy.assert_not_called()
    native.close.assert_not_called()
    assert target.read_bytes() == before
    assert 'managed_files' not in policy.deployment_record
    if conflict:
        assert '后台不会覆盖' in runtime.cleanup_detail
    decision = decide_sync_enable(policy.settings, policy.deployment_record, probe)
    assert decision.ready is not conflict
    assert decision.action_label is None
    if conflict:
        report = build_work_mode_report(policy.settings, probe, deployment_record=policy.deployment_record)
        assert '保留' in decision.detail
        assert not any('manual_deploy' in item.actions for item in report.features)
        policy.update_deployment({'loading_method': 'loader'})
        runtime._loader_files = True
        with patch.object(runtime, '_inspect_component_files', return_value=False):
            loader_probe = runtime.tick(preview=True)
        assert decide_sync_enable(policy.settings, policy.deployment_record, loader_probe).ready


def _replace_with_same_size_and_time(target: Path, data: bytes) -> None:
    before = target.stat()
    temporary = target.with_name('fixture-replacement')
    assert len(data) == before.st_size
    temporary.write_bytes(data)
    os.utime(temporary, ns=(before.st_atime_ns, before.st_mtime_ns))
    temporary.replace(target)


@pytest.mark.parametrize('change', ['replacement', 'case-only'])
def test_toolkit_switch_between_checks_invalidates_calc_file_cache(tmp_path, monkeypatch, change):
    from src.services.work_modes import runtime as work_mode

    application, executable = _installed_split(tmp_path)
    target = executable.parent / 'plugins/NTE_PluginHUD.dll.sig'
    original = target.read_bytes()
    policy = WorkModeService(tmp_path / 'settings.json')
    policy.set_game_executable(str(executable))
    policy.set_cleanup_pending(False)
    policy.update_deployment({'loading_method': 'proxy'})
    runtime = WorkModeRuntime(
        policy=policy, native_session=SimpleNamespace(battle_active=False),
        loader=SimpleNamespace(active_payload_sha256=''), application_root=application,
        config_dir=tmp_path / 'config', game_running=lambda: True,
    )
    monkeypatch.setattr(work_mode, 'monotonic', lambda: 100)
    full_inspection = MagicMock(wraps=work_mode.inspect_deployed_native_plugin)
    monkeypatch.setattr(work_mode, 'inspect_deployed_native_plugin', full_inspection)
    monkeypatch.setattr(work_mode, 'resolve_nte_core_executable', lambda: executable)
    monkeypatch.setattr(work_mode, 'npcap_installation_present', lambda: False)

    assert runtime.tick(preview=True).native_load.files is True
    (target.parent / 'unrelated.json').write_bytes(b'inert unrelated preference')
    assert runtime.tick(preview=True).native_load.files is True
    assert full_inspection.call_count == 1

    # 切换记录已经移除；新文件使用相同大小和修改时间，仍不沿用旧的通过结论。
    changed = bytes([original[0] ^ 1]) + original[1:]
    if change == 'replacement':
        _replace_with_same_size_and_time(target, changed)
    else:
        _rename_component_case(target, target.name.lower())
    assert runtime.tick(preview=True).native_load.files is False
    assert full_inspection.call_count == 2
    assert runtime.tick(preview=True).native_load.files is False
    assert full_inspection.call_count == 2

    if change == 'replacement':
        assert target.read_bytes() == changed
        _replace_with_same_size_and_time(target, original)
    else:
        assert target.name.lower() in {path.name for path in target.parent.iterdir()}
        _rename_component_case(target.with_name(target.name.lower()), target.name)
    assert runtime.tick(preview=True).native_load.files is True
    assert full_inspection.call_count == 3
    assert not (target.parents[1] / '.nte-proxy.lock').exists()
    assert 'managed_files' not in policy.deployment_record


def test_switch_ending_during_file_hashing_does_not_publish_old_compatibility(tmp_path, monkeypatch):
    from src.integrations.components import inspection

    application, executable = _installed_split(tmp_path)
    host = executable.parent / 'd3d12.dll'
    original = host.read_bytes()
    changed = bytes([original[0] ^ 1]) + original[1:]
    original_read = inspection._read_signed_target

    def replace_after_host_read(path, *args, **kwargs):
        result = original_read(path, *args, **kwargs)
        if path == host:
            _replace_with_same_size_and_time(host, changed)
        return result

    monkeypatch.setattr(inspection, '_read_signed_target', replace_after_host_read)
    observed = inspect_deployed_native_plugin(application_root=application, game_executable_path=executable)

    assert observed.bundle_ready and not observed.files_compatible
    assert not automatic_deployment_files_ok(observed, layout=SPLIT_PLUGIN_LAYOUT)
    assert host.read_bytes() == changed


@pytest.mark.parametrize('revoked', [False, True])
@pytest.mark.parametrize('manual', [False, True])
def test_signed_upgrade_restores_or_preserves_previous_set_when_host_replace_fails(tmp_path, revoked, manual):
    application, executable = _installed_split(tmp_path)
    game = executable.parent
    bundle = inspect_native_plugin_bundle(application)
    old = {name: f'old fixture: {name}'.encode() for name in bundle.deployment_paths.values()}
    for name, data in old.items():
        (game / name).write_bytes(data)
    other = game / 'plugins/user-settings.json'
    other.write_bytes(b'unchanged')
    captured = {name: hashlib.sha256(data).hexdigest() for name, data in old.items()}
    replace = native_files.os.replace
    host_blocked = False

    def guard(_capability):
        if revoked and host_blocked:
            raise PermissionError('synthetic permission revoked')

    def blocked_host(source, target):
        nonlocal host_blocked
        if target.name == 'd3d12.dll' and source.suffix == '.new':
            host_blocked = True
            raise OSError('synthetic write lock at last member')
        replace(source, target)

    with patch.object(native_files.os, 'replace', side_effect=blocked_host):
        with pytest.raises(EquipmentPluginDeploymentError) as failure:
            native_files.deploy_native_plugin(
                application_root=application, game_executable_path=executable,
                operation_guard=guard, game_running=lambda: False,
                expected_existing_files=None if manual else captured, cleanup_legacy_proxy=manual,
                deployment_record=_recorded_signed_set(executable, captured) if manual else None,
            )
    assert host_blocked
    assert other.read_bytes() == b'unchanged'
    if revoked:
        assert isinstance(failure.value, native_files.PluginDeploymentPendingCleanup)
        backup = failure.value.deployment.backup_path
        assert backup is not None
        assert {name: (backup / name).read_bytes() for name in old} == old
        assert (game / 'd3d12.dll').read_bytes() == old['d3d12.dll']
        policy = WorkModeService(tmp_path / 'settings.json')
        policy.update_deployment({
            'deployment_layout': bundle.layout,
            'game_executable': str(executable),
            'backup_path': str(backup),
            'managed_files': failure.value.deployment.managed_files,
        })
        runtime = WorkModeRuntime(
            policy=policy, native_session=MagicMock(), loader=MagicMock(),
            application_root=application, config_dir=tmp_path / 'config', game_running=lambda: False,
        )
        with patch.object(runtime, 'discover') as discover:
            runtime._cleanup_components(running=False)
        discover.assert_not_called()
        assert policy.deployment_record['backup_path'] == str(backup)
        assert {name: (backup / name).read_bytes() for name in old} == old
    else:
        assert {name: (game / name).read_bytes() for name in old} == old
        assert not list(game.glob('.nte-deploy-backup-*'))


@pytest.mark.parametrize('empty', [False, True])
@pytest.mark.parametrize('manual', [False, True])
def test_next_process_preserves_pending_signed_files_without_settings_record(tmp_path, empty, manual):
    application, executable = _installed_split(tmp_path)
    game = executable.parent
    bundle = inspect_native_plugin_bundle(application)
    before = {}
    for name in bundle.deployment_paths.values():
        data = f'old fixture for interruption: {name}'.encode()
        if empty:
            (game / name).unlink()
        else:
            (game / name).write_bytes(data)
        before[name] = None if empty else data
    captured = {name: None if data is None else hashlib.sha256(data).hexdigest()
                for name, data in before.items()}
    def read_target(root, name):
        path = root / name
        return path.read_bytes() if path.exists() else None

    child = """
import json
import os
from pathlib import Path
import sys
from src.integrations.components import native_files

application, game = (Path(value) for value in sys.argv[1:3])
manual = sys.argv[4] == 'manual'
# Simulate process exit after the real first publication, regardless of commit primitive.
real_commit = native_files._replace_file
def replace_and_exit(*args, **kwargs):
    real_commit(*args, **kwargs)
    os._exit(73)
native_files._replace_file = replace_and_exit
captured = json.loads(sys.argv[3])
native_files.deploy_native_plugin(application_root=application, game_executable_path=game,
    operation_guard=lambda _: None, game_running=lambda: False,
    expected_existing_files=None if manual else captured, cleanup_legacy_proxy=manual,
    deployment_record={'game_executable': str(game), 'managed_files': {
        name: digest for name, digest in captured.items() if digest is not None}} if manual else None)
"""
    completed = subprocess.run(
        [sys.executable, '-c', child, str(application), str(executable), json.dumps(captured),
         'manual' if manual else 'automatic'],
        cwd=Path(__file__).resolve().parents[2], capture_output=True, timeout=25, check=False,
    )
    assert completed.returncode == 73, completed.stderr.decode(errors='replace')
    (backup,) = game.glob('.nte-deploy-backup-*')
    marker = backup / 'cold-update.json'
    intent = json.loads(marker.read_text(encoding='utf-8'))
    assert intent['previous'] == captured and set(intent['selected']) == set(captured)
    assert {name: read_target(backup, name) for name in before} == before
    interrupted = {name: read_target(game, name) for name in before}
    assert sum(interrupted[name] != before[name] for name in before) == 1

    # 不信任记录内容；仅凭其存在就要求保留现场。
    marker.write_bytes(b'torn record')
    with pytest.raises(EquipmentPluginDeploymentError, match='已保留现场'):
        native_files.deploy_native_plugin(
            application_root=application, game_executable_path=executable,
            operation_guard=lambda _: None, game_running=lambda: False,
        )
    result = native_files.cleanup_manual_native_plugin(
        application_root=application, game_executable_path=executable,
        managed_files={}, game_running=lambda: False,
    )
    assert result.status == 'conflict'
    assert {name: read_target(game, name) for name in before} == interrupted
    assert marker.read_bytes() == b'torn record'


@pytest.mark.parametrize('collision', [True, False])
def test_first_signed_publish_does_not_clobber_or_discard_unknown_outcome(tmp_path, collision):
    application, executable = _installed_split(tmp_path)
    game = executable.parent
    bundle = inspect_native_plugin_bundle(application)
    expected = dict.fromkeys(bundle.deployment_paths.values())
    for name in expected:
        (game / name).unlink()
    unrelated = game / 'plugins/user-settings.json'
    unrelated.write_bytes(b'user settings')
    operation = 'rename' if os.name == 'nt' else 'link'
    publish = getattr(native_files.os, operation)
    attempted = []

    def interrupt(source, target):
        attempted.append(target)
        if collision:
            target.write_bytes(b'unrelated same-name file')
            publish(source, target)
        else:
            publish(source, target)
            raise OSError('the caller never received the result of the publish')

    with patch.object(native_files.os, operation, side_effect=interrupt):
        with pytest.raises(native_files.PluginDeploymentPendingCleanup) as failure:
            native_files.deploy_native_plugin(
                application_root=application, game_executable_path=executable,
                operation_guard=lambda _: None, game_running=lambda: False,
                expected_existing_files=expected,
            )
    [target] = attempted
    role = next(role for role, path in bundle.deployment_paths.items() if game / path == target)
    intended = (application / bundle.roles[role]).read_bytes()
    assert target.read_bytes() == (b'unrelated same-name file' if collision else intended)
    assert not (game / 'd3d12.dll').exists()
    assert unrelated.read_bytes() == b'user settings'
    backup = failure.value.deployment.backup_path
    assert backup is not None and (backup / 'cold-update.json').is_file()
    assert not failure.value.deployment.managed_files


@pytest.mark.parametrize('change', ['bytes', 'case'])
def test_first_signed_publish_keeps_a_changed_plugin_from_exposing_the_host(tmp_path, change):
    application, executable = _installed_split(tmp_path)
    game = executable.parent
    bundle = inspect_native_plugin_bundle(application)
    expected = dict.fromkeys(bundle.deployment_paths.values())
    for name in expected:
        (game / name).unlink()
    operation = 'rename' if os.name == 'nt' else 'link'
    publish = getattr(native_files.os, operation)
    first_and_last = [game / name for name in expected if name != 'd3d12.dll']
    first, last = first_and_last[0], first_and_last[-1]
    alternate = first.name.lower()
    assert alternate != first.name
    attempted = []

    def change_before_host(source, target):
        attempted.append(target)
        publish(source, target)
        if target == last:
            if change == 'case':
                _rename_component_case(first, alternate)
            else:
                first.write_bytes(b'other publisher bytes')

    with patch.object(native_files.os, operation, side_effect=change_before_host):
        with pytest.raises(native_files.PluginDeploymentPendingCleanup):
            native_files.deploy_native_plugin(
                application_root=application, game_executable_path=executable,
                operation_guard=lambda _: None, game_running=lambda: False,
                expected_existing_files=expected,
            )
    host = game / 'd3d12.dll'
    assert host not in attempted and not host.exists()
    if change == 'case':
        names = {p.name for p in first.parent.iterdir()}
        assert alternate in names and first.name not in names
    else:
        assert first.read_bytes() == b'other publisher bytes'
    assert all(path.is_file() for path in attempted[1:])  # 发现现场变化后不回退其他成员。


@pytest.mark.parametrize('changed', [None, 'plugins/NTE_PluginHUD.dll'])
@pytest.mark.parametrize('manual', [False, True])
def test_frozen_signed_deploy_writes_only_changed_members(tmp_path, changed, manual):
    application, executable = _installed_split(tmp_path)
    game = executable.parent
    bundle = inspect_native_plugin_bundle(application)
    if changed:
        (game / changed).write_bytes(b'previous known fixture')
    captured = {name: hashlib.sha256((game / name).read_bytes()).hexdigest()
                for name in bundle.deployment_paths.values()}
    replace = native_files.os.replace
    actual = []

    def track(source, target):
        actual.append(target.relative_to(game).as_posix())
        replace(source, target)

    with patch.object(native_files.os, 'replace', side_effect=track):
        result = native_files.deploy_native_plugin(
            application_root=application, game_executable_path=executable,
            operation_guard=lambda _: None, game_running=lambda: False,
            expected_existing_files=None if manual else captured, cleanup_legacy_proxy=manual,
            deployment_record=_recorded_signed_set(executable, captured) if manual else None,
        )
    assert actual == ([changed] if changed else [])
    assert set(result.managed_files) == set(captured)
    assert not list(game.glob('.nte-deploy-backup-*'))
    for role, name in bundle.deployment_paths.items():
        assert (game / name).read_bytes() == (application / bundle.roles[role]).read_bytes()


@pytest.mark.parametrize(('game_state', 'message'), [
    (True, '游戏正在运行'),
    (None, '尚未确认游戏已退出'),
])
def test_manual_signed_proxy_deploy_keeps_files_without_confirmed_game_exit(tmp_path, game_state, message):
    application, executable = _installed_split(tmp_path)
    game = executable.parent
    bundle = inspect_native_plugin_bundle(application)
    old_host = b'untouched previously installed host'
    (game / 'd3d12.dll').write_bytes(old_host)
    old = {name: (game / name).read_bytes() for name in bundle.deployment_paths.values()}
    with pytest.raises(native_files.NativeComponentGameExitRequired, match=message):
        native_files.deploy_native_plugin(
            application_root=application, game_executable_path=executable,
            operation_guard=lambda _: None, game_running=lambda: game_state, cleanup_legacy_proxy=True,
        )
    assert {name: (game / name).read_bytes() for name in old} == old
    assert not (game / '.nte-proxy.lock').exists()
    assert not list(game.glob('.nte-deploy-backup-*'))


@pytest.mark.parametrize('peer', ['journal', 'live_lock'])
def test_calc_does_not_change_game_files_during_toolkit_switch(tmp_path, peer):
    from contextlib import nullcontext
    from src.integrations.components.native_update_intent import native_directory_lease

    application, executable = _installed_split(tmp_path)
    directory = executable.parent
    bundle = inspect_native_plugin_bundle(application)
    before = {relative: (directory / relative).read_bytes() for relative in bundle.deployment_paths.values()}
    journal = directory / '.nte-shared-switch'
    arguments = dict(application_root=application, game_executable_path=executable, game_running=lambda: False)
    cleanup_args = dict(managed_files={}, **arguments)
    if peer == 'journal':
        journal.write_bytes(b'truncated peer intent - retain without parsing')
    with (native_directory_lease(directory) if peer == 'live_lock' else nullcontext()):
        with pytest.raises(EquipmentPluginDeploymentError):
            native_files.deploy_native_plugin(operation_guard=lambda _: None, **arguments)
        cleanup = native_files.cleanup_manual_native_plugin(**cleanup_args)
        recorded = native_files.cleanup_native_plugin(
            game_executable_path=executable, managed_files={'d3d12.dll': 'unused'}, game_running=lambda: False,
        )
        assert cleanup.status == recorded.status == 'conflict'
        assert all((directory / name).read_bytes() == data for name, data in before.items())
    if peer == 'journal':
        assert journal.read_bytes() == b'truncated peer intent - retain without parsing'
    else:
        assert native_files.cleanup_manual_native_plugin(**cleanup_args).status == 'cleaned'
        assert not any((directory / name).exists() for name in before)
