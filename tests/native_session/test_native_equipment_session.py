# 验证原生装备能力、本次完整背包门禁及原始命令回执，不依赖旧装备管道。
import json
from unittest.mock import Mock

import pytest

from src.integrations.native_core.nte_core_protocol import NteCoreRpcError
from src.services.native_session.session import NativeGameSession
from src.services.work_modes.inspection import build_work_mode_report
from tests.inventory.sync.test_native_integration import ProjectionCore
from tests.plugins.test_native_plugin_runtime import setup_runtime
from tests.plugins.test_native_plugin_runtime import module


class EquipmentCore(ProjectionCore):
    def __init__(self):
        super().__init__(count=1)
        self.hello_result["capabilities"].extend(("equipment", "native_equipment_v1"))
        self.ready = True
        self.equip_core = Mock(return_value={"status": "rpc_dispatched"})
        self.move_core_to_character = Mock(return_value={"status": "rpc_dispatched"})

    def call(self, method, params=None, **kwargs):
        if method == "core.status":
            self.calls.append((method, params))
            return self.status()
        if method == "equipment.status":
            self.calls.append((method, params))
            return {"ready": self.ready, "providerId": "fixture", "epoch": "8",
                    "domainKey": "equipment-context-distinct-from-inventory"}
        return super().call(method, params, **kwargs)


def test_background_observation_keeps_sync_without_dispatching_equipment_checks():
    core = EquipmentCore()
    session = NativeGameSession(lambda: core, lambda _cap: None)
    lease = session.inventory_client()
    lease.start_capture(profile="inventory")
    try:
        assert lease.status()["native_snapshot_ready"]
        core.calls.clear()
        for _ in range(3):
            report = session.inspect(refresh=True, check_equipment=False)
            assert report["inventory_snapshot_ready"] and report["equipment"] is None
        assert not any(method == "equipment.status" for method, _params in core.calls)
        assert not any(method == "native.snapshot.refresh" for method, _params in core.calls)
        assert any(method == "native.snapshot.status" for method, _params in core.calls)
        assert session.inspect(check_equipment=True)["equipment"]["ready"]
        core.ready = False
        with pytest.raises(NteCoreRpcError):
            lease.equip_core(character={"slot": 700, "serial": 701}, equipment={"slot": 8, "serial": 1})
        core.equip_core.assert_not_called()
    finally:
        lease.close()
        session.close()


def test_background_runtime_defers_equipment_probe_until_explicit_detection(tmp_path, monkeypatch):
    runtime, policy, _game, _ = setup_runtime(tmp_path, monkeypatch)
    manifest = runtime.root / "component-bundle.json"
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["capabilities"].append("equipment.execute.v1")
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    runtime._game_running = lambda: True
    monkeypatch.setattr(module, "native_capture_game_pid", lambda: 123)
    runtime.native_session.inspect = Mock(return_value={
        "hello": {"capabilities": ["equipment", "native_equipment_v1"]}, "status": {}, "domains": {},
        "equipment": None, "inventory_snapshot_ready": True,
    })
    for _ in range(2):
        probe = runtime.tick()
        assert probe.native_equipment.ready is None
        rows = build_work_mode_report(policy.settings, probe).features
        equipment = next(row for row in rows if row.feature == "native_equipment")
        assert equipment.state.value == "waiting" and "实际装配前" in equipment.detail
    assert all(not call.kwargs["check_equipment"] for call in runtime.native_session.inspect.call_args_list)
    runtime.native_session.inspect.return_value["equipment"] = {"ready": True}
    assert runtime.tick(allow_connect=True).native_equipment.ready is True
    assert runtime.native_session.inspect.call_args.kwargs["check_equipment"] is True


@pytest.mark.parametrize("diagnostics_enabled", [False, True])
def test_equipment_dispatch_does_not_wait_for_new_inventory_refresh(diagnostics_enabled):
    core = EquipmentCore()
    session = NativeGameSession(lambda: core, lambda _cap: None,
                                diagnostics_enabled=lambda: diagnostics_enabled)
    lease = session.inventory_client()
    lease.start_capture(profile="inventory")
    command = {"character": {"slot": 700, "serial": 701}, "equipment": {"slot": 8, "serial": 1}}
    try:
        assert not lease.snapshot_ready
        core.calls.clear()
        assert lease.equip_core(**command) == {"status": "rpc_dispatched"}
        assert lease.move_core_to_character(**command) == {"status": "rpc_dispatched"}
        core.equip_core.assert_called_once_with(**command)
        core.move_core_to_character.assert_called_once_with(**command)
        assert not any(method == "native.snapshot.refresh" for method, _params in core.calls)
        core.projection_complete = False
        assert not lease.status()["native_snapshot_ready"]
        assert lease.equip_core(**command) == {"status": "rpc_dispatched"}
        assert core.equip_core.call_count == 2
    finally:
        lease.close()
        session.close()


@pytest.mark.parametrize("missing", ["ready", "equipment", "native_equipment_v1"])
def test_equipment_rechecks_provider_capabilities_and_ready_before_dispatch(missing):
    core = EquipmentCore()
    session = NativeGameSession(lambda: core, lambda _cap: None)
    lease = session.inventory_client()
    lease.start_capture(profile="inventory")
    try:
        assert lease.status()["native_snapshot_ready"]
        if missing == "ready":
            core.ready = False
        else:
            core.hello_result["capabilities"].remove(missing)
        with pytest.raises(NteCoreRpcError):
            lease.equip_core(character={"slot": 700, "serial": 701}, equipment={"slot": 8, "serial": 1})
        core.equip_core.assert_not_called()
    finally:
        lease.close()
        session.close()


def test_raw_equipment_unknown_keeps_maintenance_blocked_after_batch():
    core = EquipmentCore()
    session = NativeGameSession(lambda: core, lambda _cap: None)
    lease = session.inventory_client()
    lease.start_capture(profile="inventory")
    core.equip_core.side_effect = NteCoreRpcError(
        {"code": -32001, "message": "equipment_outcome_unknown_no_replay"}
    )
    try:
        with pytest.raises(NteCoreRpcError):
            lease.equip_core(character={"slot": 700, "serial": 701}, equipment={"slot": 8, "serial": 1})
        assert lease.maintenance_blocked
        core.equip_core.assert_called_once()
    finally:
        lease.close()
        session.close()


@pytest.mark.parametrize("reason", [
    "not_ready", "source_changed", "equipment_not_dispatched", "equipment_not_ready",
    "equipment_provider_unavailable", "user_plugin_unavailable", "equipment_control_busy",
])
@pytest.mark.parametrize("active_battle", [False, True])
def test_waiting_equipment_inspection_keeps_shared_owner_and_battle(reason, active_battle):
    core = EquipmentCore()
    original = core.call
    def call(method, params=None, **kwargs):
        if method == "equipment.status":
            data = {"domain_code": "EQUIPMENT_PLUGIN_BUSY"} if reason == "equipment_control_busy" else {}
            raise NteCoreRpcError({"code": -32001, "message": reason, "data": data})
        return original(method, params, **kwargs)
    core.call = call
    session = NativeGameSession(lambda: core, lambda _cap: None)
    battle = session.battle_client() if active_battle else None
    try:
        result = session.inspect()
        expected = "control_busy" if reason == "equipment_control_busy" else reason
        assert result["equipment"] == {"ready": False, "reason": expected}
        assert not session._failed and session._client is core
        assert not core.closed and not core.aborted
        if battle is not None:
            assert battle.get_battle_record()["final"]
    finally:
        if battle is not None:
            battle.close()
        session.close()


@pytest.mark.parametrize("inventory_ready", [False, True])
def test_native_runtime_uses_shared_status_and_current_inventory_without_legacy_pipe(tmp_path, monkeypatch, inventory_ready):
    runtime, policy, _game, _ = setup_runtime(tmp_path, monkeypatch)
    manifest = runtime.root / "component-bundle.json"
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["capabilities"].append("equipment.execute.v1")
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    runtime._game_running = lambda: True
    monkeypatch.setattr(module, "native_capture_game_pid", lambda: 123)
    legacy = Mock(side_effect=AssertionError("native equipment cannot probe the old pipe"))
    assert not hasattr(module, "probe_equipment_pipe")
    runtime.native_session.inspect = Mock(return_value={
        "hello": {"capabilities": ["equipment", "native_equipment_v1"]}, "status": {}, "domains": {},
        "equipment": {"ready": True}, "inventory_snapshot_ready": inventory_ready,
    })
    probe = runtime.tick(allow_connect=True)
    assert probe.native_equipment.ready and probe.native_equipment.supported
    report = build_work_mode_report(policy.settings, probe)
    equipment = next(row for row in report.features if row.feature == "native_equipment")
    assert equipment.state.value == "available"
    legacy.assert_not_called()


# 复现新连接中先到 Combat、后到 User/Training，不对真实游戏派发任何动作。
def cold_core(*, user=True, training=True, pid=51):
    core = EquipmentCore()
    core.native_target_pid = pid
    core.bundle_capabilities = frozenset({"equipment.execute.v1", "calc.quick_wheel.v2",
                                          "equipment.state_batch.v1", "inventory.all_items.v1"})
    caps = core.hello_result["capabilities"]
    if not user:
        caps[:] = [c for c in caps if c not in ("equipment", "native_equipment_v1")]
    else:
        caps.extend(("native_equipment_state_batch_v1", "inventory.all_items.v1"))
    if training:
        caps.append("native_quick_wheel_v2")
    return core


@pytest.mark.parametrize("user,training", [(False, False), (True, False), (False, True)])
def test_startup_does_not_pin_partial_hello_or_replay_writes(monkeypatch, user, training):
    from src.integrations.native_core.nte_core_protocol import NteCoreError
    from src.services.native_session.quick_wheel import QuickWheelConnectionChanged
    monkeypatch.setattr("src.services.native_session.handoff.dps_battle_requested", lambda pid: False)
    first, complete = cold_core(user=user, training=training), cold_core()
    factory = Mock(side_effect=[first, complete])
    session = NativeGameSession(factory, lambda _: None, game_pid=lambda: 51)
    with pytest.raises(NteCoreError):
        session.inspect()
    assert first.closed and not first.calls and not first.handlers
    with pytest.raises(NteCoreError):
        session.inventory_client()
    assert factory.call_count == 1
    from src.services.native_session import inspection
    monkeypatch.setattr(inspection, "monotonic", lambda: 10**10)
    lease = session.inventory_client()
    try:
        assert session.inspect()["equipment"]["ready"]
        assert "native_equipment_state_batch_v1" in lease.hello_result["capabilities"]
        with pytest.raises(QuickWheelConnectionChanged):
            session.exchange_quick_wheel({"enabled": True}, None)
        assert not complete.equip_core.called and not complete.move_core_to_character.called
        assert not complete.closed and factory.call_count == 2
    finally:
        lease.close()
        session.close()


def test_startup_budget_does_not_invent_capabilities_or_drop_a_lease(monkeypatch):
    from src.services.native_session.inspection import NativePluginsStarting
    clock = [0.0]
    monkeypatch.setattr("src.services.native_session.inspection.monotonic", lambda: clock[0])
    monkeypatch.setattr("src.services.native_session.handoff.dps_battle_requested", lambda pid: False)
    cores = [cold_core(user=False, training=False) for _ in range(5)]
    factory = Mock(side_effect=cores)
    session = NativeGameSession(factory, lambda _: None, game_pid=lambda: 51)
    for t in (0.0, 0.5, 1.5, 3.0):
        clock[0] = t
        with pytest.raises(NativePluginsStarting):
            session.inventory_client()
    clock[0] = 5.0
    lease = session.inventory_client()
    try:
        assert "equipment" not in lease.hello_result["capabilities"]
        assert session.inspect()["equipment"] is None
        with pytest.raises(NotImplementedError):
            session.exchange_quick_wheel({"enabled": True}, None)
        assert factory.call_count == 5 and not cores[-1].closed
        assert all(c.closed and not c.calls for c in cores[:-1])
        assert not cores[-1].equip_core.called
    finally:
        lease.close()
        session.close()


def test_explicit_inspect_and_cooldown_recover_missing_capabilities_without_dropping_lease(monkeypatch):
    from src.services.native_session.inspection import NativePluginsStarting, REHANDSHAKE_COOLDOWN_SECONDS
    clock = [0.0]
    monkeypatch.setattr("src.services.native_session.inspection.monotonic", lambda: clock[0])
    monkeypatch.setattr("src.services.native_session.handoff.dps_battle_requested", lambda pid: False)
    degraded = [cold_core(user=False, training=True) for _ in range(5)]
    recovered = cold_core(user=True, training=True)
    factory = Mock(side_effect=[*degraded, recovered])
    session = NativeGameSession(factory, lambda _: None, game_pid=lambda: 51)
    for t in (0.0, 0.5, 1.5, 3.0):
        clock[0] = t
        with pytest.raises(NativePluginsStarting):
            session.inventory_client()
    clock[0] = 5.0
    lease = session.inventory_client()
    try:
        assert "equipment" not in lease.hello_result["capabilities"]
        # 冷却期内被动 inspect 不重复重连。
        clock[0] = 5.0 + REHANDSHAKE_COOLDOWN_SECONDS - 1.0
        assert session.inspect(refresh=False)["equipment"] is None
        assert factory.call_count == 5
        # 显式“重新检测”立即原地重握手并升级租约底层连接，不丢弃库存租约。
        result = session.inspect(refresh=True)
        assert result["equipment"]["ready"] is True
        assert factory.call_count == 6
        assert degraded[-1].closed and not recovered.closed
        assert "equipment" in lease.hello_result["capabilities"]
        assert lease.fast_apply_identity()[1] == id(recovered)
    finally:
        lease.close()
        session.close()


def test_background_status_recovers_after_cooldown_and_skips_when_write_unknown(monkeypatch):
    from src.services.native_session.inspection import NativePluginsStarting, REHANDSHAKE_COOLDOWN_SECONDS
    clock = [0.0]
    monkeypatch.setattr("src.services.native_session.inspection.monotonic", lambda: clock[0])
    monkeypatch.setattr("src.services.native_session.handoff.dps_battle_requested", lambda pid: False)
    degraded = [cold_core(user=False, training=True) for _ in range(5)]
    recovered = cold_core(user=True, training=True)
    factory = Mock(side_effect=[*degraded, recovered])
    session = NativeGameSession(factory, lambda _: None, game_pid=lambda: 51)
    for t in (0.0, 0.5, 1.5, 3.0):
        clock[0] = t
        with pytest.raises(NativePluginsStarting):
            session.inventory_client()
    clock[0] = 5.0
    lease = session.inventory_client()
    try:
        # 写结果未知时绝不重连换底层连接。
        lease._write_outcome_unknown = True
        clock[0] = 5.0 + REHANDSHAKE_COOLDOWN_SECONDS + 1.0
        lease.status()
        assert factory.call_count == 5
        # 恢复正常后，冷却到期时后台 status 自动重握手恢复能力。
        lease._write_outcome_unknown = False
        lease.status()
        assert factory.call_count == 6
        assert "equipment" in lease.hello_result["capabilities"]
    finally:
        lease.close()
        session.close()


def test_startup_defers_bundle_until_pipe_and_rejects_changed_target(monkeypatch):
    from src.services.native_session.handoff import DpsBattlePending
    from src.services.native_session.inspection import NativePluginsStarting
    pid, peer = [None], set()
    monkeypatch.setattr("src.services.native_session.handoff.dps_battle_requested", peer.__contains__)
    stale, partial, ready = cold_core(pid=52), cold_core(training=False), cold_core(pid=53)
    factory = Mock(side_effect=[stale, partial, ready])
    session = NativeGameSession(factory, lambda _: None, game_pid=lambda: pid[0])
    with pytest.raises(NativePluginsStarting):
        session.inspect()
    factory.assert_not_called()
    pid[0] = 51
    for core in (stale, partial):
        with pytest.raises(NativePluginsStarting):
            session.inspect()
        assert core.closed and not core.calls
    pid[0] = 53
    peer.add(53)
    with pytest.raises(DpsBattlePending):
        session.inspect()
    assert factory.call_count == 2
    peer.clear()
    assert session.inspect()["equipment"]["ready"]
    session.close()


def test_hud_startup_wait_does_not_mark_disabled_card_failed(tmp_path):
    from types import SimpleNamespace
    from tests.plugins.test_plugins import make_service
    service, session, core, _ = make_service(tmp_path)
    session._game_pid = lambda: None
    service.update(cooldown=True)
    service.observe(SimpleNamespace(game_running=True))
    assert service.status_for("cooldown") == "等待原生插件就绪"
    assert service.status_for("enemy_bars") == "未启用"
    assert not core.is_running
    session.close()
