# 用合成组件核对整包冷部署的签名文件配对，不操作游戏。
import hashlib
import json

from tests.plugins.test_native_plugin_bundle import make_bundle
from tests.plugins.test_native_plugin_bundle import write_manifest
from src.integrations.components.native_plugin_bundle import HOT_PLUGIN_DEPLOYMENT_PATHS, inspect_native_plugin_bundle
from src.integrations.components.native_files import deploy_native_component_files
from src.integrations.components.inspection import inspect_deployed_native_plugin


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def hot_bundle(tmp_path):
    root, payload = make_bundle(tmp_path)
    old = payload['roles']['capture_plugin']
    payload['files'].pop(old)
    payload['file_sizes'].pop(old)
    for role, relative in HOT_PLUGIN_DEPLOYMENT_PATHS.items():
        source = 'native/' + relative
        path = root / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(('new fixture:' + role).encode())
        payload['roles'][role] = source
        payload['files'][source] = digest(path)
        payload['file_sizes'][source] = path.stat().st_size
    payload.update(layout='native-plugins-v2', plugin_policy='calc-publisher-rsa3072-sha256-v1')
    write_manifest(root, payload)
    assert inspect_native_plugin_bundle(root).ready
    return root, payload


def test_cold_deployment_includes_both_plugins_and_signatures(tmp_path):
    root, _ = hot_bundle(tmp_path)
    directory = tmp_path / 'game'
    directory.mkdir()
    executable = directory / 'HTGame.exe'
    executable.write_bytes(b'fixture')
    result = deploy_native_component_files(application_root=root, directory_path=directory,
                                           operation_guard=lambda _: None, game_running=lambda: False)
    assert set(result.managed_files) == set(HOT_PLUGIN_DEPLOYMENT_PATHS.values())
    assert inspect_deployed_native_plugin(application_root=root, game_executable_path=executable).files_compatible


def test_declared_performance_plugin_is_cold_deployed_as_signed_pair(tmp_path):
    from src.integrations.components.native_plugin_bundle import PERFORMANCE_DEPLOYMENT_PATHS
    root, _ = hot_bundle(tmp_path)
    directory = tmp_path / 'game'
    directory.mkdir()
    (directory / 'HTGame.exe').write_bytes(b'fixture')
    # Use the actual fixture manifest location rather than a production directory.
    manifest = inspect_native_plugin_bundle(root).manifest_path
    payload = json.loads(manifest.read_text(encoding='utf-8'))
    for role, relative in PERFORMANCE_DEPLOYMENT_PATHS.items():
        source = 'native/' + relative
        path = root / source
        path.write_bytes(('new fixture:' + role).encode())
        payload['roles'][role] = source
        payload['files'][source] = digest(path)
        payload['file_sizes'][source] = path.stat().st_size
    payload['capabilities'].append('performance.trace.v1')
    write_manifest(root, payload)
    bundle = inspect_native_plugin_bundle(root)
    assert bundle.ready
    assert set(PERFORMANCE_DEPLOYMENT_PATHS) <= bundle.deployment_paths.keys()
    deployed = deploy_native_component_files(application_root=root, directory_path=directory,
                                             operation_guard=lambda _: None, game_running=lambda: False)
    assert set(PERFORMANCE_DEPLOYMENT_PATHS.values()).issubset(deployed.managed_files)
    inspection = inspect_deployed_native_plugin(
        application_root=root, game_executable_path=directory / 'HTGame.exe',
    )
    assert inspection.files_compatible
    assert len(inspection.files) == 7
    (directory / PERFORMANCE_DEPLOYMENT_PATHS['performance_signature']).unlink()
    assert not inspect_deployed_native_plugin(
        application_root=root, game_executable_path=directory / 'HTGame.exe',
    ).files_compatible
    payload['roles'].pop('performance_signature')
    write_manifest(root, payload)
    assert not inspect_native_plugin_bundle(root).ready
