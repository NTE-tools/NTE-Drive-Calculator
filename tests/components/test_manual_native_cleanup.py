# 验证手动清理按固定文件名执行，并保留目录、并发变化与游戏运行门禁。
from __future__ import annotations

import hashlib
import os

import pytest

from src.integrations.components import _cleanup_file_pin
from src.integrations.components import native_files as deployment
from src.integrations.components import legacy_cleanup as managed_plugin_cleanup
from tests.plugins.native_plugin_v3_fixture import add_split_roles
from tests.plugins.test_native_plugin_bundle import game_files
from tests.plugins.test_native_plugin_bundle import make_bundle
from tests.plugins.test_native_plugin_bundle import write_manifest
from tests.plugins.test_native_plugin_runtime import setup_runtime


def _cleanup(root, game, *, recorded=None, running=lambda: False):
    return deployment.cleanup_manual_native_plugin(
        application_root=root, game_executable_path=game,
        managed_files=recorded or {}, game_running=running,
    )


def test_unrecorded_current_and_reviewed_predecessor_are_cleaned(tmp_path):
    root, payload = make_bundle(tmp_path)
    game = game_files(tmp_path, root, payload)
    old_capture = b'reviewed previous capture'
    (game.parent / 'NTE_Capture.dll').write_bytes(old_capture)
    payload['upgrade_from'] = {
        'NTE_Capture.dll': [hashlib.sha256(old_capture).hexdigest()],
    }
    write_manifest(root, payload)
    unrelated = game.parent / 'other-tool.dll'
    unrelated.write_bytes(b'preserve')

    assert _cleanup(root, game).status == 'cleaned'
    assert not (game.parent / 'd3d12.dll').exists()
    assert not (game.parent / 'NTE_Capture.dll').exists()
    assert unrelated.read_bytes() == b'preserve'


def test_manual_cleanup_removes_exact_names_with_unknown_hash(tmp_path):
    root, payload = make_bundle(tmp_path)
    game = game_files(tmp_path, root, payload)
    capture = game.parent / 'NTE_Capture.dll'
    capture.write_bytes(b'unknown component')

    result = _cleanup(root, game)
    assert result.status == 'cleaned'
    assert not (game.parent / 'd3d12.dll').exists()
    assert not capture.exists()


def test_manual_cleanup_does_not_require_bundle_and_preserves_other_plugins(tmp_path):
    root, payload = make_bundle(tmp_path)
    game = game_files(tmp_path, root, payload)
    (root / 'component-bundle.json').unlink()
    plugins = game.parent / 'plugins'
    plugins.mkdir()
    targets = [plugins / f'NTE_Plugin{role}.dll{suffix}'
               for role in ('User', 'Combat', 'HUD', 'Performance') for suffix in ('', '.sig')]
    for target in targets:
        target.write_bytes(b'unknown previous component')
    unrelated = plugins / 'other-tool.dll'
    unrelated.write_bytes(b'preserve')

    assert _cleanup(root, game).status == 'cleaned'
    assert all(not target.exists() for target in targets)
    assert unrelated.read_bytes() == b'preserve'
    assert plugins.is_dir()


def test_recorded_file_may_have_changed_hash(tmp_path):
    root, payload = make_bundle(tmp_path)
    game = game_files(tmp_path, root, payload)
    capture = game.parent / 'NTE_Capture.dll'
    capture.write_bytes(b'upgraded since record')

    assert _cleanup(root, game, recorded={'NTE_Capture.dll': 'previous digest'}).status == 'cleaned'
    assert not capture.exists() and not (game.parent / 'd3d12.dll').exists()


def test_running_game_and_non_file_target_are_preserved(tmp_path):
    root, payload = make_bundle(tmp_path)
    game = game_files(tmp_path, root, payload)
    assert _cleanup(root, game, running=lambda: True).status == 'waiting_game_exit'
    capture = game.parent / 'NTE_Capture.dll'
    capture.unlink()
    capture.mkdir()
    assert _cleanup(root, game).status == 'conflict'
    assert (game.parent / 'd3d12.dll').is_file() and capture.is_dir()


def test_file_changed_after_preflight_is_preserved(tmp_path, monkeypatch):
    root, payload = make_bundle(tmp_path)
    game = game_files(tmp_path, root, payload)
    host = game.parent / 'd3d12.dll'
    original_digest = deployment._digest
    def change_before_delete(path):
        digest = original_digest(path)
        if path == host:
            host.write_bytes(b'external change')
        return digest

    monkeypatch.setattr(deployment, '_digest', change_before_delete)
    assert _cleanup(root, game).status == 'conflict'
    assert host.read_bytes() == b'external change'
    assert (game.parent / 'NTE_Capture.dll').is_file()


def _split_game_files(tmp_path):
    root, payload = make_bundle(tmp_path)
    add_split_roles(root, payload)
    write_manifest(root, payload)
    bundle = deployment.inspect_native_plugin_bundle(root)
    assert bundle.ready
    game = tmp_path / 'portable' / 'HTGame.exe'
    game.parent.mkdir()
    game.write_bytes(b'synthetic game')
    for role, relative in bundle.deployment_paths.items():
        target = game.parent / relative
        target.parent.mkdir(exist_ok=True)
        target.write_bytes((root / payload['roles'][role]).read_bytes())
    return root, game, bundle


def test_cleanup_never_deletes_a_replacement_arriving_during_process_check(tmp_path):
    root, payload = make_bundle(tmp_path)
    game = game_files(tmp_path, root, payload)
    host = game.parent / 'd3d12.dll'
    incoming = game.parent / 'new-host-scratch.dll'
    changed = b'replacement from an independent writer'
    incoming.write_bytes(changed)
    checks = 0
    blocked = False

    def probe():
        nonlocal checks, blocked
        checks += 1
        if checks == 3:
            try:
                incoming.replace(host)
            except PermissionError:
                blocked = True
        return False

    result = _cleanup(root, game, running=probe)
    assert checks >= 3
    if blocked:
        assert result.status == 'cleaned'
        assert incoming.read_bytes() == changed
    else:
        assert result.status == 'conflict'
        assert host.read_bytes() == changed
        assert (game.parent / 'NTE_Capture.dll').is_file()


@pytest.mark.parametrize('process_state', [True, None])
def test_game_state_rechecked_after_final_file_hash(tmp_path, monkeypatch, process_state):
    root, payload = make_bundle(tmp_path)
    game = game_files(tmp_path, root, payload)
    observations = 0
    original_digest = _cleanup_file_pin.file_digest

    def game_file_digest(stream, algorithm):
        nonlocal observations
        digest = original_digest(stream, algorithm)
        observations += 1
        return digest

    monkeypatch.setattr(_cleanup_file_pin, 'file_digest', game_file_digest)
    result = _cleanup(root, game, running=lambda: process_state if observations else False)
    assert result.status == 'waiting_game_exit'
    assert all((game.parent / relative).is_file() for relative in ('d3d12.dll', 'NTE_Capture.dll'))


@pytest.mark.skipif(os.name != 'nt', reason='requires Windows file sharing')
def test_cleanup_keeps_original_files_if_delete_handle_is_busy(tmp_path):
    root, payload = make_bundle(tmp_path)
    game = game_files(tmp_path, root, payload)
    known = ('d3d12.dll', 'NTE_Capture.dll')
    originals = {name: (game.parent / name).read_bytes() for name in known}
    with (game.parent / 'd3d12.dll').open('rb'):
        with pytest.raises(deployment.EquipmentPluginDeploymentError):
            _cleanup(root, game)
    assert {name: (game.parent / name).read_bytes() for name in originals} == originals


@pytest.mark.skipif(os.name != 'nt', reason='requires Windows file sharing')
def test_busy_late_signed_member_keeps_the_whole_cleanup_set(tmp_path):
    root, game, bundle = _split_game_files(tmp_path)
    known = bundle.deployment_paths.values()
    originals = {name: (game.parent / name).read_bytes() for name in known}
    with (game.parent / 'plugins/NTE_PluginPerformance.dll.sig').open('rb'):
        with pytest.raises(deployment.EquipmentPluginDeploymentError):
            _cleanup(root, game)
    assert {name: (game.parent / name).read_bytes() for name in originals} == originals
    assert _cleanup(root, game).status == 'cleaned'


@pytest.mark.parametrize('layout', ['native-capture-v1', 'legacy'])
def test_both_manual_cleanup_entry_layouts_remove_recognized_files(tmp_path, monkeypatch, layout):
    runtime, policy, game, _ = setup_runtime(tmp_path, monkeypatch)
    record = {'loading_method': 'native-capture'}
    if layout == 'native-capture-v1':
        record.update({'deployment_layout': layout, 'game_executable': str(game)})
    policy.update_deployment(record)
    policy.set_paused(True)
    policy.set_cleanup_pending(True)
    monkeypatch.setattr(managed_plugin_cleanup, 'mod_workspace_registry_snapshot', lambda: (False, None))
    monkeypatch.setattr(managed_plugin_cleanup, 'cleanup_mod_workspace', lambda **_kw: True)

    runtime.cleanup(allow_unrecorded_legacy_workspace=True)

    assert not policy.settings.pending_cleanup
    assert not (game.parent / 'd3d12.dll').exists()
    assert not (game.parent / 'NTE_Capture.dll').exists()


def test_manual_cleanup_unknown_file_clears_pending_after_completion(tmp_path, monkeypatch):
    runtime, policy, game, _ = setup_runtime(tmp_path, monkeypatch)
    capture = game.parent / 'NTE_Capture.dll'
    capture.write_bytes(b'unknown component')
    policy.set_paused(True)
    policy.set_cleanup_pending(True)
    monkeypatch.setattr(managed_plugin_cleanup, 'mod_workspace_registry_snapshot', lambda: (False, None))
    monkeypatch.setattr(managed_plugin_cleanup, 'cleanup_mod_workspace', lambda **_kw: True)

    runtime.cleanup(allow_unrecorded_legacy_workspace=True)

    assert not policy.settings.pending_cleanup
    assert not (game.parent / 'd3d12.dll').exists()
    assert not capture.exists()


def test_manual_cleanup_removes_component_catalog_without_touching_other_files(tmp_path):
    root, game, bundle = _split_game_files(tmp_path)
    catalog = game.parent / deployment.SHARED_CATALOG_NAME
    catalog.write_bytes(b'inert component catalog')
    user_file = game.parent / 'plugins/user-config.json'
    user_file.write_bytes(b'keep')

    assert _cleanup(root, game).status == 'cleaned'
    assert not catalog.exists()
    assert not any((game.parent / path).exists() for path in bundle.deployment_paths.values())
    assert user_file.read_bytes() == b'keep'


def test_background_does_not_replace_unverified_game_package(tmp_path, monkeypatch):
    runtime, _policy, game, _ = setup_runtime(tmp_path, monkeypatch)
    host = game.parent / 'd3d12.dll'
    host.write_bytes(b'unknown portable component')

    runtime.tick()

    assert host.read_bytes() == b'unknown portable component'
