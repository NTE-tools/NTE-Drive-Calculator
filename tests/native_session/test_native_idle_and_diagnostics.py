# 验证闲置连接释放不打断活跃功能，以及通信日志不携带用户正文。
import json
from threading import Event, Thread

import pytest

from src.integrations.native_core import native_transport_diagnostics as diagnostics
from tests.native_session.test_native_game_session import make_session


def test_idle_connection_closes_and_next_operation_reconnects():
    session, clients = make_session()
    session.inspect()
    assert session.close_if_idle()
    assert clients[0].closed
    assert not session.close_if_idle()
    session.inspect()
    assert len(clients) == 2
    session.close()


def test_idle_release_preserves_battle_and_hud():
    session, clients = make_session()
    battle = session.battle_client()
    assert not session.close_if_idle()
    assert not clients[0].closed
    battle.close()
    clients[0].hello_result["capabilities"].append("native_hud_v1")
    session.configure_hud({"cooldown": True, "enemy_bars": False}, connect=True)
    assert not session.close_if_idle()
    session.configure_hud({"cooldown": False, "enemy_bars": False}, connect=False)
    assert session.close_if_idle()


def test_idle_release_preserves_inventory_owner():
    session, clients = make_session()
    session.inspect()
    clients[0].hello_result["capabilities"].append("native_inventory_dto_v1")
    lease = session.inventory_client()
    assert not session.close_if_idle()
    lease.close()
    assert session.close_if_idle()


def test_idle_release_does_not_cancel_concurrent_read():
    session, clients = make_session()
    session.inspect()
    entered, release = Event(), Event()
    def read():
        with session._snapshot_scope(lambda: None):
            entered.set()
            release.wait(2)
    thread = Thread(target=read)
    thread.start()
    try:
        assert entered.wait(1)
        assert not session.close_if_idle()
        assert not clients[0].closed
    finally:
        release.set()
        thread.join(2)
        session.close()


def test_transport_diagnostics_never_include_response_text(monkeypatch):
    rows = []
    monkeypatch.setattr(diagnostics, "log_event", lambda *a, **kw: rows.append(kw))
    raw = '{"private_account":"sensitive-value"'
    with pytest.raises(json.JSONDecodeError) as error:
        json.loads(raw)
    diagnostics.invalid_json(raw, error.value, executable_sha256="a" * 64, exit_code=1)
    assert rows[0]["newline_complete"] is False
    assert rows[0]["line_chars"] == len(raw)
    assert "sensitive" not in str(rows)
    diagnostics.output_diagnostic('nte_core_output {"outcome":"timeout","elapsed_ms":5000,"bytes_total":6000,"bytes_written":4096,"body":"secret"}')
    assert rows[1]["bytes_written"] == 4096
    assert "secret" not in str(rows)
    diagnostics.output_diagnostic('nte_core_output {"outcome":"secret","elapsed_ms":1}')
    diagnostics.output_diagnostic('nte_core_output {"outcome":[]}')
    assert len(rows) == 2


def test_runtime_costs_are_bounded_and_omit_extra_fields(monkeypatch):
    rows = []
    monkeypatch.setattr(diagnostics, "log_event", lambda *a, **kw: rows.append(kw))
    counter = {"calls":2,"total_us":150,"max_us":100,"account":"secret"}
    status = {"native_status":{"runtimePerformance":{"version":1,"snapshot_pulse":counter,"snapshot_read":counter}}}
    logger = diagnostics.RuntimeCostLog()
    logger.observe(status)
    logger.observe(status)
    assert len(rows) == 1
    assert "secret" not in str(rows)


def test_incomplete_revision_backs_off_but_new_revision_can_progress():
    from src.services.native_session.inventory import NativeSnapshotChanges
    now = [0.0]
    changes = NativeSnapshotChanges(clock=lambda: now[0])
    row = {"domain":"inventory","revision":"1","ready":True,"dirty":True,"domainKey":"synthetic"}
    status = {"providerId":"synthetic", "domains":[row]}
    assert changes.needs_refresh(status, "inventory")
    for delay in (1, 2, 4, 8, 10, 10):
        assert changes.defer(status, "inventory") == delay
        assert not changes.needs_refresh(status, "inventory")
        now[0] += delay
        assert changes.needs_refresh(status, "inventory")
    changes.defer(status, "inventory")
    row["revision"] = "2"
    changes.needs_refresh(status, "inventory")
    now[0] += 0.3
    assert changes.needs_refresh(status, "inventory")
    changes.accept(status, "inventory")
    row["dirty"] = False
    assert not changes.needs_refresh(status, "inventory")


def test_notification_diagnostics_only_include_bounded_counters(monkeypatch):
    rows = []
    monkeypatch.setattr(diagnostics, "log_event", lambda *a, **kw: rows.append(kw))
    counter = {"calls": 0, "total_us": 0, "max_us": 0}
    notice = {"type": 1, "calls": 2, "items": 1, "empty": 1,
              "invalid": 0, "last_monotonic_ms": 100, "payload": "private"}
    costs = {"version": 1, "snapshot_pulse": counter, "snapshot_read": counter,
             "inventory_notifications": [notice, dict(notice, type=256), dict(notice, items=-1)]}
    diagnostics.RuntimeCostLog().observe({"native_status": {"runtimePerformance": costs}})
    notices = rows[0]["counters"]["inventory_notifications"]
    assert len(notices) == 1 and notices[0]["items"] == 1
    assert "private" not in str(rows)


def test_refresh_diagnostics_preserve_unknown_and_only_log_safe_fields(monkeypatch):
    rows = []
    monkeypatch.setattr(diagnostics, "log_event", lambda *a, **kw: rows.append(kw))
    observer = diagnostics.SnapshotReadLog()
    observer.refresh({
        "ready": False, "dirty": "private", "recordCount": 1609, "sourceRecordCount": True,
        "missing": ["object_domain_not_ready", "private payload", {"secret": 1}],
        "domainKey": "private-key", "records": ["private record"],
        "collectionWork": {"version": 1, "steps": 400, "active_us": 1700,
                           "rows_read": 1, "rows_reused": 1608, "rows_removed": -1, "incremental": True,
                           "elapsed_us": -1, "max_step_us": True, "secret": "private"},
    }, {"domain": "inventory", "scope": "all_items"}, 20.25)
    assert len(rows) == 1
    row = rows[0]
    assert row["scope"] == "all_items" and row["ready"] is False
    assert row["collection_work"] == {"steps": 400, "active_us": 1700,
                                      "rows_read": 1, "rows_reused": 1608, "incremental": True}
    assert row["missing_count"] == 3 and row["missing_codes"] == ["object_domain_not_ready"]
    assert "private" not in str(row) and "sourceRecordCount" not in row and "dirty" not in row
    observer.refresh({}, {"domain": "character"}, 1)
    assert "collection_work" not in rows[1] and "ready" not in rows[1]


def test_inventory_source_change_waits_without_stopping_shared_core():
    from src.integrations.native_core.nte_core_protocol import NteCoreRpcError
    session, clients = make_session()
    session.inspect()
    client = clients[0]
    client.hello_result["capabilities"].append("native_inventory_dto_v1")
    def changed(method, _params):
        if method == "native.snapshot.refresh":
            raise NteCoreRpcError({"code": -32001, "message": "source_changed"})
    client.on_call = changed
    lease = session.inventory_client()
    try:
        lease.start_capture(profile="inventory")
        state = lease.status()
        assert state["capture_status"] == "running" and not state["native_snapshot_ready"]
        assert "自动重读" in state["message"]
        assert not client.closed and not client.aborted
    finally:
        lease.close()
        session.close()


def test_dps_request_preserves_manual_inventory_and_active_writes(monkeypatch):
    from tests.native_session.test_native_equipment_session import EquipmentCore
    from src.services.native_session.session import NativeGameSession

    jobs = []
    requests = set()
    monkeypatch.setattr("src.services.native_session.handoff.dps_battle_requested", requests.__contains__)
    core = EquipmentCore()
    session = NativeGameSession(lambda: core, lambda _cap: None, game_pid=lambda: 27)
    lease = session.inventory_client()
    requests.add(27)
    assert not session.yield_to_dps(jobs.append)
    lease.start()
    lease.close()
    requests.clear()
    lease = session.inventory_client(automatic=True)
    with lease.equipment_batch():
        requests.add(27)
        assert not session.yield_to_dps(jobs.append)
        lease.start()
    assert not jobs
    lease.close()
    assert session.yield_to_dps(jobs.append)
    jobs.pop()()


@pytest.mark.parametrize("owner", ["battle", "wheel", "performance", "trace", "hud"])
def test_dps_request_never_interrupts_other_owners(owner, monkeypatch):
    requests = set()
    monkeypatch.setattr("src.services.native_session.handoff.dps_battle_requested", requests.__contains__)
    jobs = []
    session, clients = make_session()
    session._game_pid = lambda: 88
    session.inspect()
    battle = None
    if owner == "battle":
        battle = session.battle_client()
    elif owner == "wheel":
        session._quick_wheel_active = True
    elif owner == "performance":
        session._performance_owner = (clients[0], None)
    elif owner == "trace":
        session._performance_trace_active = True
    else:
        clients[0].hello_result["capabilities"].append("native_hud_v1")
        session.configure_hud({"cooldown": True, "enemy_bars": False}, connect=True)
    requests.add(88)
    assert not session.yield_to_dps(jobs.append)
    assert not clients[0].closed and not jobs
    if battle:
        battle.close()
    session.close()


def test_dps_hud_owner_can_yield_and_manual_reconnect_waits(monkeypatch):
    from src.integrations.native_core.nte_core_protocol import NteCoreError

    session, clients = make_session()
    requests = set()
    monkeypatch.setattr("src.services.native_session.handoff.dps_battle_requested", requests.__contains__)
    session._game_pid = lambda: 42
    session.inspect()
    clients[0].hello_result["capabilities"].append("native_hud_v1")
    result = session.configure_hud({"cooldown": True, "enemy_bars": False}, connect=True)
    result["controller"] = "dps"
    requests.add(42)
    jobs = []
    assert session.yield_to_dps(jobs.append)
    jobs.pop()()
    with pytest.raises(NteCoreError):
        session.inspect()
    assert len(clients) == 1 and clients[0].closed
    requests.clear()
    assert not session.yield_to_dps(jobs.append)
    session.inspect()
    assert len(clients) == 2
    session.close()


def test_hud_wait_during_dps_battle_is_not_a_plugin_failure(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from tests.plugins.test_plugins import make_service

    service, session, core, _ = make_service(tmp_path)
    session._game_pid = lambda: 42
    peer = {42}
    monkeypatch.setattr("src.services.native_session.handoff.dps_battle_requested", peer.__contains__)
    service.update(cooldown=True)
    service.observe(SimpleNamespace(game_running=True))
    assert service.status_for("cooldown") == "等待战报结束"
    assert service.status_for("enemy_bars") == "未启用"
    assert not core.is_running
    peer.clear()
    service.observe(SimpleNamespace(game_running=True))
    assert core.is_running and service.status_for("cooldown") == "运行中"
    session.close()


def test_first_off_syncs_once_per_live_client_and_after_dps(tmp_path):
    from types import SimpleNamespace
    from tests.plugins.test_plugins import make_service
    from src.domain.preferences.plugin_settings import PluginSettings

    dps = [False]
    service, session, core, _ = make_service(tmp_path, lambda: dps[0])
    core.hello_result["capabilities"].append("native_plugins_pause_v1")
    original = core.call

    def reply(method, params=None, **kw):
        result = original(method, params, **kw)
        if method == "native.plugins.pause":
            return dict(params)
        return dict(result, controller="calc") if method == "native.hud.configure" else result

    core.call = reply
    probe = SimpleNamespace(game_running=True)
    service.observe(probe)
    assert not core.is_running
    session.inspect()
    assert not any(name == "native.hud.configure" for name, _ in core.calls)
    lease = session.battle_client()
    before = len(core.calls)
    off = ("native.hud.configure", PluginSettings().payload())
    service.observe(probe)
    service.observe(probe)
    assert core.calls[before:] == [off]
    assert not off[1]["cooldown"] and not off[1]["enemy_bars"]
    dps[0] = True
    service.observe(probe)
    service.observe(probe)
    dps[0] = False
    service.observe(probe)
    service.observe(probe)
    assert core.calls[before:] == [off, ("native.plugins.pause", {"paused": True}),
                                   ("native.plugins.pause", {"paused": False}), off]
    assert session.battle_active and not core.closed
    lease.close()
    session.close()
    session.inspect()
    before = len(core.calls)
    service.observe(probe)
    assert core.calls[before:] == [off]
    session.close()


@pytest.mark.parametrize("blocked", ["dps", "unknown", "paused", "denied", "no_game"])
def test_first_off_never_claims_inactive_session(tmp_path, blocked):
    from types import SimpleNamespace
    from tests.plugins.test_plugins import make_service

    service, session, core, policy = make_service(tmp_path, lambda: {"dps": True, "unknown": None}.get(blocked, False))
    session.inspect()
    policy.settings.paused = blocked == "paused"
    policy.enabled = blocked != "denied"
    service.observe(SimpleNamespace(game_running=blocked != "no_game"))
    assert not any(name == "native.hud.configure" for name, _ in core.calls)
    session.close()
