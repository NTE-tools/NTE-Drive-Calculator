# 验证共用组件暂存的字节一致性，不运行插件、不模拟签名真实性。
from copy import deepcopy
import hashlib
from pathlib import Path

import pytest

from src.integrations.components._shared_market_offer import SHARED_PROXY_PATHS
from src.integrations.components.native_plugin_bundle import SPLIT_PLUGIN_LAYOUT, native_deployment_paths
from tests.plugins.native_plugin_v3_fixture import add_split_roles, write_metadata
from tests.plugins.test_native_plugin_bundle import make_bundle, write_manifest
from tools.release.check_shared_component_files import check_shared_component_files, main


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
    assert check_shared_component_files(reference, stage) == 4
    assert {path.relative_to(stage): path.read_bytes() for path in stage.rglob('*') if path.is_file()} == before


def test_preflight_requires_declared_source_agreement_when_checked(tmp_path):
    reference, stage = _reference_and_stage(tmp_path)
    assert check_shared_component_files(reference, stage, market_source_commit='a' * 40) == 4
    with pytest.raises(ValueError, match='declare different UETools source commits'):
        check_shared_component_files(reference, stage, market_source_commit='b' * 40)
    for incomplete in ('a' * 7, 'A' * 40, '0' * 40):
        with pytest.raises(ValueError, match='expected the full UETools commit'):
            check_shared_component_files(reference, stage, market_source_commit=incomplete)


@pytest.mark.parametrize('case', ['missing', 'changed', 'wrong_case', 'extra', 'calc_private', 'not_file', 'game_directory'])
def test_preflight_rejects_mixed_or_unexpected_staging(tmp_path, case):
    reference, stage = _reference_and_stage(tmp_path)
    sidecar = stage / 'plugins/NTE_PluginCombat.dll'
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
    with pytest.raises(ValueError, match='lacks the complete shared DLL set'):
        check_shared_component_files(reference, stage)


def test_preflight_rejects_obsolete_sidecar_and_approval_mode(tmp_path, monkeypatch):
    import sys

    reference, stage = _reference_and_stage(tmp_path)
    (stage / 'plugins/NTE_PluginCombat.dll.sig').write_bytes(bytes(384))
    with pytest.raises(ValueError):
        check_shared_component_files(reference, stage)
    monkeypatch.setattr(sys, 'argv', ['check', '--reference', str(reference), '--staged-game-files', str(stage),
                                     '--approval-signature', 'retired.sig'])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
