# 由单一应用所有者持有原生 Core，租约隔离战报并保护同步与退出边界。
from __future__ import annotations
from threading import Event, RLock
from contextlib import contextmanager
from concurrent.futures import CancelledError
from time import monotonic
from typing import Any, Callable
from src.integrations.native_core.nte_core import NteCoreClient
from src.integrations.native_core.nte_core_protocol import NteCoreError, NteCoreRpcError, NteCoreTimeoutError, NteCoreProtocolError, hud_receipt_matches
from src.integrations.native_core.snapshots.native_inventory_snapshot import NativeSnapshotPending, read_native_projection
from src.integrations.native_core.snapshots.native_snapshot_baseline import NativeSnapshotBaseline
from src.integrations.native_core.snapshots.native_raw_snapshot import read_native_raw_domain
from src.services.inventory.sync.capture_wait import InventorySyncCancelled
from src.services.native_session.handoff import DpsBattlePending, NativeHandoff
from src.services.native_session.inventory import require_current_sync_revision
from src.services.native_session.inspection import _inspect_snapshot
from src.services.native_session.inspection import NativeStatusQueries, PluginStartup
from src.services.native_session.quick_wheel import exchange_quick_wheel
from src.services.native_session.performance_control import (
    configure_performance, read_performance_status, control_performance_trace, supports_performance_trace,
)
from src.integrations.native_core.native_transport_diagnostics import (
    RuntimeCostLog, SnapshotReadLog, archive_failed, archive_unavailable,
)

SNAPSHOT_DOMAINS = ("character", "inventory", "team", "environment")
NATIVE_REFRESH_TIMEOUT_SECONDS = 65.0
NATIVE_BATTLE_HANDOFF_TIMEOUT_SECONDS = 10.0
NATIVE_EQUIPMENT_CAPABILITIES = frozenset({"equipment", "native_equipment_v1"})
class NativeGameSession(NativeHandoff):
    _inspect_snapshot = _inspect_snapshot

    def __init__(
        self, factory: Callable[[], NteCoreClient], guard: Callable[[str], None],
        context_key: Callable[[], object] | None = None,
        diagnostics_enabled: Callable[[], bool] | None = None,
        game_pid: Callable[[], int | None] | None = None,
    ) -> None:
        self._factory, self._guard, self._context_key = factory, guard, context_key
        self._game_pid, self._target_pid = game_pid, None
        self._yielding = False
        self._diagnostics_enabled = diagnostics_enabled
        self._diagnostics_applied = None
        self._visibility_request = self._hud_applied = self._plugins_paused = None
        self._quick_wheel_active = False
        self._quick_wheel_client = None
        self._performance_active = False
        self._performance_owner = None
        self._performance_trace_active = False
        self._runtime_cost_log = RuntimeCostLog()
        self._snapshot_read_log = SnapshotReadLog()
        self._connected_context: object = None
        self._client: NteCoreClient | None = None
        self._lock = RLock()
        self._snapshot_lock = RLock()
        self._status_queries = NativeStatusQueries()
        self._startup = PluginStartup()
        self._performance_trace_owner = None
        self._inventory_lease = None
        self._lease: NativeBattleLease | None = None
        self._closing = False
        self._close_requested = Event()
        self._permanently_closed = Event()
        self._hud_enable_epoch = object()
        self._failed = False
        self._snapshots_disabled = False
        self._refresh_active = None
        self._battle_requested = Event()
        self._baseline = NativeSnapshotBaseline()

    def exchange_quick_wheel(self, payload, context_key):
        return exchange_quick_wheel(self, payload, context_key)

    def read_performance_status(self):
        return read_performance_status(self)

    def configure_performance(self, payload, context_key):
        return configure_performance(self, payload, context_key)

    def supports_performance_trace(self) -> bool | None:
        return supports_performance_trace(self)

    def control_performance_trace(self, payload, context_key):
        return control_performance_trace(self, payload, context_key)

    @property
    def battle_active(self) -> bool:
        with self._lock:
            return self._lease is not None

    def _current_context(self) -> object:
        return self._context_key() if self._context_key is not None else None

    def _context_matches(self) -> bool:
        return self._connected_context == self._current_context()

    def _connect(self) -> NteCoreClient:
        if self._closing or self._close_requested.is_set():
            raise RuntimeError("原生会话正在收尾，等待当前战报结束。")
        if self._yielding and self.dps_requested():
            raise DpsBattlePending("等待战报结束")
        if self._client is None and self._lease is not None:
            raise RuntimeError("失效的原生战报租约尚未释放，不能重连。")
        if self._client is None and self._refresh_active is not None:
            raise RuntimeError("原生刷新正在收尾，暂时不能重连。")
        if self._client is not None and (
            self._failed or not self._context_matches() or not self._client.is_running
        ):
            if self._lease is not None:
                raise RuntimeError("当前原生战报尚未释放失效会话，不能重连。")
            self._finish_close()
        if self._client is None:
            context = self._current_context()
            if self._game_pid is not None:
                self._target_pid = self._game_pid()
                if self.dps_requested():
                    raise DpsBattlePending("等待战报结束")
                self._startup.before_connect(self._target_pid, context)
            client = self._factory()
            try:
                if self._close_requested.is_set():
                    raise RuntimeError("原生连接已取消。")
                client.start()
                if self._close_requested.is_set():
                    raise RuntimeError("原生连接已取消。")
                if not client.native_capture:
                    raise RuntimeError("原生会话来源不符，未连接。")
                if context != self._current_context():
                    raise RuntimeError("原生连接期间账号上下文已改变。")
                if self._game_pid is not None:
                    if self.dps_requested():
                        raise DpsBattlePending("等待战报结束")
                    self._startup.check_hello(client, self._target_pid)
            except Exception:
                client.close()
                raise
            self._client = client
            self._runtime_cost_log = RuntimeCostLog()
            self._snapshot_read_log = SnapshotReadLog()
            self._baseline = NativeSnapshotBaseline()
            client.add_event_handler("event.native.diagnostics.error", archive_failed)
            self._connected_context = context
            self._failed = False
            self._snapshots_disabled = False
        if self._diagnostics_enabled is not None:
            enabled = bool(self._diagnostics_enabled())
            applied = (self._client, enabled)
            if applied != self._diagnostics_applied:
                capabilities = (self._client.hello_result or {}).get("capabilities", ())
                if "native_snapshot_archive_v1" in capabilities:
                    try:
                        self._client.call("native.diagnostics.configure", {"enabled": enabled})
                    except NteCoreRpcError as error:
                        if error.domain_code != "NATIVE_SNAPSHOT_ARCHIVE_WRITE_FAILED":
                            raise
                        archive_failed()
                elif enabled:
                    archive_unavailable()
                self._diagnostics_applied = applied
        return self._client

    def inspect(self, *, refresh: bool = False, check_equipment: bool = True) -> dict[str, Any]:
        with self._snapshot_scope(self._check_inspection):
            return self._inspect_snapshot(refresh=refresh, check_equipment=check_equipment)

    def _check_inspection(self, client=None):
        self._guard("native_sync")
        self._check_snapshot_priority()
        if self._close_requested.is_set() or (client is not None and (
            self._client is not client or not self._context_matches()
        )):
            if client is None:
                raise RuntimeError("原生会话正在收尾。")
            raise InventorySyncCancelled("原生检测已停止或账号上下文已改变。")

    def _check_snapshot_priority(self):
        if self._battle_requested.is_set():
            raise InventorySyncCancelled("本次原生刷新已让出会话，正在开始战报。", reason="battle_requested")

    @contextmanager
    def _snapshot_scope(self, check):
        while True:
            check()
            if self._snapshot_lock.acquire(timeout=0.1):
                break
        try:
            check()
            yield
        finally:
            self._snapshot_lock.release()

    def _refresh_snapshot(self, client, params, check):
        started = monotonic()
        token = object()
        with self._lock:
            check()
            if self._lease is not None:
                raise NativeSnapshotPending("正在采集原生战报，结束后再刷新背包或角色状态。")
            self._refresh_active = token
            read_log = self._snapshot_read_log
        try:
            result = client.call("native.snapshot.refresh", params, timeout=NATIVE_REFRESH_TIMEOUT_SECONDS,
                                 check_cancelled=check)
            check()
            read_log.refresh(result, params, (monotonic() - started) * 1000)
            return result
        except (InventorySyncCancelled, CancelledError, PermissionError, NteCoreTimeoutError):
            # 刷新持有连接时禁止战报争用；取消只终止本次刷新。
            with self._lock:
                abort = self._refresh_active is token and self._client is client and self._lease is None
                if abort:
                    self._client = None
                    self._failed = True
            if abort:
                client.abort()
            raise
        finally:
            with self._lock:
                if self._refresh_active is token:
                    self._refresh_active = None

    def inventory_client(self, *, automatic=False):
        from src.services.native_session.inventory import NativeInventoryLease
        with self._lock:
            self._guard("native_sync")
            self._check_snapshot_priority()
            if self._inventory_lease is not None:
                raise RuntimeError("已有背包同步使用原生会话。")
            client = self._connect()
            self._require_projection_capability(client, "inventory")
            self._inventory_lease = NativeInventoryLease(self, client, automatic=automatic)
            return self._inventory_lease

    @staticmethod
    def _require_projection_capability(client, domain):
        cap = "native_inventory_dto_v1" if domain == "inventory" else "native_character_profile_v1"
        capabilities = (client.hello_result or {}).get("capabilities", [])
        if cap not in capabilities or f"{domain}.snapshot.v1" not in capabilities:
            raise NteCoreRpcError({"code": -32001, "message": "当前原生组件不支持此项正式同步，请检查组件版本。",
                                   "data": {"domain_code": "NATIVE_CAPABILITY_MISSING"}})

    def _check_projection(self, client, check=None):
        with self._lock:
            self._check_snapshot_priority()
            try:
                self._guard("native_sync")
            except PermissionError as error:
                raise InventorySyncCancelled("原生同步权限已撤销。", reason="permission_revoked") from error
            if self._close_requested.is_set():
                raise InventorySyncCancelled("原生同步已停止。", reason="stop_requested")
            if self._client is not client or self._failed or not client.is_running:
                raise InventorySyncCancelled("原生采集连接已失效。", reason="connection_lost")
            if not self._context_matches():
                raise InventorySyncCancelled("账号上下文已改变。", reason="context_changed")
        if check is not None:
            check()

    def _read_projection(self, client, domain, check=None):
        current = lambda: self._check_projection(client, check)
        with self._snapshot_scope(current):
            self._check_projection(client, check)
            self._require_projection_capability(client, domain)
            baseline = self._baseline
            read_log = self._snapshot_read_log
            timings, counts = {}, {}
            completed = False
            failure_code = None
            failure_stage = None
            active_stage = None
            started = monotonic()
            refreshed_header = None
            try:
                def call(method, params):
                    nonlocal refreshed_header, active_stage
                    stage = {"native.snapshot.refresh": "refresh", "native.snapshot.status": "status",
                             "native.snapshot.page": "raw_pages"}.get(method, "projection_pages")
                    before = monotonic()
                    active_stage = stage
                    try:
                        if method == "native.snapshot.refresh":
                            refreshed_header = self._refresh_snapshot(client, params, current)
                            return refreshed_header
                        return client.call(method, params, check_cancelled=current)
                    finally:
                        timings[stage] = timings.get(stage, 0.0) + (monotonic() - before) * 1000
                        counts[stage] = counts.get(stage, 0) + 1
                tracked = "snapshot.changes.v1" in (client.hello_result or {}).get("capabilities", ())
                if tracked:
                    cached = baseline.get(domain, call("native.snapshot.status", {}))
                    if cached is not None and cached["projection"] is not None:
                        return cached["projection"]
                from src.integrations.native_core.snapshots.native_inline_snapshot import INLINE_RAW_CAPABILITY, InlineSnapshotPages
                inline = (InlineSnapshotPages(call, domain) if tracked and INLINE_RAW_CAPABILITY in
                          (client.hello_result or {}).get("capabilities", ()) else None)
                projection = read_native_projection(inline.call if inline else call, current, domain=domain)
                if tracked:
                    require_current_sync_revision(projection, call("native.snapshot.status", {}))
                    raw = (inline.read(projection, current) if inline else
                           read_native_raw_domain(call, current, domain, header=refreshed_header))
                    require_current_sync_revision(raw, call("native.snapshot.status", {}))
                    baseline.put(domain, raw, projection)
                completed = True
                return projection
            except NativeSnapshotPending:
                failure_code, failure_stage = "snapshot_pending", active_stage
                raise
            except (InventorySyncCancelled, CancelledError, PermissionError):
                failure_code, failure_stage = "cancelled", active_stage
                raise
            except NteCoreError as error:
                failure_stage = active_stage
                failure_code = (error.domain_code or error.message if isinstance(error, NteCoreRpcError)
                                else type(error).__name__)
                if domain == "inventory" and failure_code == "NATIVE_MAPPING_UNSUPPORTED":
                    baseline.discard(domain)
                if failure_code not in {"NATIVE_MAPPING_UNSUPPORTED", "NATIVE_SNAPSHOT_INCOMPLETE",
                                        "NATIVE_CAPABILITY_MISSING", "not_ready", "source_changed",
                                        "snapshot_not_found", "disabled", "control_timeout"}:
                    failure_code = type(error).__name__
                if isinstance(error, NteCoreRpcError) and (
                    error.domain_code in {"NATIVE_MAPPING_UNSUPPORTED", "NATIVE_SNAPSHOT_INCOMPLETE", "NATIVE_CAPABILITY_MISSING"}
                    or error.message in {"not_ready", "source_changed", "snapshot_not_found", "disabled"}
                    or (error.code == -32001 and error.message == "control_timeout")
                ):
                    raise
                with self._lock:
                    if self._client is client:
                        self._failed = True
                        if self._lease is None:
                            self._finish_close()
                raise

            finally:
                if "refresh" in counts or failure_code is not None:
                    read_log.projection(domain, completed=completed,
                        duration_ms=round((monotonic() - started) * 1000, 2),
                        failure_code=failure_code, failure_stage=failure_stage,
                        stage_duration_ms={key: round(value, 2) for key, value in timings.items()},
                        stage_call_count=counts)

    def read_all_items(self, client, check):
        from src.domain.inventory.all_item_snapshot import ALL_ITEMS_CAPABILITY
        from src.integrations.native_core.snapshots.native_all_item_snapshot import read_all_item_snapshot
        current = lambda: self._check_projection(client, check)
        with self._snapshot_scope(current):
            current()
            if ALL_ITEMS_CAPABILITY not in (client.hello_result or {}).get("capabilities", ()):
                raise NativeSnapshotPending("当前组件未声明全部物品读取能力。")

            def call(method, params):
                if method == "native.snapshot.refresh":
                    return self._refresh_snapshot(client, params, current)
                return client.call(method, params, check_cancelled=current)
            return read_all_item_snapshot(call, current)

    def read_furniture_snapshot(self, client, check):
        from src.services.native_session.furniture import read_furniture_snapshot
        return read_furniture_snapshot(self, client, check)

    def read_character_profiles(self, *, check=None):
        with self._lock:
            self._guard("native_sync")
            self._check_snapshot_priority()
            if check is not None:
                check()
            client = self._connect()
        return self._read_projection(client, "character", check)

    def _release_inventory(self, lease):
        with self._lock:
            if self._inventory_lease is lease:
                self._inventory_lease = None

    @contextmanager
    def _battle_handoff(self, check, *, lease=None):
        # 拿租约和冻结输入后派发启动，均须让在途检测在当前 RPC 结束后让路。
        with self._lock:
            check()
            if self._lease is not lease or self._battle_requested.is_set():
                raise RuntimeError("已有原生战报占用此会话。")
            self._battle_requested.set()
        acquired = False
        deadline = monotonic() + NATIVE_BATTLE_HANDOFF_TIMEOUT_SECONDS
        try:
            while True:
                check()
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise RuntimeError("原生刷新未能及时收尾，未开始战报，请稍后重试。")
                if self._snapshot_lock.acquire(timeout=min(0.1, remaining)):
                    acquired = True
                    break
            if lease is not None:
                # 派发阶段由已有租约和快照锁隔离；新检测排队等回执，不报告取消。
                self._battle_requested.clear()
                check()
            yield
        finally:
            if not acquired or lease is None:
                self._battle_requested.clear()
            if acquired:
                self._snapshot_lock.release()

    def battle_client(self, *, check: Callable[[], None] | None = None) -> NativeBattleLease:
        context = self._current_context()

        def check_start():
            if check is not None:
                check()
            self._guard("native_battle")
            if self._close_requested.is_set() or context != self._current_context():
                raise RuntimeError("战报启动已取消或账号上下文已改变。")

        with self._battle_handoff(check_start), self._lock:
            check_start()
            previous = self._client
            client = self._connect()
            self._guard("native_battle")
            self._lease = NativeBattleLease(self, client, check=check, owns_connection=client is not previous)
            return self._lease

    def equipment_status(self, client, *, timeout: float = 2.0):
        self._check_projection(client)
        if not NATIVE_EQUIPMENT_CAPABILITIES.issubset((client.hello_result or {}).get("capabilities", ())):
            raise NteCoreRpcError({"code": -32001, "message": "当前原生组件不支持装备执行。",
                                   "data": {"domain_code": "NATIVE_CAPABILITY_MISSING"}})
        status = client.call("equipment.status", {}, timeout=timeout,
                             check_cancelled=lambda: self._check_projection(client))
        self._check_projection(client)
        if not isinstance(status, dict):
            raise NteCoreError("原生装备状态格式无效。")
        return status

    def _disable_snapshots(self) -> None:
        if self._client is None or self._snapshots_disabled:
            return
        self._snapshots_disabled = True
        capabilities = (self._client.hello_result or {}).get("capabilities", [])
        for domain in SNAPSHOT_DOMAINS:
            if f"{domain}.snapshot.v1" in capabilities:
                try:
                    self._client.call("native.snapshot.disable", {"domain": domain}, timeout=1.5)
                except Exception:
                    self._failed = True

    def configure_hud(self, options: dict[str, bool], *, connect: bool, sync_off: bool = False) -> dict:
        """首次全关只使用已有连接，主动同步仍须授权；撤权收尾不重连。"""
        enabled = bool(options.get('cooldown') or options.get('enemy_bars'))
        active_request = enabled or connect or sync_off
        enable_epoch, context = self._hud_enable_epoch, self._current_context()
        def check_enable():
            if not active_request:
                return  # 撤权后的关闭仍由原会话收尾，不要求新的启用权限。
            self._guard("native_load")
            if (self._closing or self._close_requested.is_set() or self._permanently_closed.is_set()
                    or enable_epoch is not self._hud_enable_epoch or context != self._current_context()):
                raise NteCoreError('原生会话已停止或账号已改变，未启用 HUD。')

        with self._lock:
            # 偏好投影可能在等锁前已通过授权；锁内及连接后都复核，不把旧启用借给新会话。
            check_enable()
            if connect:
                self._guard("native_load")
                client = self._connect()
            else:
                client = self._client
            if client is None or not client.is_running:
                return {}
            check_enable()
            if active_request and (self._failed or self._connected_context != context):
                raise NteCoreError('HUD 所属原生连接已改变，未派发旧启用请求。')
            capabilities = (client.hello_result or {}).get("capabilities", ())
            if "native_hud_v1" not in capabilities:
                if connect:
                    raise RuntimeError("当前组件不支持插件开关，请更新配套 Core 和 DLL 后重启游戏。")
                return {}
            cached = self._hud_applied
            # 只有插件服务主动同步可首次写入全关；普通收尾不能接管其他连接。
            if not active_request and (cached is None or cached[0] is not client):
                return {}
            if cached and cached[0] is client and all(hud_receipt_matches(options, cached[2]).values()):
                _, previous, result = cached
                # 仅首次全关可复用同连接的 Calc 回执，显式切换仍核对当前控制方。
                if sync_off and previous == options and result.get("controller") == "calc" and not result["rejected"]:
                    return result
                if "controller" not in result:
                    if not enabled and not (previous["cooldown"] or previous["enemy_bars"]):
                        return result
                    if previous == options and (result["installed"] or result["rejected"] or not enabled):
                        return result
            if enabled:
                self._hud_applied = (client, dict(options), {})  # 超时仍可能已启用，保留收尾依据。
            result = client.call("native.hud.configure", options, timeout=2.0)
            self._hud_applied = (client, dict(options), result) if active_request else None
            return result

    def close(self) -> None:
        self.request_close()
        with self._lock:
            self._closing = True
            try:
                self.configure_hud({key: False for key in ("cooldown", "enemy_bars", "ready_cue", "hp", "unbalance")}, connect=False)
            except NteCoreError:
                pass  # Provider also disables HUD when this connection closes.
            self._release_switches()
            self._release_visibility()
            self._disable_snapshots()
            if self._lease is None:
                self._finish_close()

    def request_close(self, *, permanent: bool = False) -> None:
        """先无阻塞撤销新工作，实际 owner 随后完成 RPC 收尾。"""
        # 完成收尾会清临时 Event，但等锁的旧启用仍失效；新请求捕获新的生命周期。
        # 单次对象替换不等待 RPC 锁，也不把暂停时仍允许的手动能力永久撤销。
        self._hud_enable_epoch = object()
        if permanent:
            self._permanently_closed.set()
        self._close_requested.set()

    def _detach_client(self):
        self._visibility_request = self._hud_applied = self._plugins_paused = None
        self._discovery_client = self._catalog_client = None
        self._quick_wheel_active, self._quick_wheel_client = False, None
        self._performance_active = False
        self._performance_owner = None
        self._performance_trace_active = False
        self._performance_trace_owner = None
        client, self._client = self._client, None
        self._closing = False
        self._failed = False
        self._connected_context = None
        self._baseline = NativeSnapshotBaseline()
        if not self._permanently_closed.is_set():
            self._close_requested.clear()
        return client

    def _finish_close(self) -> None:
        client = self._detach_client()
        if client is not None:
            client.close()

    def _release_battle(self, lease: NativeBattleLease) -> None:
        with self._lock:
            if self._lease is not lease:
                return
            self._lease = None
            if self._closing or self._failed:
                self._finish_close()

    def _abort_battle(self, lease: NativeBattleLease) -> None:
        with self._lock:
            if self._lease is not lease:
                return
            self._failed = True
            client, self._client = self._client, None
        # Abort does not wait on the owner lock held by a blocked stop RPC.
        if client is not None:
            client.abort()


class NativeBattleLease:
    """An existing battle can drain final reads after mode revocation."""
    native_capture = True

    def __init__(self, owner: NativeGameSession, client: NteCoreClient, *, check=None, owns_connection: bool) -> None:
        self._owner, self._client = owner, client
        self._owns_connection = owns_connection
        self._start_dispatched = False
        self.start_wait_ms = self.start_rpc_ms = None
        self._external_check = check
        self._released = False
        self._aborted = False
        self._handlers: dict[tuple[Any, Callable], Callable] = {}
        self._scope_snapshots = {}
        from src.services.battle_report.inputs.preparation import NativeBattlePreparation
        self._preparation = NativeBattlePreparation()

    @property
    def hello_result(self):
        return self._client.hello_result

    @property
    def executable_sha256(self):
        return self._client.executable_sha256

    def _check(self, *, new_work: bool = False) -> None:
        with self._owner._lock:
            if self._released or self._aborted or self._owner._lease is not self:
                raise RuntimeError("原生战报租约已失效。")
            if not self._owner._context_matches():
                raise RuntimeError("原生战报账号上下文已改变。")
            if new_work:
                if self._external_check is not None:
                    self._external_check()
                if self._owner._closing or self._owner._close_requested.is_set():
                    raise RuntimeError("原生会话正在收尾。")
                self._owner._guard("native_battle")

    def start(self):
        self._check(new_work=True)
        return self

    def add_event_handler(self, event, handler):
        self._check(new_work=True)
        key = (event, handler)
        if key in self._handlers:
            return
        def guarded(payload):
            try:
                self._check()
                self._owner._guard("native_battle")
            except (PermissionError, RuntimeError):
                return
            handler(payload)
        self._handlers[key] = guarded
        self._client.add_event_handler(event, guarded)

    def remove_event_handler(self, event, handler):
        wrapped = self._handlers.pop((event, handler), None)
        if wrapped is not None:
            self._client.remove_event_handler(event, wrapped)

    def start_capture(self, **kwargs):
        self._check(new_work=True)
        if kwargs.get("profile") != "combat":
            raise ValueError("原生战报租约只接受 combat 采集。")
        if "native_battle_scope_snapshot_v1" not in (self.hello_result or {}).get("capabilities", ()):
            raise RuntimeError("采集组件缺少第一击快照能力，请更新采集组件。")
        self._scope_snapshots.clear()
        from src.services.battle_report.inputs.preparation import NativeBattlePreparation
        self._preparation = NativeBattlePreparation()
        # 启动和后台检测共用现有快照锁，等待时复核取消和账号；不持有会话锁等待 RPC。
        self.start_wait_ms = self.start_rpc_ms = None
        waiting = monotonic()
        with self._owner._battle_handoff(lambda: self._check(new_work=True), lease=self):
            self._start_dispatched = True
            started = monotonic()
            self.start_wait_ms = round((started - waiting) * 1000, 2)
            try:
                result = self._client.start_capture(**kwargs)
            finally:
                self.start_rpc_ms = round((monotonic() - started) * 1000, 2)
        # 正常停止不复用 UI 启动 token 撤销已接受逐击；快照仍复核停止、账号与模式。
        self._external_check = None
        return result

    def observe_battle_scopes(self, record, *, final=False, stop_requested=None):
        from src.services.battle_report.capture.build_context import PANEL_DOMAINS, native_equipment_projection
        from src.services.battle_report.inputs.scopes import scope_attempts
        from src.services.battle_report.inputs.preparation import first_hit_snapshot_ready, retain_scope_pending_snapshot
        from copy import deepcopy
        attempts = scope_attempts(record)
        if "snapshot.pinned.v1" in (self.hello_result or {}).get("capabilities", ()):
            from src.services.battle_report.inputs.preparation import observe_pinned_scopes
            return observe_pinned_scopes(self, record, attempts, final, stop_requested)
        pending = {scope: entry["snapshot"] for scope, entry in self._scope_snapshots.items()
                   if scope in attempts and entry["attempt_id"] == attempts[scope]["attemptId"]
                   and entry["snapshot"].get("binding") == "pending_first_hit"}
        candidates = {scope: self._preparation.take_matching(attempt, record)
                      for scope, attempt in attempts.items() if scope not in self._scope_snapshots or scope in pending}
        prepared = None
        needs_snapshot = not attempts or any(
            scope not in self._scope_snapshots or scope in pending
            or self._scope_snapshots[scope]["attempt_id"] != attempt["attemptId"]
            for scope, attempt in attempts.items())
        if not final and needs_snapshot:
            prepared = self._preparation.prepare(record, attempts, lambda: self._read_battle_snapshot(stop_requested))
        changed = False
        for scope in tuple(self._scope_snapshots):
            if scope not in attempts or self._scope_snapshots[scope]["attempt_id"] != attempts[scope]["attemptId"]:
                changed |= self._scope_snapshots[scope]["snapshot"].get("binding") != "pending_first_hit"
                del self._scope_snapshots[scope]
        for scope, attempt in attempts.items():
            if scope in self._scope_snapshots and scope not in pending:
                continue
            frozen = candidates.get(scope) or self._preparation.take_matching(attempt, record)
            if scope in pending and first_hit_snapshot_ready(pending[scope], attempt, record):
                frozen = deepcopy(pending[scope])
            if frozen is not None:
                frozen["binding"] = "first_hit_revision"
            elif final:
                frozen = deepcopy(pending.get(scope)) or {
                    "state": "unavailable", "domains": {}, "missing": ["first_hit_not_observed_live"]}
            else:
                if prepared is not None:
                    frozen = deepcopy(prepared)
                elif self._preparation.key is not None:
                    if self._preparation.snapshot is None:
                        continue  # A pending baseline retains the first hit's attempt, not a failed snapshot.
                    frozen = deepcopy(self._preparation.snapshot)
                else:
                    frozen = self._read_battle_snapshot(stop_requested)
                # 当前装备来自同一角色修订的在装子集，不要求或补读整背包域；
                # 面板域及投影完整后，仍由下方首击证据校验决定冻结或继续等待。
                if frozen.get("state") == "source_changed" or (frozen.get("state") == "observed" and
                        (not set(PANEL_DOMAINS) <= (frozen.get("domains") or {}).keys() or
                         "character_projection" not in frozen or native_equipment_projection(frozen) is None)):
                    continue
                # A read can finish before the matching context reaches Core.
                # Retain its evidence but allow later polls to establish binding.
                frozen = retain_scope_pending_snapshot(pending.get(scope), frozen, attempt, record)
                frozen["binding"] = ("first_hit_revision" if first_hit_snapshot_ready(frozen, attempt, record)
                                     else "pending_first_hit")
            if self._scope_snapshots.get(scope) == {"attempt_id": attempt["attemptId"], "snapshot": frozen}:
                changed |= final and scope in pending
                continue
            self._scope_snapshots[scope] = {"attempt_id": attempt["attemptId"], "snapshot": frozen}
            changed |= final or frozen.get("binding") != "pending_first_hit"
        # Pending reads remain lease-owned. Publish once confirmed, or at stop
        # as unresolved evidence, so the DAO's immutable-attempt rule stays intact.
        published = {scope: entry for scope, entry in self._scope_snapshots.items()
                     if final or entry["snapshot"].get("binding") != "pending_first_hit"}
        return {"state": "scoped", "scopes": published} if changed else None

    def _read_battle_snapshot(self, stop_requested, *, references=None, require_current=False):
        from src.integrations.native_core.snapshots.native_battle_snapshot import freeze_native_battle_snapshot, read_first_hit_snapshot
        started = False
        stop_deadline = None
        def check():
            nonlocal started, stop_deadline
            self._check(new_work=True)
            if stop_requested is not None and stop_requested():
                if stop_deadline is None:
                    stop_deadline = monotonic() + 5.0
                if not started or monotonic() >= stop_deadline:
                    raise CancelledError("战报停止，配置读取收尾超时。")
        try:
            with self._owner._snapshot_scope(check):
                started = True
                frozen = (freeze_native_battle_snapshot(self._client, check, baseline=self._owner._baseline,
                                                       require_current=require_current)
                          if references is None else read_first_hit_snapshot(self._client, check, references))
        except CancelledError:
            self._check(new_work=True)
            if stop_requested is None or not stop_requested():
                raise
            frozen = {"state": "unavailable", "domains": {}, "missing": ["snapshot_read_cancelled_by_stop"]}
        except (NteCoreRpcError, NteCoreProtocolError, NteCoreTimeoutError) as error:
            # Configuration is optional evidence. A rejected or malformed
            # snapshot must not discard the independently collected hits.
            self._check(new_work=True)
            diagnostic = {"error_type": type(error).__name__}
            if isinstance(error, NteCoreRpcError):
                diagnostic["rpc_code"] = error.code
                # Only known contract codes may enter logs; provider messages can contain private data.
                known_codes = {"NATIVE_SNAPSHOT_NOT_FOUND", "NATIVE_SNAPSHOT_UNAVAILABLE",
                               "NATIVE_SNAPSHOT_INCOMPLETE", "NATIVE_MAPPING_UNSUPPORTED",
                               "REQUEST_IN_PROGRESS", "INVALID_PARAMS"}
                diagnostic["domain_code"] = (error.domain_code if error.domain_code in known_codes
                                             else "unrecognized_rpc_error")
            frozen = {"state": "unavailable", "domains": {},
                      "missing": ["first_hit_snapshot_read_failed"],
                      "diagnostic": diagnostic}
            from src.utils.logger import logger
            logger.warning("首击配置快照读取失败，继续录制逐击；本次配置标为不可用，诊断={}", diagnostic)
        return frozen

    def stop_capture(self):
        self._check()
        try:
            return self._client.stop_capture()
        except Exception:
            with self._owner._lock:
                if self._owner._lease is self:
                    self._owner._failed = True
            raise

    def get_battle_summary(self, **kwargs):
        self._check()
        return self._client.get_battle_summary(**kwargs)

    def get_battle_record(self, **kwargs):
        self._check()
        return self._client.get_battle_record(**kwargs)

    def get_battle_axis(self, **kwargs):
        self._check()
        return self._client.get_battle_axis(**kwargs)

    def abort(self):
        if not self._released and not self._aborted:
            self._aborted = True
            self._owner._abort_battle(self)

    def close(self):
        if self._released:
            return
        self._released = True
        try:
            for (event, _original), wrapped in tuple(self._handlers.items()):
                try:
                    self._client.remove_event_handler(event, wrapped)
                except Exception:
                    pass
            self._handlers.clear()
        finally:
            self._owner._release_battle(self)
            # 空租约或借用同步连接只归还租约；真正派发过启动的独占连接才检查空闲回收。
            if self._owns_connection and self._start_dispatched:
                self._owner.close_if_idle(expected_client=self._client)
