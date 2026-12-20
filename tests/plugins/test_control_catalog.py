# 验证声明驱动的控件发现、偏好恢复、所有权与手动请求的单次派发。
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from tests.plugins.test_plugins import make_service


LIVE = SimpleNamespace(game_running=True)
OFFLINE = SimpleNamespace(game_running=False)
METHOD = "native.plugins.controls"
KEY = "user.sample_hint"


def descriptor(key=KEY, kind="toggle", value=False, **extra):
    return {
        "key": key, "kind": kind, "group": "interaction", "title": "提示",
        "description": "显示提示。", "value": value, "phase": "idle",
        "lifecycle": {"toggle": "restore", "status": "observe"}.get(kind, "manual"),
        "binding": "fixture/1", **extra,
    }


class Catalog:
    def __init__(self, tmp_path, probe=None):
        self.service, self.session, self.core, self.policy = make_service(tmp_path, probe)
        self.core.hello_result["capabilities"].extend([
            "native_plugin_controls_v1", "native_plugins_pause_v1",
        ])
        self.original = self.core.call
        self.core.call = self.call
        self.items = [descriptor(waiting="等待打开列表")]
        self.writes, self.queries = [], 0
        self.before_query = self.after_write = None

    def call(self, method, params=None, **kwargs):
        if method == "native.plugins.pause":
            return params
        if method != METHOD:
            assert not method.startswith("native.plugins.")
            return self.original(method, params, **kwargs)
        if not params:
            self.queries += 1
            if self.before_query:
                self.before_query()
            return {"version": 1, "controls": deepcopy(self.items), "managed": ["hud", "visibility"]}
        self.writes.append(params)
        row = next(row for row in self.items if row["key"] == params["key"])
        if row["kind"] != "action":
            row["value"] = params["value"]
        if self.after_write:
            self.after_write(row)
        return {"version": 1, "controls": [deepcopy(row)], "managed": []}

    def open(self):
        self.service.request_discovery()
        self.service.observe(LIVE)
        assert self.service.controls and not self.service.discovery_error

    def change(self, value, key=KEY, binding="fixture/1"):
        self.service.update_control(key, value, binding=binding)


def test_idle_discovery_and_reconnect_restore_only_preferences(tmp_path):
    c = Catalog(tmp_path)
    c.service.observe(LIVE)
    assert not c.core.is_running and not c.queries
    c.session.inspect()
    c.service.observe(LIVE)
    assert [v.key for v in c.service.controls] == [KEY]
    assert not c.writes
    c.change(True)
    assert not c.writes
    c.items[0]["phase"] = "waiting"
    c.service.apply_current()
    assert c.service.status_for(KEY) == "等待打开列表"
    assert c.writes == [{"key": KEY, "binding": "fixture/1", "value": True}]
    c.items[0]["phase"] = "active"
    c.service.apply_current()
    assert c.service.status_for(KEY) == "运行中"
    data = (tmp_path / "plugins.json").read_text(encoding="utf8")
    assert KEY in data and "fixture" not in data and "等待打开列表" not in data
    c.session.close()
    assert [p["value"] for p in c.writes] == [True, False]

    restarted = Catalog(tmp_path)
    restarted.items[0]["binding"] = "fixture/2"
    restarted.service.observe(LIVE)
    assert restarted.writes == [{"key": KEY, "binding": "fixture/2", "value": True}]
    restarted.items[0]["value"] = False
    restarted.service.observe(LIVE)
    assert not restarted.service.control_value(KEY)
    assert not restarted.service.store.load().switch_payload().get(KEY)
    restarted.session.close()
    assert len(restarted.writes) == 1


def test_explicit_discovery_has_no_side_effects_before_game_and_mode(tmp_path):
    c = Catalog(tmp_path)
    c.service.request_discovery()
    c.service.observe(OFFLINE)
    assert not c.core.is_running
    c.policy.enabled = False
    c.service.request_discovery()
    c.service.observe(LIVE)
    assert not c.core.is_running and not c.queries
    c.policy.enabled = True
    c.open()
    assert not c.writes
    c.session.close()


def test_unqualified_preferences_are_not_imported_or_dispatched(tmp_path):
    path = tmp_path / "plugins.json"
    path.write_text(json.dumps({"test_panel": True, "teach_all": True, "hp": False,
                                "dynamic_switches": {"test_pick": True, "teach_all": True}}), encoding="utf8")
    c = Catalog(tmp_path)
    assert c.service.controls == ()
    c.service.observe(LIVE)
    assert not c.queries and not c.core.is_running
    c.items = [descriptor("combat.test_panel", group="replay"), descriptor("user.test_pick")]
    c.open()
    assert not c.service.settings.hp and not c.service.settings.switch_payload()
    assert not c.writes
    assert not c.service.can_update_control("teach_all")
    assert not c.service.can_update_control("training.teach_all")
    for key in ("test_panel", "combat.test_panel", "teach_all", "dynamic_switches"):
        with pytest.raises(PermissionError):
            c.service.update(**{key: True})
    c.change(True, "user.test_pick")
    saved = json.loads(path.read_text(encoding="utf8"))
    assert saved["dynamic_switches"] == {"user.test_pick": True}
    assert "test_panel" not in saved and "teach_all" not in saved
    c.session.close()


def test_unavailable_declared_preferences_are_dormant_until_present(tmp_path):
    key = "combat.test_sync"
    (tmp_path / "plugins.json").write_text(
        json.dumps({"dynamic_switches": {key: True}, "hp": False}), encoding="utf8",
    )
    c = Catalog(tmp_path)
    c.service.observe(LIVE)
    assert not c.writes and not c.service.can_update_control(key)
    assert c.service.settings.switch_payload() == {key: True} and not c.service.settings.hp
    assert c.service.status_for(key) == "组件需更新"
    c.items.append(descriptor(key, group="replay"))
    c.service.observe(LIVE)
    assert c.writes == [{"key": key, "binding": "fixture/1", "value": True}]
    c.items.pop()
    c.service.observe(LIVE)
    assert c.service.settings.switch_payload()[key]
    c.session.close()


@pytest.mark.parametrize("bad", [
    {"key": "cooldown"}, {"key": "test_panel"}, {"key": "user.bad/key"}, {"kind": "rpc"},
    {"value": 1}, {"binding": ""}, {"phase": "unknown"}, {"lifecycle": "manual"},
    {"title": "<a>"}, {"title": "a" * 49}, {"description": "a\nb"}, {"command": 12},
    {"kind": "choice", "lifecycle": "manual", "value": 1, "choices": [{"label": "A", "value": True}]},
    {"kind": "integer", "lifecycle": "manual", "value": 4, "min": 0, "max": 3},
])
def test_catalog_fault_freezes_last_view_without_writes(tmp_path, bad):
    c = Catalog(tmp_path)
    c.open()
    controls = c.service.controls
    c.items[0].update(bad)
    c.service.observe(LIVE)
    assert c.service.discovery_error and c.service.controls == controls
    assert not c.service.can_update_control(KEY)
    with pytest.raises((RuntimeError, ValueError, PermissionError)):
        c.change(True)
    assert not c.writes
    c.session.close()


def test_discovery_timeout_and_duplicates_do_not_promote_stale_controls(tmp_path):
    c = Catalog(tmp_path)
    c.open()
    c.items.append(deepcopy(c.items[0]))
    c.service.observe(LIVE)
    assert c.service.discovery_error and not c.service.can_update_control(KEY)
    c.items.pop()
    c.before_query = lambda: (_ for _ in ()).throw(TimeoutError())
    c.service.observe(LIVE)
    assert c.service.discovery_error and not c.service.can_update_control(KEY)
    c.before_query = None
    c.service.observe(LIVE)
    assert not c.service.discovery_error and c.service.can_update_control(KEY)
    with pytest.raises((ValueError, PermissionError)):
        c.change(True, binding="stale")
    c.session.close()


def test_choice_integer_action_and_status_only_use_explicit_changes(tmp_path):
    c = Catalog(tmp_path)
    c.items = [
        descriptor("user.number", "integer", 4, min=0, max=10),
        descriptor("user.detail", "choice", 2, choices=[{"label": "低", "value": 2}, {"label": "高", "value": 8}]),
        descriptor("combat.show", "action", None), descriptor("training.tip", "status", "准备完成"),
    ]
    c.open()
    assert c.service.control_value("training.tip") == "准备完成"
    assert not c.service.can_update_control("training.tip")
    for key, value in [("user.number", 11), ("user.number", True), ("user.detail", 5),
                       ("combat.show", False), ("training.tip", "changed")]:
        with pytest.raises((ValueError, PermissionError)):
            c.change(value, key)
    for key, value in [("user.number", 8), ("user.detail", 8), ("combat.show", True)]:
        c.change(value, key)
        assert not c.service.can_update_control(key)
    assert not c.writes
    c.service.apply_current()
    assert c.service.status_for("combat.show") == "已受理"
    assert c.service.control_value("user.detail") == 8
    c.service.observe(LIVE)
    c.session.close()
    assert sorted((row["key"], row["value"]) for row in c.writes) == [
        ("combat.show", True), ("user.detail", 8), ("user.number", 8),
    ]
    assert not (tmp_path / "plugins.json").exists()


@pytest.mark.parametrize("event", ["reload", "dps", "timeout", "revoke", "scope", "shutdown"])
def test_manual_commands_never_replay_or_outlive_owner(tmp_path, event):
    dps = [False]
    c = Catalog(tmp_path, probe=lambda: dps[0])
    scope = [1]
    c.session._context_key = lambda: scope[0]
    c.items = [descriptor("combat.show", "action", None)]
    c.open()
    c.change(True, "combat.show")
    if event == "reload":
        c.items[0]["binding"] = "fixture/2"
    if event == "dps":
        dps[0] = True
    if event == "timeout":
        c.after_write = lambda row: (_ for _ in ()).throw(TimeoutError())
    if event == "revoke":
        c.policy.enabled = False
    if event == "scope":
        scope[0] = 2
    if event == "shutdown":
        c.session.close()
    c.service.apply_current()
    if event == "timeout":
        assert c.service.status_for("combat.show") == "显示未确认"
    dps[0] = False
    c.policy.enabled = True
    c.service.request_discovery()
    c.service.observe(LIVE)
    c.session.close()
    assert len(c.writes) == int(event == "timeout")


def test_preference_recovers_only_from_explicit_non_dispatch(tmp_path):
    from src.integrations.native_core.nte_core_protocol import NteCoreRpcError

    (tmp_path / "plugins.json").write_text(json.dumps({"dynamic_switches": {KEY: True}}), encoding="utf8")
    c = Catalog(tmp_path)
    c.items = [descriptor(KEY, group="interaction", waiting="等待打开列表")]
    attempts = []

    def startup(method, params=None, **kwargs):
        if method == METHOD and params:
            attempts.append(params.copy())
            if len(attempts) == 1:
                raise NteCoreRpcError({"code": -32000, "message": "Core error",
                                       "data": {"domain_code": "NATIVE_PLUGIN_CONTROL_NOT_DISPATCHED"}})
        return c.call(method, params, **kwargs)

    c.core.call = startup
    c.service.observe(LIVE)
    assert c.service.status_for(KEY) == "等待原生插件就绪"
    assert not c.writes and not c.service.discovery_error
    assert c.service.store.load().switch_payload()[KEY]
    c.after_write = lambda row: row.update(phase="waiting")
    c.service.observe(LIVE)
    assert len(attempts) == 2 and c.queries == 2 and len(c.writes) == 1
    assert c.service.status_for(KEY) == "等待打开列表"
    c.items[0]["phase"] = "active"
    c.service.observe(LIVE)
    assert c.service.status_for(KEY) == "运行中" and len(c.writes) == 1
    c.session.close()


def test_control_does_not_claim_or_close_an_undispatched_switch(tmp_path):
    from src.integrations.native_core.nte_core_protocol import NteCoreRpcError

    c = Catalog(tmp_path)
    c.items = [descriptor(KEY, group="interaction")]
    c.open()
    c.change(True, KEY)
    requests = []

    def reject(method, params=None, **kwargs):
        if method == METHOD and params:
            requests.append(params.copy())
            raise NteCoreRpcError({"code": -32000, "message": "Core error",
                                   "data": {"domain_code": "NATIVE_PLUGIN_CONTROL_NOT_DISPATCHED"}})
        return c.call(method, params, **kwargs)

    c.core.call = reject
    c.service.observe(LIVE)
    c.items[0].update(value=True, phase="active")  # 外部开启，不转移所有权。
    c.service.observe(LIVE)
    c.session.close()
    assert [r["value"] for r in requests] == [True]


def test_unconfirmed_toggle_checks_again_without_repeating_write(tmp_path):
    c = Catalog(tmp_path)
    c.open()
    c.change(True)

    def stale_ack(row):
        row["value"] = False
        raise TimeoutError

    c.after_write = stale_ack
    c.service.apply_current()
    c.service.observe(LIVE)
    assert c.service.status_for(KEY) == "显示未确认"
    assert len(c.writes) == 1
    c.after_write = None
    c.items[0].update(value=True, phase="active")
    c.service.observe(LIVE)
    assert c.service.status_for(KEY) == "运行中"
    c.policy.enabled = False
    c.service.apply_current()
    assert not c.service.store.load().switch_payload().get(KEY)
    assert [p["value"] for p in c.writes] == [True, False]
    c.session.close()


def test_existing_external_toggle_not_overwritten_on_exit(tmp_path):
    c = Catalog(tmp_path)
    c.items[0]["value"] = True
    c.open()
    c.change(True)
    c.service.apply_current()
    c.session.close()
    assert not c.writes


def test_manual_request_expired_while_permissions_changed_before_worker(tmp_path):
    c = Catalog(tmp_path)
    c.policy.operation_revision = 3
    c.items = [descriptor("combat.show", "action", None)]
    c.open()
    c.change(True, "combat.show")
    c.policy.operation_revision = 5
    assert not c.service.can_update_control("combat.show")
    c.service.apply_current()
    assert not c.writes
    c.service.observe(LIVE)
    c.change(True, "combat.show")
    c.policy.enabled = False
    c.service.apply_mode_policy()
    c.policy.enabled = True
    c.service.apply_current()
    assert not c.writes
    c.session.close()


def test_failed_status_probe_cannot_defer_a_one_shot_command(tmp_path):
    phase = [False]

    def probe():
        if phase[0] == "offline":
            raise RuntimeError("unknown controller")
        return phase[0]

    c = Catalog(tmp_path, probe=probe)
    c.items = [descriptor("combat.show", "action", None)]
    c.open()
    c.change(True, "combat.show")
    phase[0] = "offline"
    c.service.apply_current()
    assert not c.writes and not c.service.can_update_control("combat.show")
    phase[0] = False
    c.service.apply_current()
    assert not c.writes
    c.session.close()


def test_waiting_action_is_not_available_before_ready(tmp_path):
    c = Catalog(tmp_path)
    c.items = [descriptor("user.preview", "action", None, phase="waiting")]
    c.open()
    assert not c.service.can_update_control("user.preview")
    with pytest.raises(PermissionError):
        c.change(True, "user.preview")
    assert not c.writes
    c.session.close()


def test_malformed_reply_never_replays_a_pending_action(tmp_path):
    c = Catalog(tmp_path)
    c.items = [descriptor("user.preview", "action", None)]
    c.open()
    c.change(True, "user.preview")
    c.after_write = lambda data: data.update(binding="fixture/2")
    c.service.apply_current()
    assert not c.service.can_update_control("user.preview")
    assert c.service.status_for("user.preview") == "显示未确认"
    c.service.observe(LIVE)
    assert c.service.controls[0].binding == "fixture/2"
    c.session.close()
    assert len(c.writes) == 1


def test_non_preference_payload_is_never_restored(tmp_path):
    settings = tmp_path / "plugins.json"
    settings.write_text(json.dumps({
        "hp": False,
        "dynamic_switches": {"command": True, "user.value": 1, "user.unknown": True,
                             "training.action": True, "user.history": {"binding": "foreign"}},
    }), encoding="utf8")
    c = Catalog(tmp_path)
    c.items = [descriptor("training.action", "action", None)]
    c.open()
    assert not c.service.settings.hp
    assert c.service.settings.switch_payload().get("user.unknown") is True
    assert not ({"user.value", "user.history", "command"} & c.service.settings.switch_payload().keys())
    c.session.close()
    assert not c.writes


def test_faulty_catalog_does_not_overwrite_old_preference(tmp_path):
    c = Catalog(tmp_path)
    c.open()
    c.change(True)
    c.service.apply_current()
    c.items[0]["binding"] = ""
    c.items[0]["value"] = False
    c.service.observe(LIVE)
    assert c.service.discovery_error and not c.service.can_update_control(KEY)
    assert c.service.control_value(KEY) is True and c.service.store.load().switch_payload()[KEY]
    assert len(c.writes) == 1
    c.session.close()


def test_discovery_uses_live_binding_without_claiming_a_hud_or_sync(tmp_path):
    c = Catalog(tmp_path)
    c.policy.allowed = lambda cap, automatic=False: not automatic
    starts = []
    previous = c.core.start

    def refresh_binding():
        starts.append(object())
        c.items[0]["binding"] = f"process/{len(starts)}"
        previous()

    c.core.start = refresh_binding
    c.items = [descriptor("combat.preview", "action", None)]
    c.open()
    for _ in range(3):
        c.service.observe(LIVE)
        assert not c.session.close_if_idle()
        assert c.core.is_running and c.service.can_update_control("combat.preview")
    c.change(True, "combat.preview", "process/1")
    c.service.apply_current()
    assert c.writes == [{"key": "combat.preview", "binding": "process/1", "value": True}]
    assert c.service.release_discovery()
    c.service.apply_current()
    assert not c.service.release_discovery() and not c.core.is_running
    assert not any(name == "native.hud.configure" for name, _ in c.core.calls)
    c.open()
    assert c.service.controls[0].binding == "process/2" and len(starts) == 2
    c.session.close()


def test_pausing_discovery_does_not_block_dps_or_close_existing_battle(tmp_path):
    dps = [False]
    c = Catalog(tmp_path, probe=lambda: dps[0])
    c.policy.allowed = lambda cap, automatic=False: not automatic
    c.open()
    dps[0] = True
    c.service.observe(LIVE)
    assert not c.core.is_running and not c.service.can_update_control(KEY)
    dps[0] = False
    c.service.observe(LIVE)
    assert c.core.is_running and c.service.can_update_control(KEY)
    lease = c.session.battle_client()
    c.service.release_discovery()
    c.service.apply_current()
    assert c.session.battle_active and c.core.is_running
    lease.close()
    c.session.close()


def test_external_value_is_displayed_without_implicit_control(tmp_path):
    c = Catalog(tmp_path)
    c.items[0].update(value=True, phase="active")
    c.open()
    assert c.service.control_value(KEY) and not c.service.settings.switch_payload()
    assert c.service.status_for(KEY) == "游戏内已启用"
    c.session.close()
    assert not c.writes


def test_external_toggle_can_be_closed_once_without_owning_future_changes(tmp_path):
    c = Catalog(tmp_path)
    c.items[0].update(value=True, phase="waiting")
    c.open()
    c.after_write = lambda row: row.update(phase="active" if row["value"] else "idle")
    for count in (1, 2):
        assert c.service.control_value(KEY) and c.service.can_update_control(KEY)
        c.change(False)
        assert c.service.status_for(KEY) == "等待应用" and c.service.control_value(KEY)
        assert not c.service.can_update_control(KEY)
        c.service.apply_current()
        assert not c.service.control_value(KEY) and not c.service.store.load().switch_payload()[KEY]
        assert len(c.writes) == count and c.writes[-1]["value"] is False
        c.items[0].update(value=True, phase="active")
        c.service.observe(LIVE)
        # 另一端再次启用后只跟随真实状态，不用上一次关的偏好抢回控制权。
        assert c.service.control_value(KEY) and len(c.writes) == count
    c.change(False)
    c.service.apply_current()
    c.change(True)
    c.service.apply_current()
    assert c.service.control_value(KEY) and c.service.status_for(KEY) == "运行中"
    c.session.close()
    assert [w["value"] for w in c.writes] == [False, False, False, True, False]


@pytest.mark.parametrize("interruption", ["changed", "removed", "dps", "mode", "session"])
def test_explicit_external_off_cannot_cross_a_change_of_owner(tmp_path, interruption):
    dps = [False]
    c = Catalog(tmp_path, probe=lambda: dps[0])
    c.items[0].update(value=True, phase="active")
    c.open()
    c.change(False)
    if interruption == "changed":
        c.items[0]["binding"] = "fixture/2"
    elif interruption == "removed":
        c.items.clear()
    elif interruption == "dps":
        dps[0] = True
    elif interruption == "mode":
        c.policy.enabled = False
    else:
        c.session.close()
    c.service.apply_current()
    dps[0] = False
    c.policy.enabled = True
    c.service.observe(LIVE)
    c.session.close()
    assert not c.writes


def test_close_timeout_keeps_last_observation_until_requery_without_replay(tmp_path):
    c = Catalog(tmp_path)
    c.items[0].update(value=True, phase="active")
    c.open()
    c.change(False)

    def missing_ack(row):
        row["value"] = True
        raise TimeoutError

    c.after_write = missing_ack
    c.service.apply_current()
    assert c.service.control_value(KEY) and not c.service.can_update_control(KEY)
    c.service.observe(LIVE)
    assert c.service.control_value(KEY) and c.service.status_for(KEY) == "显示未确认"
    assert c.service.can_update_control(KEY) and len(c.writes) == 1
    c.items[0].update(value=False, phase="idle")
    c.service.observe(LIVE)
    assert not c.service.control_value(KEY) and c.service.status_for(KEY) == "未启用"
    c.session.close()
    assert [r["value"] for r in c.writes] == [False]


@pytest.mark.parametrize("removed", [True, False])
def test_retired_control_does_not_pin_or_receive_shutdown(tmp_path, removed):
    c = Catalog(tmp_path)
    c.policy.allowed = lambda cap, automatic=False: not automatic
    c.open()
    c.change(True)
    c.service.apply_current()
    c.items[:] = [] if removed else [descriptor(KEY, "status", "可用")]
    c.service.observe(LIVE)
    c.service.release_discovery()
    c.service.apply_current()
    assert c.service.store.load().switch_payload()[KEY]
    assert not c.core.is_running
    started = []
    c.core.start = lambda: started.append(True)
    c.service.observe(LIVE)
    assert not started
    c.session.close()
    assert len(c.writes) == 1


@pytest.mark.parametrize("withdraw", ["control", "capability"])
def test_missing_timed_out_switch_is_not_replayed_when_same_binding_returns(tmp_path, withdraw):
    c = Catalog(tmp_path)
    c.open()
    c.change(True)

    def missing_ack(row):
        row["value"] = False
        raise TimeoutError

    c.after_write = missing_ack
    c.service.apply_current()
    caps = c.core.hello_result["capabilities"]
    if withdraw == "control":
        row = c.items.pop()
    else:
        caps.remove("native_plugin_controls_v1")
    c.service.observe(LIVE)
    assert not c.service.controls and not c.service.can_update_control(KEY)
    if withdraw == "control":
        c.items.append(row)
    else:
        caps.append("native_plugin_controls_v1")
    c.service.observe(LIVE)
    assert c.service.status_for(KEY) == "显示未确认"
    assert len(c.writes) == 1
    c.session.close()


def test_missing_capability_prevents_stale_exit_write(tmp_path):
    c = Catalog(tmp_path)
    c.open()
    c.change(True)
    c.service.apply_current()
    c.core.hello_result["capabilities"].remove("native_plugin_controls_v1")
    c.session.close()
    assert [request["value"] for request in c.writes] == [True]


def test_withdrawn_item_does_not_interfere_with_other_teardown(tmp_path):
    c = Catalog(tmp_path)
    c.items.append(descriptor("user.retained"))
    c.open()
    c.change(True)
    c.change(True, "user.retained")
    c.service.apply_current()
    c.items.pop(0)
    c.service.observe(LIVE)
    c.session.close()
    assert [(r["key"], r["value"]) for r in c.writes] == [
        (KEY, True), ("user.retained", True), ("user.retained", False),
    ]


def test_revoked_permission_does_not_disable_an_external_toggle(tmp_path):
    c = Catalog(tmp_path)
    c.items[0].update(value=True, phase="active")
    c.open()
    c.change(True)
    c.service.apply_current()
    c.policy.enabled = False
    c.service.apply_current()
    c.session.close()
    assert not c.writes

def test_removed_controls_do_not_restore_write_or_close(tmp_path):
    blocked = ("combat.demo_console", "combat.sync_demo", "user.decompose_select", "user.equip_preset")
    path = tmp_path / "plugins.json"
    path.write_text(json.dumps({"dynamic_switches": dict.fromkeys(blocked, True)}), encoding="utf8")
    c = Catalog(tmp_path)
    c.items = [descriptor(key, value=True, group="display") for key in blocked] + [descriptor()]
    c.open()
    assert [control.key for control in c.service.controls] == [KEY]
    assert not c.service.settings.switch_payload()
    for key in blocked:
        assert not c.service.can_update_control(key)
        with pytest.raises(PermissionError):
            c.change(False, key)
    c.change(True)
    assert json.loads(path.read_text(encoding="utf8"))["dynamic_switches"] == {KEY: True}
    c.service.apply_current()
    c.session.close()
    assert [row["key"] for row in c.writes] == [KEY, KEY]
