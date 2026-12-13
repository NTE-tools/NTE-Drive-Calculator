# 验证共享状态读取合并、连接隔离及业务忙碌不会撤销背包租约。
from threading import Event, Thread

import pytest

from src.integrations.native_core.nte_core_protocol import NteCoreRpcError, NteCoreProcessError
from src.services.inventory.sync.capture_wait import InventorySyncCancelled
from src.services.native_session.session import NativeGameSession
from tests.native_session.test_native_game_session import FakeNativeCore


def inventory_session():
    core = FakeNativeCore()
    core.hello_result['capabilities'].append('native_inventory_dto_v1')
    session = NativeGameSession(lambda: core, lambda _cap: None)
    return session, core, session.inventory_client()


def test_busy_background_inspection_preserves_inventory_and_connection():
    session, core, lease = inventory_session()
    error = NteCoreRpcError({'code': -32000, 'message': 'native_status_pending',
                            'data': {'domain_code': 'REQUEST_IN_PROGRESS'}})
    core.status = lambda: (_ for _ in ()).throw(error)
    try:
        with pytest.raises(NteCoreRpcError):
            session.inspect(refresh=False, check_equipment=False)
        assert not core.closed and not session._failed
        assert lease.start() is lease
    finally:
        lease.close()
        session.close()


def test_performance_query_joins_inflight_inspection_without_second_rpc():
    session, core, lease = inventory_session()
    entered, release = Event(), Event()
    failures = []
    observed, completed = [], Event()

    def status():
        entered.set()
        assert release.wait(3)
        return {'native_status': {'ready': True}}

    def inspect():
        try:
            session.inspect(refresh=False, check_equipment=False)
        except Exception as error:
            failures.append(error)

    core.status = status
    original_call = core.call
    core.call = lambda method, params=None, **kw: original_call(method, params, **kw)
    worker = Thread(target=inspect)
    worker.start()
    def observe():
        try:
            observed.append(session.read_performance_status())
        except Exception as error:
            failures.append(error)
        finally:
            completed.set()
    observer = Thread(target=observe)
    try:
        assert entered.wait(2)
        observer.start()
        assert not completed.wait(.05)
        assert sum(method == 'core.status' for method, _ in core.calls) == 1
        assert not core.closed
    finally:
        release.set()
        worker.join(3)
        observer.join(3)
        lease.close()
        session.close()
    assert not worker.is_alive() and not observer.is_alive() and not failures
    assert observed == [(core, {'native_status': {'ready': True}})]


def test_new_connection_does_not_join_old_inflight_status():
    from src.services.native_session.inspection import NativeStatusQueries
    queries = NativeStatusQueries()
    old, new = FakeNativeCore(), FakeNativeCore()
    entered, release = Event(), Event()
    results = []
    def old_status():
        entered.set()
        assert release.wait(3)
        return {'source': 'old'}
    old.status = old_status
    new.status = lambda: {'source': 'new'}
    worker = Thread(target=lambda: results.append(queries.read(old)))
    worker.start()
    try:
        assert entered.wait(2)
        assert queries.read(new) == {'source': 'new'}
    finally:
        release.set()
        worker.join(3)
    assert results == [{'source': 'old'}]
    assert queries.read(new) == {'source': 'new'}
    assert len(new.calls) == 2  # A completed response is never reused as a fresh sample.


def test_trace_stop_never_follows_reconnected_client():
    from src.services.native_session.performance_control import control_performance_trace
    session, core, lease = inventory_session()
    replacement = FakeNativeCore()
    for client in (core, replacement):
        client.hello_result['capabilities'].append('native_performance_trace_v1')
    try:
        lease.start()
        context = session._current_context()
        control_performance_trace(session, {'action': 'start', 'trace_id': 'original', 'services': 1}, context)
        replacement.start()
        session._client = replacement
        with pytest.raises(LookupError, match='采样所属连接已改变'):
            control_performance_trace(session, {'action': 'stop', 'trace_id': 'original', 'services': 1}, context)
        assert not any(method == 'native.performance.trace' for method, _ in replacement.calls)
    finally:
        session._client = core
        lease.close()
        session.close()


def test_dead_transport_cancels_with_explicit_recoverable_reason():
    session, core, lease = inventory_session()
    core.status = lambda: (_ for _ in ()).throw(NteCoreProcessError('closed', return_code=1))
    try:
        with pytest.raises(NteCoreProcessError):
            session.inspect(refresh=False, check_equipment=False)
        assert core.closed
        with pytest.raises(InventorySyncCancelled) as caught:
            lease.start()
        assert caught.value.reason == 'connection_lost'
    finally:
        lease.close()
        session.close()


def test_background_inspection_waits_for_battle_start_without_losing_connection():
    from concurrent.futures import ThreadPoolExecutor

    core = FakeNativeCore()
    session = NativeGameSession(lambda: core, lambda _: None)
    lease = session.battle_client()
    entered, release, inspecting, overlap = Event(), Event(), Event(), Event()
    start = core.start_capture

    def delayed_start(**kwargs):
        entered.set()
        assert release.wait(5)
        return start(**kwargs)

    def inspect():
        inspecting.set()
        return session.inspect(refresh=False, check_equipment=False)

    def on_call(method, _params):
        if method == "core.status" and not release.is_set():
            overlap.set()

    core.start_capture = delayed_start
    core.on_call = on_call
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(lease.start_capture, profile="combat")
            try:
                assert entered.wait(2)
                status = pool.submit(inspect)
                assert inspecting.wait(2)
                assert not overlap.wait(0.2)
            finally:
                release.set()
            pending.result(timeout=2)
            assert status.result(timeout=2)["status"]["native_status"]["ready"]
        assert not overlap.is_set() and not core.aborted and not core.closed
        assert [name for name, _ in core.calls].count("capture.start") == 1
    finally:
        lease.close()
        session.close()


def test_start_timeout_is_not_replayed_and_does_not_block_later_inspection():
    core = FakeNativeCore()
    session = NativeGameSession(lambda: core, lambda _: None)
    lease = session.battle_client()
    error = NteCoreRpcError({"code": -32001, "message": "control_timeout"})

    def timeout(**kwargs):
        core.calls.append(("capture.start", kwargs))
        raise error

    core.start_capture = timeout
    try:
        with pytest.raises(NteCoreRpcError) as caught:
            lease.start_capture(profile="combat")
        assert caught.value is error
        assert session.inspect(check_equipment=False)["status"]["native_status"]["ready"]
        assert [name for name, _ in core.calls].count("capture.start") == 1
    finally:
        lease.close()
        session.close()


def test_standalone_capture_releases_its_idle_connection_after_stop():
    core = FakeNativeCore()
    session = NativeGameSession(lambda: core, lambda _: None)
    lease = session.battle_client()
    try:
        lease.start_capture(profile="combat")
        lease.stop_capture()
        lease.close()
        assert core.closed and not session.battle_active
    finally:
        lease.close()
        session.close()


def test_cancel_while_inspection_is_in_flight_never_sends_start():
    from concurrent.futures import CancelledError, ThreadPoolExecutor

    core = FakeNativeCore()
    session = NativeGameSession(lambda: core, lambda _: None)
    entered, release, waiting, cancelled = Event(), Event(), Event(), Event()

    def check():
        waiting.set()
        if cancelled.is_set():
            raise CancelledError()

    def on_call(method, _params):
        if method == "core.status":
            entered.set()
            assert release.wait(5)

    lease = session.battle_client(check=check)
    waiting.clear()
    core.on_call = on_call
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            inspection = pool.submit(session.inspect, check_equipment=False)
            try:
                assert entered.wait(2)
                start = pool.submit(lease.start_capture, profile="combat")
                assert waiting.wait(2)
                cancelled.set()
                with pytest.raises(CancelledError):
                    start.result(timeout=2)
            finally:
                release.set()
            inspection.result(timeout=2)
        assert all(method != "capture.start" for method, _ in core.calls)
    finally:
        lease.close()
        session.close()


@pytest.mark.parametrize("already_leased", [False, True])
def test_inspection_yields_after_status_when_battle_is_waiting(already_leased):
    from concurrent.futures import ThreadPoolExecutor

    core = FakeNativeCore()
    session = NativeGameSession(lambda: core, lambda _: None)
    entered, release, waiting = Event(), Event(), Event()
    checks = 0

    def check():
        nonlocal checks
        if entered.is_set():
            checks += 1
            if checks >= 3:  # 至少经过一次有界等锁复核，不靠 sleep 猜线程顺序。
                waiting.set()

    def on_call(method, _params):
        if method == "core.status":
            entered.set()
            assert release.wait(5)

    lease = session.battle_client(check=check) if already_leased else None
    core.on_call = on_call

    def start():
        nonlocal lease
        if lease is None:
            lease = session.battle_client(check=check)
        lease.start_capture(profile="combat")

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            inspection = pool.submit(session.inspect, refresh=False, check_equipment=False)
            try:
                assert entered.wait(2)
                request = pool.submit(start)
                assert waiting.wait(2)
            finally:
                release.set()
            request.result(timeout=2)
            assert [method for method, _ in core.calls] == ["core.status", "capture.start"]
            with pytest.raises(InventorySyncCancelled) as exc:
                inspection.result(timeout=2)
            assert exc.value.reason == "battle_requested"
        assert not core.closed and not core.aborted
        assert session.inspect(check_equipment=False)["status"]["native_status"]["ready"]
    finally:
        if lease is not None:
            lease.close()
        session.close()


def test_control_timeout_reports_rpc_time_and_releases_only_borrowed_lease(monkeypatch):
    from contextlib import ExitStack
    from src.observability import OperationContext
    from src.services.battle_report.capture import service

    core = FakeNativeCore()
    session = NativeGameSession(lambda: core, lambda _: None)
    session.inspect(check_equipment=False)
    clock = [100.0]
    metrics, failed = {}, Event()

    def timeout(**kwargs):
        core.calls.append(("capture.start", kwargs))
        clock[0] += 5.0
        raise NteCoreRpcError({"code": -32001, "message": "control_timeout"})

    def observe(_level, event, *_args, **fields):
        if event == "battle_report.capture_failed":
            metrics.update(fields)
            failed.set()

    monkeypatch.setattr("src.services.native_session.session.monotonic", lambda: clock[0])
    monkeypatch.setattr(service, "log_event", observe)
    core.start_capture = timeout
    capture = service.BattleCaptureService(
        client_factory=session.battle_client, required_source="native", reservation=ExitStack(),
        operation_context=OperationContext.create("battle_report"), operation_guard=lambda _: None,
    )
    try:
        capture.start()
        assert failed.wait(2)
        assert metrics["before_start_ms"] >= metrics["client_ready_ms"] >= 0
        assert metrics["start_wait_ms"] == 0 and metrics["start_rpc_ms"] == 5000
        assert [m for m, _ in core.calls if m.startswith("capture.")] == ["capture.start"]
        assert not session.battle_active and not core.aborted and not core.closed
        assert session.inspect(check_equipment=False)["status"]["native_status"]["ready"]
    finally:
        capture.close(timeout=2)
        session.close()
