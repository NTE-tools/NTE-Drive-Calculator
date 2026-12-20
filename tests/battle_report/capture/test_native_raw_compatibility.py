# 原生排错不可用时只接受 Core 明确的启动前拒绝，不能重发不确定请求。
import threading
from unittest.mock import Mock

import pytest

from src.integrations.native_core.nte_core_protocol import NteCoreRequestContext, NteCoreRpcError
from src.services.battle_report.capture.lifecycle import start_battle_capture


def rejected(domain="NATIVE_RAW_CAPTURE_UNAVAILABLE", code=-32000):
    return NteCoreRpcError({"code": code, "data": {"domain_code": domain}})


def start(client, *, source="native", enabled=True, guard=lambda: None, stop=None):
    return start_battle_capture(
        client, source=source, raw_capture_enabled=enabled, require_start=guard,
        stop_event=stop or threading.Event(), on_wait=lambda _: None, stop_timeout_seconds=1,
    )


def modes(client):
    return [call.kwargs["raw_capture"] for call in client.start_capture.call_args_list]


@pytest.mark.parametrize("method", [None, "capture.start"])
def test_old_component_falls_back_for_one_capture_only(method):
    client = Mock(hello_result={})
    error = rejected()
    if method is not None:
        error.request_context = NteCoreRequestContext(method, None, None, True)
    client.start_capture.side_effect = [error, {}, {}]
    assert start(client)
    assert start(client)
    assert modes(client) == ["enabled", "disabled", "enabled"]
    first, second = client.start_capture.call_args_list[:2]
    assert second.kwargs == dict(first.kwargs, raw_capture="disabled")


@pytest.mark.parametrize("source,enabled,error", [
    ("packet", True, rejected()), ("native", False, rejected()),
    ("native", True, rejected("CAPTURE_BUSY")), ("native", True, rejected(code=-32001)),
    ("native", True, TimeoutError()), ("native", True, RuntimeError("NATIVE_RAW_CAPTURE_UNAVAILABLE")),
])
def test_no_implicit_retry(source, enabled, error):
    client = Mock(hello_result={})
    client.start_capture.side_effect = error
    with pytest.raises(type(error)):
        start(client, source=source, enabled=enabled)
    assert client.start_capture.call_count == 1


def test_rejection_from_another_method_does_not_retry():
    client = Mock(hello_result={})
    error = rejected()
    error.request_context = NteCoreRequestContext("native.plugins.controls", None, None, True)
    client.start_capture.side_effect = [error, {}]
    with pytest.raises(NteCoreRpcError):
        start(client)
    assert modes(client) == ["enabled"]


def test_guard_failure_is_not_a_capture_rejection():
    client = Mock(hello_result={})
    with pytest.raises(NteCoreRpcError):
        start(client, guard=Mock(side_effect=[rejected(), None]))
    client.start_capture.assert_not_called()


def test_permission_and_cancel_are_rechecked():
    client = Mock(hello_result={})
    client.start_capture.side_effect = rejected()
    with pytest.raises(PermissionError):
        start(client, guard=Mock(side_effect=[None, PermissionError()]))
    assert modes(client) == ["enabled"]
    stop = threading.Event()

    def cancel(**_):
        stop.set()
        raise rejected()

    client.start_capture.side_effect = cancel
    assert not start(client, stop=stop)
    assert modes(client) == ["enabled", "enabled"]


def test_second_rejection_propagates():
    client = Mock(hello_result={})
    client.start_capture.side_effect = rejected()
    with pytest.raises(NteCoreRpcError):
        start(client)
    assert modes(client) == ["enabled", "disabled"]


def test_old_native_provider_saves_report_and_warns(tmp_path):
    from src.observability import OperationContext
    from src.services.battle_report.capture.service import BattleCaptureService
    from tests.battle_report.capture.test_battle_capture_axis_service import _Writer, _wait_until
    from tests.battle_report.capture.test_battle_native_capture_lifecycle import _NativeCore

    class Legacy(_NativeCore):
        def start_capture(self, **kwargs):
            if kwargs["raw_capture"] == "enabled":
                raise rejected()
            return super().start_capture(**kwargs)

    core, writer = Legacy(), _Writer()
    service = BattleCaptureService(
        operation_guard=lambda _: None, required_source="native",
        client_factory=lambda: core, summary_writer=writer,
        raw_capture_enabled=True, raw_capture_directory=tmp_path,
        operation_context=OperationContext.create("battle_report"),
    )
    try:
        service.start()
        assert core.capture_started.wait(3)
        assert _wait_until(lambda: not service.is_running)
        assert service.state.persistence_status == "saved"
        assert "不支持保存原始采集数据" in service.state.message
        assert writer.record is not None and core.stop_calls == 1
    finally:
        service.close(timeout=3)
