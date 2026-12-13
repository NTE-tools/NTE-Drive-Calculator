# 只在共享会话的安全空档转交游戏通道；战报互斥仍归原来的按进程租约。
from __future__ import annotations

from src.integrations.game_runtime.native_capture_process import dps_battle_requested
from src.integrations.native_core.nte_core import NteCoreClient
from src.integrations.native_core.nte_core_protocol import NteCoreError
from src.observability import OperationContext, log_event


class DpsBattlePending(NteCoreError):
    """正常让权，不是断线或组件故障。"""


class NativeHandoff:
    def dps_requested(self) -> bool:
        pid = self._target_pid
        return pid is not None and dps_battle_requested(pid)

    def _connection_pinned(self):
        return (self._lease is not None or self._refresh_active is not None
                or self._battle_requested.is_set() or self._quick_wheel_active
                or self._performance_active or self._performance_owner is not None
                or self._performance_trace_active)

    def yield_to_dps(self, submit) -> bool:
        """由自动同步时钟调用；不等待在途 RPC，不在界面线程关闭 Core。"""
        if not self.dps_requested():
            self._yielding = False
            return False
        if self._yielding and self._client is None:
            return True
        if not self._snapshot_lock.acquire(blocking=False):
            return False
        try:
            if not self._lock.acquire(blocking=False):
                return False
            try:
                if (self._closing or self._close_requested.is_set() or self._connection_pinned()
                        or not self.dps_requested()):
                    return False
                lease = self._inventory_lease
                if lease is not None and (not lease.automatic or lease.maintenance_blocked):
                    return False
                if self._hud_applied is not None:
                    _, options, result = self._hud_applied
                    if (options.get("cooldown") or options.get("enemy_bars")) and result.get("controller") != "dps":
                        return False
                self._yielding = True
                if lease is not None:
                    # 锁内封住新装配，再由原同步控制器停止线程。归还租约后才断开。
                    lease.request_stop()
                    return True
                if self._client is not None:
                    client = self._detach_client()
                    submit(client.close)
                    log_event("INFO", "native_session.dps_yield", "已请求释放原生连接供 DPS 采集",
                              OperationContext.create("native_session"), reason="dps_battle")
                return True
            finally:
                self._lock.release()
        finally:
            self._snapshot_lock.release()

    def close_if_idle(self, *, expected_client: NteCoreClient | None = None) -> bool:
        """仅释放确实空闲的连接，成功或未知的性能请求仍占用 owner。"""
        if not self._snapshot_lock.acquire(blocking=False):
            return False
        try:
            with self._lock:
                if expected_client is not None and self._client is not expected_client:
                    return False
                if self._client is None or self._inventory_lease is not None or self._connection_pinned():
                    return False
                if self._hud_applied is not None:
                    options = self._hud_applied[1]
                    if options.get("cooldown") or options.get("enemy_bars"):
                        return False
                # Disconnect is the provider's cancellation boundary, including
                # pending snapshot jobs. No per-domain RPC waits on the idle path.
                self._finish_close()
                log_event("INFO", "native_session.idle_closed", "已释放无功能使用的原生连接",
                          OperationContext.create("native_session"), reason="no_active_consumers")
                return True
        finally:
            self._snapshot_lock.release()
