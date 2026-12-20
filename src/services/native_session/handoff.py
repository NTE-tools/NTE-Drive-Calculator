# 只在共享会话的安全空档转交游戏通道；战报互斥仍归原来的按进程租约。
from __future__ import annotations

from src.integrations.game_runtime.native_capture_process import dps_battle_requested
from src.integrations.native_core.nte_core import NteCoreClient
from src.integrations.native_core.nte_core_protocol import NteCoreError
from src.services.native_session.visibility import NativeVisibility
from src.services.native_session.plugin_switches import NativeSwitches
from src.observability import OperationContext, log_event


class DpsBattlePending(NteCoreError):
    """正常让权，不是断线或组件故障。"""


class NativeHandoff(NativeVisibility, NativeSwitches):
    def plugins_resume_pending(self) -> bool:
        with self._lock:
            return bool(self._plugins_paused and self._client and self._client.is_running)

    def pause_plugins(self, paused: bool) -> bool:
        """仅撤销本连接的插件控制；不启动客户端，也不归还同步或战报租约。"""
        with self._lock:
            client = self._client
            had_visibility = self._visibility_request is not None or self._has_switch_requests()
            if paused:
                self._visibility_request = self._switch_requests = None
            if client is None or not client.is_running:
                return True
            if not paused and not self._plugins_paused:
                return True
            # 轮盘停用回执可能先到；仍需通知曾经持有轮盘的当前连接完成交接。
            if (paused and not had_visibility and self._hud_applied is None and not self._quick_wheel_active
                    and self._quick_wheel_client is not client):
                return True
            if "native_plugins_pause_v1" not in (client.hello_result or {}).get("capabilities", ()):
                return False
            # 暂停结果未知也要拦截排队中的轮盘启用；退出时仅在同一连接恢复。
            self._plugins_paused = True
            result = client.call("native.plugins.pause", {"paused": paused}, timeout=2.0)
            if not isinstance(result, dict) or result.get("paused") is not paused:
                raise NteCoreError("显示未确认")
            self._hud_applied = None
            self._plugins_paused = paused
            return True

    def dps_requested(self) -> bool:
        pid = self._target_pid
        return pid is not None and dps_battle_requested(pid)

    def _connection_pinned(self):
        return (self._has_switch_requests() or self._lease is not None or self._refresh_active is not None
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
                if self._visibility_request is not None or (
                        self._catalog_client is not None and self._catalog_client is self._client):
                    return False
                if expected_client is not None and self._client is not expected_client:
                    return False
                if self._client is None or self._inventory_lease is not None or self._connection_pinned():
                    return False
                if self._hud_applied is not None:
                    options = self._hud_applied[1]
                    # V6 全关同样占用显示租约；断开会恢复 Toolkit 默认显示。
                    if self._hud_applied[2].get("controller") == "calc":
                        return False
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
