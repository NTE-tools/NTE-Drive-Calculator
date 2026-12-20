# 共用组件切换期间不得写入或清理游戏文件。
import pytest

from src.integrations.components import native_files
from src.integrations.components.environment import EquipmentPluginDeploymentError
from src.integrations.components.native_plugin_bundle import inspect_native_plugin_bundle
from tests.components.test_shared_component_reuse import _installed_split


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
