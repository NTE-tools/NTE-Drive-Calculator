# 共享同一连接的在途状态读取；只读检测不夺取业务租约，迟到结果复核原连接。
from dataclasses import dataclass, field
from threading import Event, Lock
from time import monotonic
from src.integrations.native_core.nte_core_protocol import (
    NteCoreProcessError, NteCoreRpcError, NteCoreTimeoutError, is_equipment_not_dispatched,
    is_mods_plugin_busy_error,
)
from src.observability import OperationContext, log_event
from src.integrations.native_core.native_transport_diagnostics import (
    RuntimeCostLog, SnapshotReadLog, archive_failed,
)
from src.integrations.native_core.snapshots.native_snapshot_baseline import NativeSnapshotBaseline
from src.integrations.native_core.snapshots.native_inventory_snapshot import NativeSnapshotPending
from src.services.inventory.sync.capture_wait import InventorySyncCancelled
from typing import Any
from src.integrations.native_core.snapshots.native_raw_snapshot import read_native_raw_domain


class NativePluginsStarting(NteCoreProcessError):
    """尚未交付任何连接或业务指令，允许下一次观察重新握手。"""

    def __init__(self):
        super().__init__("等待原生插件就绪")


STARTUP_MAX_RETRIES = 4
REHANDSHAKE_COOLDOWN_SECONDS = 15.0


def missing_bundle_plugins(client) -> tuple[bool, bool]:
    """相对随包能力声明，核对本次真实 hello 是否缺少 User 或 Training 能力。"""
    expected = getattr(client, "bundle_capabilities", ())
    if not expected:
        return False, False
    caps = (client.hello_result or {}).get("capabilities", ())
    user = ("equipment.execute.v1" in expected and not {"equipment", "native_equipment_v1"}.issubset(caps)
            or "equipment.state_batch.v1" in expected and "native_equipment_state_batch_v1" not in caps
            or "inventory.all_items.v1" in expected and "inventory.all_items.v1" not in caps)
    training = "calc.quick_wheel.v2" in expected and "native_quick_wheel_v2" not in caps
    return user, training


class PluginStartup:
    """仅在会话锁内检查未发布的候选连接；不持锁睡眠，也不重放业务。"""

    def __init__(self):
        self.target = None
        self.retries = 0
        self.next_check = 0.0
        self.next_rehandshake = 0.0

    def before_connect(self, pid, context):
        if self.target != (pid, context):
            self.target, self.retries, self.next_check, self.next_rehandshake = (pid, context), 0, 0.0, 0.0
        if pid is None or monotonic() < self.next_check:
            raise NativePluginsStarting()

    def rehandshake_due(self) -> bool:
        return monotonic() >= self.next_rehandshake

    def mark_rehandshake(self) -> None:
        self.next_rehandshake = monotonic() + REHANDSHAKE_COOLDOWN_SECONDS

    def mark_complete(self) -> None:
        self.retries = 0
        self.next_rehandshake = 0.0

    def check_hello(self, client, pid):
        if getattr(client, "native_target_pid", pid) != pid:
            raise NativePluginsStarting()
        user, training = missing_bundle_plugins(client)
        retry = (user or training) and self.retries < STARTUP_MAX_RETRIES
        if user or training or self.retries:
            log_event("INFO" if retry or not (user or training) else "WARNING",
                      "native_session.plugin_hello", "Native plugin handshake",
                      OperationContext.create("native_session"), user_missing=user, training_missing=training,
                      attempt=self.retries + 1, retry=retry)
        if retry:
            self.retries += 1
            self.next_check = monotonic() + 0.5 * self.retries
            raise NativePluginsStarting()
        if user or training:
            # 启动预算耗尽先放行已有连接，同时登记冷却窗口，避免后续高频断连。
            self.mark_rehandshake()
        else:
            self.mark_complete()


def recover_missing_capabilities(session, *, force: bool = False) -> bool:
    """持有快照锁与会话锁时，对缺少随包能力的空闲连接原地重新握手，不丢弃库存租约。"""
    client = session._client
    if (client is None or not client.is_running or session._failed
            or session._closing or session._close_requested.is_set()
            or session._connection_pinned()
            or (session._hud_applied is not None and any(session._hud_applied[1].values()))
            or not session._context_matches()):
        return False
    lease = session._inventory_lease
    if lease is not None and not lease.can_rebind_client():
        return False
    if missing_bundle_plugins(client) == (False, False):
        return False
    if not force and not session._startup.rehandshake_due():
        return False
    context = session._current_context()
    pid = None
    if session._game_pid is not None:
        pid = session._game_pid()
        if pid is None or session.dps_requested() or getattr(client, "native_target_pid", pid) != pid:
            return False
    session._startup.mark_rehandshake()
    old_client = session._detach_client()
    if old_client is not None:
        old_client.close()
    new_client = session._factory()
    try:
        if session._close_requested.is_set():
            raise RuntimeError("原生连接已取消。")
        new_client.start()
        if session._close_requested.is_set():
            raise RuntimeError("原生连接已取消。")
        if not new_client.native_capture:
            raise RuntimeError("原生会话来源不符，未连接。")
        if context != session._current_context():
            raise RuntimeError("原生连接期间账号上下文已改变。")
        if session._game_pid is not None:
            if session.dps_requested() or session._game_pid() != pid or getattr(new_client, "native_target_pid", pid) != pid:
                raise NativePluginsStarting()
    except Exception:
        new_client.close()
        session._failed = True
        raise
    session._client = new_client
    session._connected_context = context
    session._diagnostics_applied = None
    session._runtime_cost_log = RuntimeCostLog()
    session._snapshot_read_log = SnapshotReadLog()
    session._baseline = NativeSnapshotBaseline()
    new_client.add_event_handler("event.native.diagnostics.error", archive_failed)
    session._failed = False
    session._snapshots_disabled = False
    if lease is not None and session._inventory_lease is lease:
        lease._rebind_client(new_client)
    user, training = missing_bundle_plugins(new_client)
    log_event("INFO" if not (user or training) else "WARNING",
              "native_session.plugin_hello", "Native plugin re-handshake",
              OperationContext.create("native_session"), user_missing=user, training_missing=training,
              rehandshake=True, recovered=not (user or training))
    if not user and not training:
        session._startup.mark_complete()
    return True


@dataclass
class _StatusRead:
    client: object
    done: Event = field(default_factory=Event)
    result: object = None
    error: BaseException | None = None


class NativeStatusQueries:
    def __init__(self):
        self._lock = Lock()
        self._pending = None

    def read(self, client, *, timeout=2.0):
        with self._lock:
            pending = self._pending
            owner = pending is None or pending.client is not client
            if owner:
                pending = self._pending = _StatusRead(client)
        if owner:
            try:
                pending.result = client.call('core.status', timeout=timeout)
            except BaseException as error:
                pending.error = error
            finally:
                with self._lock:
                    pending.done.set()
                    if self._pending is pending:
                        self._pending = None
        elif not pending.done.wait(timeout):
            raise NteCoreTimeoutError('core.status', timeout)
        if pending.error is not None:
            raise pending.error
        return pending.result


def transient_inspection_error(error):
    if isinstance(error, (NativeSnapshotPending, InventorySyncCancelled)):
        return True
    return isinstance(error, NteCoreRpcError) and (
        (error.code == -32000 and error.domain_code == 'REQUEST_IN_PROGRESS')
        or (error.code == -32001 and error.message in {
            'not_ready', 'source_changed', 'control_busy', 'control_timeout', 'snapshot_not_found', 'disabled',
        })
    )


def log_inspection_failure(error, *, retained):
    # 只记录白名单原因和状态，不抄服务器正文、请求载荷或诊断原文。
    domain = getattr(error, 'domain_code', None)
    log_event('WARNING', 'native_session.inspection_failed',
              '原生检测未完成，保留共享连接' if retained else '原生检测失败，关闭失效连接',
              OperationContext.create('native_session'),
              error_type=type(error).__name__, rpc_code=getattr(error, 'code', None),
              reason=domain if domain in {'REQUEST_IN_PROGRESS', 'NATIVE_SNAPSHOT_INCOMPLETE',
                                         'NATIVE_MAPPING_UNSUPPORTED', 'NATIVE_CAPABILITY_MISSING'} else 'other',
              connection_retained=retained)


def _inspect_snapshot(self, *, refresh: bool = False, check_equipment: bool = True) -> dict[str, Any]:
    from src.services.native_session.session import SNAPSHOT_DOMAINS, NATIVE_EQUIPMENT_CAPABILITIES
    with self._lock:
        self._check_inspection()
        recover_missing_capabilities(self, force=refresh)
        client = self._connect()
    try:
        capabilities = (client.hello_result or {}).get("capabilities", [])
        # 状态 RPC 不持有战报停止/超时 abort 所需的 owner 锁。
        self._check_snapshot_priority()
        status = self._status_queries.read(client)
        self._runtime_cost_log.observe(status)
        domains = {}
        domain_errors: dict[str, dict[str, Any]] = {}
        if any(f"{domain}.snapshot.v1" in capabilities for domain in SNAPSHOT_DOMAINS):
            if refresh:
                for domain in SNAPSHOT_DOMAINS:
                    if f"{domain}.snapshot.v1" in capabilities:
                        with self._lock:
                            if self._lease is not None or self._inventory_lease is not None:
                                break
                            self._guard("native_sync")
                            if self._close_requested.is_set():
                                raise RuntimeError("原生会话正在收尾。")
                            if self._client is not client or not self._context_matches():
                                raise RuntimeError("原生刷新期间账号上下文已改变。")
                        try:
                            check = lambda: self._check_inspection(client)
                            if "snapshot.changes.v1" not in capabilities:
                                self._refresh_snapshot(client, {"domain": domain}, check)
                            elif ((domain == "character" and "native_character_profile_v1" in capabilities)
                                  or (domain == "inventory" and "native_inventory_dto_v1" in capabilities)):
                                self._read_projection(client, domain, check)
                            else:
                                from src.integrations.native_core.snapshots.native_battle_snapshot import validate_native_snapshot_current
                                baseline = self._baseline
                                current = client.call("native.snapshot.status", {}, check_cancelled=check)
                                if baseline.get(domain, current) is None:
                                    def call(method, params):
                                        if method == "native.snapshot.refresh":
                                            return self._refresh_snapshot(client, params, check)
                                        return client.call(method, params, check_cancelled=check)
                                    raw = read_native_raw_domain(call, check, domain)
                                    validate_native_snapshot_current({"domains": {domain: raw}}, call("native.snapshot.status", {}))
                                    check()
                                    baseline.put(domain, raw)
                        except NativeSnapshotPending:
                            break
                        except NteCoreRpcError as error:
                            # 仅这些明确提供方拒绝使当前域无效，不破坏其他域或共享连接。
                            if error.code != -32001 or error.message not in {"not_ready", "source_changed"}:
                                raise
                            reason = error.data.get("reason")
                            domain_errors[domain] = {
                                "code": error.code,
                                "message": error.message,
                                "reason": reason if isinstance(reason, str) else "",
                            }
            # 即使不刷新，开报也可能在前一个 RPC 期间排队；不再占锁追加状态请求。
            self._check_inspection(client)
            domains = client.call("native.snapshot.status", {})
        equipment = None
        # 装备接口检测在游戏线程执行，仅用于显式检测，不是极速装配的前置步骤。
        if check_equipment and NATIVE_EQUIPMENT_CAPABILITIES.issubset(capabilities):
            try:
                equipment = self.equipment_status(client)
            except NteCoreRpcError as error:
                # 仅降级装备只读探测；不把提供方未就绪当作整条同步/战报连接失效。
                if is_mods_plugin_busy_error(error):
                    reason = "control_busy"
                elif is_equipment_not_dispatched(error) or (error.code == -32001 and error.message in {
                    "not_ready", "source_changed", "equipment_not_ready",
                    "equipment_provider_unavailable", "user_plugin_unavailable",
                }):
                    reason = error.message
                else:
                    raise
                equipment = {"ready": False, "reason": reason}
        with self._lock:
            self._guard("native_sync")
            if self._client is not client or not self._context_matches():
                raise RuntimeError("原生检测结果已过期。")
            return {
                "hello": client.hello_result or {}, "status": status,
                "domains": domains, "domain_errors": domain_errors,
                "equipment": equipment,
                "inventory_snapshot_ready": bool(self._inventory_lease is not None and self._inventory_lease.snapshot_ready),
            }
    except Exception as error:
        retained = transient_inspection_error(error)
        log_inspection_failure(error, retained=retained)
        if retained:
            raise
        with self._lock:
            if self._client is client:
                self._failed = True
                if self._lease is None:
                    self._finish_close()
        raise
