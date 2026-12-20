# 验证游戏仍运行时两种模式重开后的自动同步门禁及只读复核。
import hashlib
from unittest.mock import Mock
from dataclasses import replace

import pytest

from src.domain.preferences.work_mode import CheckState, NativeFeatureProbe
from src.integrations.components import inspection, shared_catalog_discovery
from tests.native_session.test_auto_sync_controller import owner as owner
from tests.work_modes.test_live_loader_reuse import env as env


def proxy(env):
    env.policy.update_deployment({"loading_method": "d3d12"})
    env.deployed_value.files_compatible = True


@pytest.mark.parametrize("loader", [False, True])
@pytest.mark.parametrize("missing", ["files", "pipe", "supported", "unsupported"])
def test_reopen_waits_for_inventory_proof(owner, env, loader, missing):
    c, _, policy, starts, *_ = owner
    policy.select_mode("medium", risk_confirmed=True)
    c.refresh()
    if not loader:
        proxy(env)
    ready = env.runtime.tick()
    assert ready.live_loader is loader
    if missing == "files":
        partial = replace(ready, native_load=NativeFeatureProbe(files=None))
    else:
        change = {"supported": False} if missing == "unsupported" else {missing: None}
        partial = replace(ready, native_inventory=replace(ready.native_inventory, **change))
    c.observe_probe(partial)
    assert not starts
    c.observe_probe(ready)
    c.observe_probe(ready)
    assert len(starts) == 1
    env.deploy.assert_not_called()



@pytest.fixture
def installed(env):
    proxy(env)
    bundle = env.bundle_value
    bundle.deployment_paths = inspection.TOOLKIT_PATHS
    bundle.upgrade_from_sets = ()
    bundle.individual_private_proofs = False
    bundle.files, bundle.file_sizes, bundle.upgrade_from = {}, {}, {}
    for role, name in bundle.deployment_paths.items():
        path = env.root / name
        path.parent.mkdir(exist_ok=True)
        data = role.encode()
        path.write_bytes(data)
        bundle.roles[role] = name
        bundle.files[name] = hashlib.sha256(data).hexdigest()
        bundle.file_sizes[name] = len(data)
    env.deployed.side_effect = inspection.inspect_deployed_native_plugin
    return env


def test_proxy_busy_then_verified(owner, installed, monkeypatch):
    env = installed
    c, _, policy, starts, *_ = owner
    policy.select_mode("medium", risk_confirmed=True)
    c.refresh()
    with monkeypatch.context() as patch:
        patch.setattr(shared_catalog_discovery, "_read_signed_target", Mock(side_effect=PermissionError("busy")))
        waiting = env.runtime.tick()
    c.observe_probe(waiting)
    assert c.preparation_state == "waiting_component"
    assert waiting.native_load.files is None and waiting.component_update_state == CheckState.WAITING
    assert not starts
    env.native.inspect.assert_not_called()
    c.observe_probe(env.runtime.tick())
    assert len(starts) == 1
    env.deploy.assert_not_called()


@pytest.mark.parametrize("fault", ["missing", "mismatch", "switch"])
def test_proxy_blocked_despite_provider(owner, installed, fault):
    env = installed
    c, _, policy, starts, *_ = owner
    policy.select_mode("medium", risk_confirmed=True)
    c.refresh()
    host = env.root / "d3d12.dll"
    if fault == "missing":
        host.unlink()
    elif fault == "mismatch":
        host.write_bytes(b"evil")
    else:
        (env.root / ".nte-shared-switch").touch()
    probe = env.runtime.tick()
    c.observe_probe(probe)
    if fault == "switch":
        assert probe.component_switch_pending
    else:
        assert probe.native_load.files is False
    assert not starts
    env.deploy.assert_not_called()


@pytest.mark.parametrize("loader", [True, False])
def test_runtime_reopens_while_game_stays_running(env, loader):
    from src.services.work_modes.runtime import WorkModeRuntime
    from src.services.work_modes.service import WorkModeService
    from src.ui.controllers.auto_sync_controller import AutoSyncController

    if not loader:
        proxy(env)
    assert AutoSyncController._native_connected(env.runtime.tick())
    env.runtime.close()
    env.native.close.assert_called_once()
    session = Mock(battle_active=False)
    session.inspect.return_value = env.native.inspect.return_value
    reopened = WorkModeRuntime(
        policy=WorkModeService(env.root / "work-mode.json"), native_session=session, loader=env.loader,
        application_root=env.root, config_dir=env.root / "config", game_running=env.process)
    probe = reopened.tick()
    assert probe.live_loader is loader and AutoSyncController._native_connected(probe)
    session.inspect.assert_called_once()
    env.deploy.assert_not_called()
    env.loader.start_loader.assert_not_called()
    reopened.close()
