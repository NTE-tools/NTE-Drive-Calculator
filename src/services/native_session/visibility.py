# 在现有原生会话上控制 User 的两个显示选项。写入不确定时只读回，不重派。
from collections.abc import Callable
from dataclasses import dataclass

from src.integrations.native_core.nte_core_protocol import (
    NteCoreError, is_display_not_dispatched, pending_visibility_uid,
)
from src.observability import OperationContext, log_event


_METHOD = "native.user.visibility"
_UID_RESUME_LIMIT = 3


@dataclass
class _VisibilityRequest:
    client: object
    options: dict[str, bool]
    probe_dps: Callable[[], bool | None] | None
    pending: str | None = None
    attempts: int = 0


def visibility_status(options, result):
    """区分期望开关、游戏线程实际应用和恢复中的状态。"""
    if (isinstance(result, dict) and not any(options.values())
            and all(type(result.get(k)) is bool for k in options) and any(result[k] for k in options)):
        return "关闭显示待确认"
    if not isinstance(result, dict) or any(result.get(k) is not v for k, v in options.items()):
        return "显示未确认"
    fade, uid = result.get("fade_state"), result.get("uid_state")
    if (not isinstance(fade, str) or not isinstance(uid, str) or type(result.get("applied")) is not bool
            or type(result.get("tracked")) is not int or result["tracked"] < 0):
        return "显示未确认"
    if fade in {"faulted", "layout_mismatch", "write_failed", "restore_incomplete"} or uid in {
        "faulted", "layout_unavailable", "visibility_failed",
    }:
        return "显示未确认"
    fade_ready = (fade == "applied" and result["applied"] if options["anti_fade"]
                  else fade in {"idle", "disabled"} and not result["applied"])
    uid_ready = (uid == "hidden" and result["tracked"] > 0 if options["hide_uid"]
                 else uid == "disabled" and result["tracked"] == 0)
    if not (fade_ready and uid_ready):
        return "等待可操作场景" if any(options.values()) else "关闭显示待确认"
    return "运行中" if any(options.values()) else "未启用"


class NativeVisibility:
    _visibility_request: _VisibilityRequest | None = None
    _visibility_phase = None

    def _record_visibility(self, phase, attempts=0):
        if self._visibility_phase == (phase, attempts):
            return
        self._visibility_phase = phase, attempts
        log_event("WARNING" if phase == "unconfirmed" else "INFO", "native_session.visibility",
                  "隐藏处理状态变化", OperationContext.create("native_session"), phase=phase, attempt=attempts)

    def configure_visibility(self, options, *, connect=False, probe_dps=None, current=None):
        enabled = any(options.values())
        epoch, context = self._hud_enable_epoch, self._current_context()
        with self._lock:
            if self._plugins_paused:
                return "DPS 运行中，插件已暂停"
            if enabled:
                self._guard("native_load")
                if (self._closing or self._close_requested.is_set() or self._permanently_closed.is_set()
                        or epoch is not self._hud_enable_epoch or context != self._current_context()):
                    raise NteCoreError("显示未确认")
            client = self._connect() if enabled and connect else self._client
            last = self._visibility_request
            if client is None or not client.is_running:
                return "等待游戏" if enabled else "未启用"
            if not enabled and (last is None or last.client is not client):
                return "未启用"
            if "native_user_visibility_v1" not in (client.hello_result or {}).get("capabilities", ()):
                return "当前采集组件不支持隐藏处理"
            if enabled:
                self._guard("native_load")
                if (self._failed or self._connected_context != context or context != self._current_context()
                        or self._close_requested.is_set() or epoch is not self._hud_enable_epoch):
                    raise NteCoreError("显示未确认")
            # 正常轮询只查询。续办仅适用于同一连接上明确未下发的 UID，不得重放整组。
            changed = last is None or last.client is not client or last.options != options
            request = _VisibilityRequest(client, dict(options), probe_dps) if changed else last
            resume = request.pending
            write = changed or resume is not None
            if write and probe_dps and probe_dps() is not False:
                return "等待检测 DPS 状态"
            if write and current is not None and not current():
                return "显示未确认"
            if write and enabled:
                self._guard("native_load")
                if (self._close_requested.is_set() or self._plugins_paused or self._client is not client
                        or epoch is not self._hud_enable_epoch or context != self._current_context()):
                    raise NteCoreError("显示未确认")
            params = dict(options) if write else {}
            if resume is not None:
                params["resume_uid"] = resume
                request.attempts += 1
                request.pending = None  # 超时一律只查，除非收到对应的未派发回执。
            self._visibility_request = request
            try:
                result = client.call(_METHOD, params, timeout=2.0)
            except Exception as error:
                unsent = is_display_not_dispatched(error, _METHOD)
                if changed and unsent:
                    self._visibility_request = last
                    self._record_visibility("not_dispatched")
                    return "等待原生插件就绪" if enabled else "关闭显示待确认"
                pending = resume if unsent else pending_visibility_uid(error)
                if (write and pending and (resume is None or pending == resume)
                        and request.attempts < _UID_RESUME_LIMIT):
                    request.pending = pending
                    self._record_visibility("uid_pending", request.attempts)
                    return "等待原生插件就绪" if enabled else "关闭显示待确认"
                self._record_visibility("unconfirmed", request.attempts)
                return "显示未确认" if enabled else "关闭显示未确认，等待连接恢复"
            status = visibility_status(options, result)
            phase = {"运行中": "active", "未启用": "idle", "显示未确认": "unconfirmed"}.get(status, "waiting")
            self._record_visibility(phase, request.attempts)
            if status == "未启用":
                self._visibility_request = None
            return status

    def _release_visibility(self):
        if self._visibility_request is not None and not self._plugins_paused:
            try:
                self.configure_visibility({"anti_fade": False, "hide_uid": False},
                                          probe_dps=self._visibility_request.probe_dps)
            except Exception:
                pass  # 关闭时无法确认控制权，不重试。
        self._visibility_request = None
