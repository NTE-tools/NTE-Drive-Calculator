# 校验原生轻量实时查询、首击观察、容量预警和完整的最终读取。
from __future__ import annotations

import pytest

from src.integrations.native_core.nte_core_battle_client import capture_capacity
from src.integrations.native_core.nte_core import NteCoreClient
from src.integrations.native_core.nte_core_protocol import NteCoreProtocolError, NteCoreTimeoutError
from src.observability import OperationContext
from src.services.battle_report.capture.service import BattleCaptureService
from tests.battle_report.capture.test_battle_capture_axis_service import _Writer, _wait_until
from tests.battle_report.capture.test_battle_native_capture_lifecycle import _NativeCore


CAPABILITY = "native_battle_live_record_v1"


def counters():
    return dict(used_bytes=80, limit_bytes=100, hit_rows=3, retained_rows=1, discarded_rows=1,
                pending_rows=1, hit_limit=20, buff_rows=1, buff_limit=10, context_rows=2,
                context_limit=10, dropped_records=None, dropped_contexts=None)


class Client(_NativeCore):
    get_battle_record = NteCoreClient.get_battle_record
    get_battle_axis = NteCoreClient.get_battle_axis

    def __init__(self, supported):
        _NativeCore.__init__(self, auto_end=False)
        self.hello_result["capabilities"] = [CAPABILITY] if supported else []
        self.queries = []
        self.scopes = []

    def call(self, method, params=None):
        if method == "battle.get_axis":
            return _NativeCore.get_battle_axis(self, **params)
        self.queries.append(method)
        if method == "battle.get_live_record" and len(self.queries) == 1:
            raise NteCoreTimeoutError(method, 10)
        assert set(params) == {"battle_record_id", "subtract_time_stop"}
        response = _NativeCore.get_battle_record(self, **params)
        meta = response["native_capture"]
        meta.update(scopeAttempts={"combat": {"attemptId": "1"}},
                    contextEvents=[{"kind": "combat_context", "snapshotChanges": {"team": {"revision": "1"}}}])
        if method == "battle.get_live_record":
            meta.update(live_projection=CAPABILITY, live_capacity=counters())
        else:
            meta["contextEvents"].append({"kind": "raw_combat_action", "payload": "x" * 30000})
            meta.update(buffEvents=[{"event": "fixture"}], lifecycleEvents=[{"stage": "fixture"}])
        if self.finalized and self.hello_result["capabilities"]:
            response["capture_operation_id"] = response["battle_record_id"]
            meta.update(providerId="fixture-provider", captureId="battle-1", seq="8",
                        hitCount="3", contextCount="2", effectEventCount="1",
                        live_capacity=dict(counters(), dropped_records=0, unresolved_records=2))
        return response

    def observe_battle_scopes(self, record, *, final=False, stop_requested=None):
        meta = record["native_capture"]
        contexts = [event for event in meta["contextEvents"] if event["kind"] == "combat_context"]
        self.scopes.append((final, meta["scopeAttempts"], contexts))


@pytest.mark.parametrize("supported", [True, False])
def test_live_projection_and_full_final_record(supported):
    core, writer = Client(supported), _Writer()
    service = BattleCaptureService(operation_guard=lambda _: None, required_source="native",
        client_factory=lambda: core, summary_writer=writer,
        operation_context=OperationContext.create("battle_report"))
    states = []
    service.add_state_handler(states.append)
    service.start()
    try:
        assert _wait_until(lambda: bool(writer.pages), timeout=4)
        assert service.is_running and core.stop_calls == 0
        if supported:
            assert set(core.queries) == {"battle.get_live_record"}
            assert service.capacity["warning"] and service.capacity["dropped_records"] is None
            service.capacity["used_bytes"] = 1
            assert service.capacity["used_bytes"] == 80
            # 查询恢复本身有一次状态通知。下一轮计数不变时不应再独立推送。
            assert _wait_until(lambda: any("查询已恢复" in state.message for state in states))
            recovered = len(states)
            polls = len(core.scopes)
            assert _wait_until(lambda: len(core.scopes) > polls)
            assert len(states) == recovered and states[-1].capacity["warning"]
            with pytest.raises(TypeError):
                states[-1].capacity["used_bytes"] = 1
        else:
            assert set(core.queries) == {"battle.get_record"}
            assert service.capacity is None
            assert all(state.capacity is None for state in states)
    finally:
        service.close(timeout=3)
    assert service.state.persistence_status == "saved"
    confirm = "battle.get_live_record" if supported else "battle.get_record"
    assert core.stop_calls == 1 and core.queries[-2:] == ["battle.get_record", confirm]
    assert core.scopes[0][0] is False and core.scopes[-1][0] is True
    assert core.scopes[0][1:] == core.scopes[-1][1:]
    native = writer.record["native_capture"]
    assert native["buffEvents"] and native["lifecycleEvents"]
    assert native["contextEvents"][-1]["kind"] == "raw_combat_action"
    assert "live_projection" not in native
    if supported:
        assert service.capacity["dropped_records"] == 0
        assert service.capacity["unresolved_records"] == 2
        assert service.state.capacity == service.capacity


@pytest.mark.parametrize("change", ["generation", "provider", "scope", "count", "sha", "clock", "summary",
                                    "transport", "marker", "gone", "timeout"])
def test_confirmation_drift_never_retries_or_saves_the_first_response(change):
    class Changed(Client):
        def call(self, method, params=None):
            response = super().call(method, params)
            if method != "battle.get_live_record":
                return response
            native = response["native_capture"]
            if change == "generation":
                response["generation"] = "3"
            elif change == "provider":
                native["providerId"] = "other"
            elif change == "scope":
                native["scopeAttempts"]["combat"]["attemptId"] = "4"
            elif change == "count":
                native["effectEventCount"] = "3"
            elif change == "sha":
                self.executable_sha256 = "b" * 64
            elif change == "clock":
                response["ended_at_unix"] += 1
            elif change == "summary":
                response["summary"]["total_damage"] += 1
            elif change == "transport":
                native["transportComplete"] = False
            elif change == "marker":
                native.pop("live_projection")
            elif change == "gone":
                return None
            else:
                raise NteCoreTimeoutError(method, 10)
            return response

    core, writer = Changed(True), _Writer()
    core.finalized = True
    service = BattleCaptureService(operation_guard=lambda _: None, required_source="native",
        client_factory=lambda: core, summary_writer=writer,
        operation_context=OperationContext.create("battle_report"))
    with pytest.raises((NteCoreProtocolError, NteCoreTimeoutError)):
        service._read_final_axis(core, expected_core_sha256=core.executable_sha256)
    assert core.queries == ["battle.get_record", "battle.get_live_record"]
    assert writer.final_generation is None and writer.record is None


def test_without_verified_component_identity_both_final_calls_stay_complete():
    core, writer = Client(True), _Writer()
    core.finalized = True
    service = BattleCaptureService(operation_guard=lambda _: None, required_source="native",
        client_factory=lambda: core, summary_writer=writer,
        operation_context=OperationContext.create("battle_report"))
    record = service._read_final_axis(core)
    assert core.queries == ["battle.get_record", "battle.get_record"]
    assert record["native_capture"]["buffEvents"]


def test_projection_cannot_be_saved_and_invalid_metrics_do_not_invent_capacity():
    with pytest.raises(NteCoreProtocolError):
        capture_capacity({"native_capture": {"live_projection": CAPABILITY}}, projected=False)
    for invalid in (None, {}, dict(counters(), hit_rows=1), dict(counters(), used_bytes=True),
                    dict(counters(), context_limit=0), dict(counters(), used_bytes=101)):
        assert capture_capacity({"native_capture": {"live_capacity": invalid}}, projected=False) is None
    for metric in ("buff_rows", "context_rows"):
        usage = dict(counters(), used_bytes=1, **{metric: 9})
        capacity = capture_capacity({"native_capture": {"live_capacity": usage}}, projected=False)
        assert capacity["warning"]
        assert capacity["source_dropped_records"] is None
    usage = dict(counters(), used_bytes=0, dropped_records=0, unresolved_records=25)
    assert not capture_capacity({"native_capture": {"live_capacity": usage}}, projected=False)["warning"]


def test_warning_boundary_and_loss_are_independent():
    from src.domain.battle_report.capture.capacity import capacity_alerts

    for used, expected in ((79, ()), (80, ("bytes",)), (100, ("bytes",))):
        raw = dict(counters(), used_bytes=used, dropped_records=0, buff_rows=0, context_rows=0)
        value = capture_capacity({"native_capture": {"live_capacity": raw}}, projected=False)
        assert capacity_alerts(value) == (expected, False)
        assert value["warning"] == bool(expected)
        raw["dropped_contexts"] = 1
        lost = capture_capacity({"native_capture": {"live_capacity": raw}}, projected=False)
        assert capacity_alerts(lost) == (expected, True)
        assert lost["warning"]
