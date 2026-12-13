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


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PE version resources")
def test_reads_actual_shadow_without_taking_cache_ownership(tmp_path, monkeypatch):
    from src.integrations.components.native_plugin_bundle import TOOLKIT_PATHS, TOOLKIT_MINIMUMS
    from src.integrations.components._toolkit_pe import read_version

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
    with pytest.raises(ValueError):
        read_version(user, "NTE_PluginUser.dll")
    assert live_loader._compatible(paths, 87)
    assert not live_loader._compatible(paths, 88)
    assert not live_loader._compatible(paths - {user}, 87)
    assert not live_loader._compatible(paths | {cache / "NTE_PluginUser-87-7-9.dll"}, 87)
    assert not live_loader._compatible(paths - {user} | {tmp_path / "other" / user.name}, 87)
    with monkeypatch.context() as patch:
        patch.setitem(TOOLKIT_MINIMUMS, TOOLKIT_PATHS["user_plugin"], "6.999.0")
        assert not live_loader._compatible(paths, 87)
    changing = Mock(side_effect=[paths, paths - {user}])
    monkeypatch.setattr(live_loader, "_component_paths", changing)
    assert not live_loader.live_loader_files(str(tmp_path / "HTGame.exe"), 87)
    switch = tmp_path / ".nte-shared-switch"
    switch.touch()
    assert not live_loader._compatible(paths, 87)
    switch.unlink()
    shutil.copyfile(root / TOOLKIT_PATHS["capture_plugin"], user)
    monkeypatch.setattr(live_loader, "_component_paths", lambda *_: paths)
    assert not live_loader.live_loader_files(str(tmp_path / "HTGame.exe"), 87)
