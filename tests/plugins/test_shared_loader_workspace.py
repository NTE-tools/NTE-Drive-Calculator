# 验证 Loader 目录跟普通 D3D 部署校验同一份分件清单，不触碰游戏或 Loader 进程。
import sys

import pytest

from src.integrations.components.loader_workspace import (
    inspect_native_loader_workspace,
    prepare_native_loader_workspace,
)
from src.integrations.components.native_files import NativeComponentExistingSetUnverified
from src.integrations.components.shared_catalog_discovery import SHARED_CATALOG_NAME
from tests.plugins.test_shared_market_offer import _calc_envelope, _sha, private_signer as private_signer, shared_rows
from tests.plugins.test_calc_private_manifest import private_delivery as private_delivery, _deploy


def _files(directory):
    return {p.relative_to(directory).as_posix(): (_sha(p), p.stat().st_mtime_ns)
            for p in directory.rglob('*') if p.is_file()}


def _prepare(application, directory):
    return prepare_native_loader_workspace(
        application_root=application, workspace_path=directory,
        operation_guard=lambda _: None, game_running=lambda: False,
    )


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
@pytest.mark.parametrize('case', ['reuse', 'fill_private', 'mixed_dll', 'bad_signature'])
def test_loader_reuses_only_verified_common_files(private_delivery, tmp_path, case):
    application, bundle, claims, _, _, _ = private_delivery
    loader = tmp_path / 'installed'
    _deploy('loader', application, loader)
    combat = 'plugins/NTE_PluginCombat.dll'
    dll = loader / combat
    dll.write_bytes(b'newer compatible component')
    claims['members'][combat] = {'size': dll.stat().st_size, 'sha256': _sha(dll)}
    signed = shared_rows(claims)
    if case == 'bad_signature':
        signed['components'][0]['signature'] = 'obsolete'
    (loader / SHARED_CATALOG_NAME).write_bytes(_calc_envelope(signed))
    if case == 'mixed_dll':
        dll.write_bytes(b'unverified bytes')
    private = 'plugins/NTE_PluginHUD.dll'
    if case == 'fill_private':
        (loader / private).unlink()

    before = _files(loader)
    inspection = inspect_native_loader_workspace(application_root=application, workspace_path=loader)
    assert inspection.files_compatible is (case == 'reuse')
    if case in {'mixed_dll', 'bad_signature'}:
        with pytest.raises(NativeComponentExistingSetUnverified):
            _prepare(application, loader)
        assert _files(loader) == before
        return
    result = _prepare(application, loader)
    assert result.managed_files[combat] == claims['members'][combat]['sha256']
    assert SHARED_CATALOG_NAME not in result.managed_files
    assert all(_files(loader)[path] == fact for path, fact in before.items())
    assert set(_files(loader)) - set(before) == ({private} if case == 'fill_private' else set())
    assert inspect_native_loader_workspace(application_root=application, workspace_path=loader).files_compatible


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
def test_loader_first_prepares_manifest_and_never_needs_shared_detached_signatures(private_delivery, tmp_path):
    application, bundle, claims, _, _, _ = private_delivery
    signed = (application / bundle.roles['shared_manifest']).read_bytes()
    loader = tmp_path / 'loader'
    record = _prepare(application, loader)
    assert (loader / SHARED_CATALOG_NAME).read_bytes() == signed
    assert all(_sha(loader / name) == facts['sha256'] and not (loader / (name + '.sig')).exists()
               for name, facts in claims['members'].items())
    assert not list(loader.rglob('*.sig'))
    assert record.managed_files['d3d12.dll'] == claims['members']['d3d12.dll']['sha256']
    before = _files(loader)
    assert inspect_native_loader_workspace(application_root=application, workspace_path=loader).files_compatible
    assert _prepare(application, loader).managed_files == record.managed_files
    assert _files(loader) == before


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
def test_loader_restores_private_manifest_and_cleans_only_its_workspace(private_delivery, tmp_path):
    from src.integrations.components._calc_private_manifest import CALC_PRIVATE_MANIFEST_NAME
    from src.services.components.loader_service import ModPluginLoadingError, ModPluginLoadingService

    application = private_delivery[0]
    game, loader = tmp_path / 'game', tmp_path / 'loader'
    game.mkdir()
    _deploy('d3d12', application, game)
    before = _files(game)
    record = _prepare(application, loader)
    service = ModPluginLoadingService(
        application_root=application, native_workspace_path=loader, game_running=lambda: False,
    )
    assert CALC_PRIVATE_MANIFEST_NAME in record.managed_files
    service.restore_native_workspace_record(workspace_path=loader, managed_files=record.managed_files)
    assert service.native_workspace_files_compatible
    with pytest.raises(ModPluginLoadingError):
        service.restore_native_workspace_record(
            workspace_path=loader, managed_files={**record.managed_files, 'other.json': 'a' * 64},
        )
    assert service.cleanup_native_workspace().status == 'cleaned'
    assert not any((loader / name).exists() for name in record.managed_files)
    assert _files(game) == before
    _prepare(application, loader)
    assert service.native_workspace_files_compatible
