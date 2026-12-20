# 检查只复用已加载的四组件；本地部署、权限、业务握手和清理记录保持独立。
from pathlib import Path
import shutil
import sys
from unittest.mock import Mock

import pytest

from src.domain.preferences.work_mode import CheckState
from src.integrations.components import live_loader
from src.services.native_session.handoff import DpsBattlePending
from src.ui.controllers.auto_sync_controller import AutoSyncController
from src.integrations.components.native_plugin_bundle import TOOLKIT_ROLE, SPLIT_PLUGIN_LAYOUT
from src.services.work_modes.sync_preflight import decide_sync_enable
from tests.work_modes import test_work_mode_runtime as runtime_cases


@pytest.fixture
def env(monkeypatch):
    case = runtime_cases.WorkModeRuntimeTests()
    case.setUp()
    try:
        case.enable_auto()
        case.policy.set_cleanup_pending(False)
        case.policy.update_deployment({"loading_method": "loader"})
        case.process.return_value = True
        case.bundle_value.layout = SPLIT_PLUGIN_LAYOUT
        case.bundle_value.roles = {TOOLKIT_ROLE: "profile"}
        case.bundle_value.native_capabilities = {"inventory.snapshot.v1"}
        case.stub("game_launcher_candidates", return_value=())
        case.stub("native_game_pid", return_value=87)
        case.pipe = case.stub("native_capture_game_pid", return_value=87)
        case.loaded = Mock(return_value=True)
        monkeypatch.setattr("src.services.work_modes.runtime.live_loader_files", case.loaded, raising=False)
        case.native.inspect = Mock(return_value={
            "hello": {"capabilities": ["inventory.snapshot.v1", "native_inventory_dto_v1"]},
            "status": {}, "domains": {"domains": []},
        })
        yield case
    finally:
        case.doCleanups()


def test_live_loader_without_calc_workspace_can_preview_and_connect(env):
    prior = env.policy.deployment_record.copy()
    preview = env.runtime.tick(preview=True)
    assert decide_sync_enable(env.policy.settings, prior, preview).ready
    assert preview.native_inventory.handshake is None
    env.native.inspect.assert_not_called()
    probe = env.runtime.tick()
    assert probe.native_inventory.handshake is True and probe.native_inventory.supported is True
    assert probe.component_update_state == CheckState.AVAILABLE
    assert not env.runtime._loader_files
    assert env.policy.deployment_record == prior
    for op in (env.deploy, env.loader.start_loader, env.loader.stop_loader,
               env.loader.cleanup_native_workspace, env.loader.restore_native_workspace_record):
        op.assert_not_called()

    assert preview.live_loader and probe.live_loader
    assert AutoSyncController._native_connected(probe)
    assert not AutoSyncController._native_connected(preview)
    env.loaded.return_value = False
    assert not env.runtime.tick(preview=True).live_loader


@pytest.mark.parametrize("case", ["exit", "no_pipe", "foreign", "pending", "old_bundle", "unverified", "proxy"])
def test_loader_without_current_file_evidence_does_not_gain_deployment(env, case):
    if case == "exit":
        env.process.return_value = False
    elif case == "no_pipe":
        env.pipe.return_value = None
    elif case == "foreign":
        env.loaded.return_value = False
    elif case == "pending":
        env.policy.set_cleanup_pending(True)
    elif case == "old_bundle":
        env.bundle_value.roles.clear()
    elif case == "unverified":
        env.bundle_value.ready = False
    else:
        env.policy.update_deployment({"loading_method": "native-capture"})
        env.bundle_value.layout = "native-capture-v1"
    probe = env.runtime.tick(preview=True)
    assert not probe.live_loader
    assert not decide_sync_enable(env.policy.settings, env.policy.deployment_record, probe).ready
    env.native.inspect.assert_not_called()
    env.loader.start_loader.assert_not_called()


@pytest.mark.parametrize("case", ["dps_battle", "no_dto", "wrong_game", "handshake_failed"])
def test_file_proof_is_not_inventory_authorization(env, case):
    if case == "dps_battle":
        env.native.inspect.side_effect = DpsBattlePending()
    elif case == "no_dto":
        env.native.inspect.return_value["hello"]["capabilities"].remove("native_inventory_dto_v1")
    elif case == "wrong_game":
        env.pipe.side_effect = [87, 90]
    else:
        env.native.inspect.side_effect = RuntimeError("no connection")
    probe = env.runtime.tick()
    assert probe.live_loader and not AutoSyncController._native_connected(probe)
    if case == "wrong_game":
        env.native.inspect.assert_not_called()
    if case == "dps_battle":
        assert not probe.native_diagnostic
    assert not env.policy.deployment_record.get("native_workspace_root")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Loader")
def test_reads_actual_shadow_without_taking_cache_ownership(tmp_path, monkeypatch):
    from src.integrations.components.native_plugin_bundle import TOOLKIT_PATHS, inspect_native_plugin_bundle
    bundle = inspect_native_plugin_bundle(Path(__file__).resolve().parents[2])

    root = Path(__file__).resolve().parents[2] / "third_party/native-capture/capture"
    cache = tmp_path / "plugins/.loaded"
    cache.mkdir(parents=True)
    paths = set()
    for role, name in TOOLKIT_PATHS.items():
        source = root / name
        target = tmp_path / name if role == "host" else cache / f"{source.stem}-87-9-4.dll"
        paths.add(target)
        shutil.copyfile(source, target)
    user = cache / "NTE_PluginUser-87-9-4.dll"
    assert live_loader._compatible(paths, 87, bundle)
    monkeypatch.setattr(live_loader, "_component_paths", lambda *_: paths)
    assert live_loader.live_loader_files(str(tmp_path / "HTGame.exe"), 87, bundle) is True
    assert not live_loader._compatible(paths, 88, bundle)
    assert not live_loader._compatible(paths - {user}, 87, bundle)
    assert not live_loader._compatible(paths | {cache / "NTE_PluginUser-87-7-9.dll"}, 87, bundle)
    assert not live_loader._compatible(paths - {user} | {tmp_path / "other" / user.name}, 87, bundle)
    original = user.read_bytes()
    user.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    assert not live_loader._compatible(paths, 87, bundle)
    assert live_loader.live_loader_files(str(tmp_path / "HTGame.exe"), 87, bundle) is False
    user.write_bytes(original)
    changing = Mock(side_effect=[paths, paths - {user}])
    monkeypatch.setattr(live_loader, "_component_paths", changing)
    assert live_loader.live_loader_files(str(tmp_path / "HTGame.exe"), 87, bundle) is None
    switch = tmp_path / ".nte-shared-switch"
    switch.touch()
    assert not live_loader._compatible(paths, 87, bundle)
    switch.unlink()
    shutil.copyfile(root / TOOLKIT_PATHS["capture_plugin"], user)
    monkeypatch.setattr(live_loader, "_component_paths", lambda *_: paths)
    assert not live_loader.live_loader_files(str(tmp_path / "HTGame.exe"), 87, bundle)


def test_loader_workspace_does_not_mask_unverified_running_game(env):
    workspace = env.root / "workspace"
    workspace.mkdir()
    env.policy.update_deployment({
        "loading_method": "loader",
        "native_workspace_root": str(workspace),
    })
    env.loader.inspect_native_workspace = Mock(return_value=Mock(files_compatible=True))
    env.loader.snapshot = Mock(return_value=Mock(phase="stopped"))

    # 游戏已运行但当前 Calc 未启动 Loader 且实载模块未通过核对时，不能误判为文件已就绪。
    env.loaded.return_value = False
    probe = env.runtime.tick(preview=True)
    assert not env.runtime._loader_files
    assert probe.native_load.files is False
    assert not probe.live_loader

    # 当实载模块通过 live_loader_files 哈希核对时，仍可无缝复连。
    env.loaded.return_value = True
    ready_probe = env.runtime.tick()
    assert ready_probe.native_load.files is True
    assert ready_probe.live_loader is True
    assert AutoSyncController._native_connected(ready_probe)


@pytest.mark.parametrize("cause", ["pipe", "snapshot", "busy"])
def test_reopen_waits_for_verified_loader_then_recovers_without_deploy(env, cause):
    if cause == "pipe":
        env.pipe.return_value = None
    elif cause == "busy":
        env.pipe.side_effect = OSError("busy")
    else:
        env.loaded.return_value = None
    pending = env.runtime.tick()
    assert pending.native_load.files is None
    assert pending.component_update_state == CheckState.WAITING
    assert not decide_sync_enable(env.policy.settings, env.policy.deployment_record, pending).ready
    env.native.inspect.assert_not_called()
    env.pipe.side_effect = None
    env.pipe.return_value = 87
    env.loaded.return_value = True
    ready = env.runtime.tick()
    assert ready.live_loader and AutoSyncController._native_connected(ready)
    env.loader.start_loader.assert_not_called()
    env.deploy.assert_not_called()


def test_reopened_owner_can_read_verified_game_despite_previous_deploy_failure(env):
    env.runtime._block_automatic_deployment("fixture")
    reopened = type(env.runtime)(
        policy=env.policy, native_session=env.native, loader=env.loader,
        application_root=env.root, config_dir=env.root / "config", game_running=env.process,
    )
    ready = reopened.tick()
    assert ready.live_loader and AutoSyncController._native_connected(ready)
    assert ready.component_update_state == CheckState.FAULT
    assert reopened._deployment_failure.load()
    env.process.return_value = False
    reopened.tick()
    env.loader.start_loader.assert_not_called()
    env.deploy.assert_not_called()


def test_failed_loader_identity_never_connects_even_with_pipe(env):
    env.loaded.return_value = False
    probe = env.runtime.tick()
    assert probe.native_load.files is False
    assert not AutoSyncController._native_connected(probe)
    env.native.inspect.assert_not_called()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Loader")
def test_snapshot_read_error_is_not_component_mismatch(monkeypatch):
    monkeypatch.setattr(live_loader, "_component_paths", Mock(side_effect=OSError("busy")))
    assert live_loader.live_loader_files("HTGame.exe", 87, object()) is None


def test_missing_host_still_needs_deployment_even_without_pipe(env):
    env.pipe.return_value = None
    env.loaded.return_value = False
    probe = env.runtime.tick()
    assert probe.native_load.files is False
    env.native.inspect.assert_not_called()


def test_reopen_does_not_depend_on_a_stale_workspace_record(env):
    env.policy.update_deployment({"loading_method": "loader", "native_workspace_root": "old"})
    env.loader.restore_native_workspace_record.side_effect = ValueError("previous installation")
    probe = env.runtime.tick()
    assert probe.live_loader and AutoSyncController._native_connected(probe)
    env.loader.restore_native_workspace_record.assert_not_called()
    assert env.policy.deployment_record["native_workspace_root"] == "old"


def test_reopen_recovers_one_subscription_only_after_current_proof_and_hello(env):
    from types import SimpleNamespace
    from PySide6.QtWidgets import QWidget
    from tests.support.auto_sync_ui_fixture import application, dispose

    env.runtime.close()
    policy = type(env.policy)(env.root / "work-mode.json")
    runtime = type(env.runtime)(policy=policy, native_session=env.native, loader=env.loader,
                                application_root=env.root, config_dir=env.root / "config",
                                game_running=env.process)
    application()
    window = QWidget()
    window.app_context = SimpleNamespace(generation=1, account=SimpleNamespace(active_account_id="test"))
    window._inventory_sync_service = None
    window._start_inventory_sync = Mock()
    window.work_mode_controller = SimpleNamespace(is_transitioning=False)
    window.battle_report_controller = SimpleNamespace(is_running=lambda: False)
    controller = AutoSyncController(window=window, policy=policy, request_check=Mock())
    try:
        controller.start()
        env.pipe.return_value = None
        controller.observe_probe(runtime.tick())
        assert controller.preparation_state == "waiting_component"
        env.pipe.return_value = 87
        env.loaded.return_value = False
        controller.observe_probe(runtime.tick())
        assert controller.preparation_state == "waiting_game_exit"
        env.loaded.return_value = True
        env.native.inspect.side_effect = DpsBattlePending()
        controller.observe_probe(runtime.tick())
        assert controller.preparation_state == "waiting_component"
        window._start_inventory_sync.assert_not_called()
        env.native.inspect.side_effect = None
        controller.observe_probe(runtime.tick())
        controller.observe_probe(runtime.tick())
        window._start_inventory_sync.assert_called_once_with(automatic=True)
        env.loader.start_loader.assert_not_called()
        env.deploy.assert_not_called()
    finally:
        controller.close()
        runtime.close()
        dispose(window)


def test_game_identity_rejects_same_name_at_other_installation(tmp_path):
    game = tmp_path / "HTGame.exe"
    game.touch()
    other = tmp_path / "other"
    other.mkdir()
    (other / game.name).touch()
    assert live_loader._same_game_image(other / ".." / game.name, game)
    assert not live_loader._same_game_image(other / game.name, game)


@pytest.mark.parametrize("blocked", ["paused", "disabled", "cleanup", "invalid_bundle"])
def test_reopen_never_overrides_sync_or_package_gates(env, blocked):
    if blocked == "paused":
        env.policy.set_paused(True)
    elif blocked == "disabled":
        env.policy.set_auto_sync_enabled(False)
    elif blocked == "cleanup":
        env.policy.set_cleanup_pending(True)
    else:
        env.bundle_value.ready = False
    probe = env.runtime.tick()
    assert not AutoSyncController._native_connected(probe)
    env.native.inspect.assert_not_called()
    env.loader.start_loader.assert_not_called()
    env.deploy.assert_not_called()


@pytest.mark.parametrize("recorded", [True, False])
def test_idle_loader_preflight_tracks_workspace_without_starting_game(env, recorded):
    from src.integrations.components.loader_workspace import NativeLoaderWorkspaceInspection

    env.process.return_value = False
    path = env.root / "workspace"
    env.loader.native_workspace_path = path
    if recorded:
        env.policy.update_deployment({"loading_method": "loader", "native_workspace_root": str(path)})
    prior = env.policy.deployment_record.copy()
    env.loader.inspect_native_workspace = Mock()
    for issues in [(), ("missing",), ()]:
        env.loader.inspect_native_workspace.return_value = NativeLoaderWorkspaceInspection(path, {}, issues)
        probe = env.runtime.tick(preview=True)
        assert probe.native_load.files is (not issues)
        assert decide_sync_enable(env.policy.settings, prior, probe).ready is (not issues)
        assert not probe.live_loader and probe.native_inventory.handshake is None
    assert env.policy.deployment_record == prior
    env.native.inspect.assert_not_called()
    env.loader.start_loader.assert_not_called()
    env.loaded.assert_not_called()
    env.process.return_value = True
    env.loaded.return_value = False
    assert not env.runtime.tick(preview=True).native_load.files


def test_idle_proxy_tracks_verified_files_and_preserves_peer_update(env):
    from src.integrations.components.inspection import inspect_deployed_native_plugin
    from src.integrations.components.native_plugin_bundle import TOOLKIT_PATHS, inspect_native_plugin_bundle

    root = Path(__file__).resolve().parents[2]
    bundle = inspect_native_plugin_bundle(root)
    env.bundle.return_value = bundle
    env.process.return_value = False
    env.policy.update_deployment({"loading_method": "native-capture"})
    for name in TOOLKIT_PATHS.values():
        target = env.game.parent / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / "third_party/native-capture/capture" / name, target)
    for peer in (False, True):
        if peer:
            target.write_bytes(b"unverified peer build")
        env.deployed.return_value = inspect_deployed_native_plugin(
            application_root=root, game_executable_path=env.game, bundle_inspection=bundle)
        probe = env.runtime.tick(preview=True)
        assert decide_sync_enable(env.policy.settings, env.policy.deployment_record, probe).ready is not peer
        assert probe.component_update_state == (CheckState.WARNING if peer else CheckState.AVAILABLE)
    assert target.read_bytes() == b"unverified peer build"
    env.native.inspect.assert_not_called()
    env.deploy.assert_not_called()


def test_other_tool_build_is_unverified_not_missing_or_owned(env, tmp_path):
    from src.integrations.components.loader_workspace import inspect_native_loader_workspace
    from src.integrations.components.native_plugin_bundle import TOOLKIT_PATHS

    root = Path(__file__).resolve().parents[2]
    for name in TOOLKIT_PATHS.values():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / "third_party/native-capture/capture" / name, target)
    target.write_bytes(b"unverified peer build")
    workspace = inspect_native_loader_workspace(application_root=root, workspace_path=tmp_path)
    assert workspace.shared_unverified and not workspace.files_compatible and not workspace.managed_files
    env.process.return_value = False
    env.loader.native_workspace_path = tmp_path
    env.loader.inspect_native_workspace = Mock(return_value=workspace)
    probe = env.runtime.tick(preview=True)
    assert probe.component_update_state == CheckState.WAITING and probe.native_load.files is None
    assert not decide_sync_enable(env.policy.settings, env.policy.deployment_record, probe).ready
    env.runtime.start_native_loader = Mock()
    env.runtime.tick()
    env.runtime.start_native_loader.assert_not_called()
    env.loader.start_loader.assert_not_called()
    assert target.read_bytes() == b"unverified peer build"


def test_live_peer_without_verified_build_is_not_reported_missing(env):
    env.loaded.return_value = False
    probe = env.runtime.tick(preview=True)
    assert probe.component_update_state == CheckState.WARNING
    assert not probe.live_loader and not AutoSyncController._native_connected(probe)
    assert not decide_sync_enable(env.policy.settings, env.policy.deployment_record, probe).ready
