# 定义 nte-core 错误类型、领域错误码和库存协议校验。
"""Protocol types and inventory DTO validation for nte-core."""

from __future__ import annotations

from dataclasses import dataclass

from collections.abc import Mapping, Sequence
from typing import Any


JsonObject = dict[str, Any]
MODS_PLUGIN_UNAVAILABLE_CODES = frozenset(
    {"MODS_PLUGIN_UNAVAILABLE", "EQUIPMENT_PLUGIN_UNAVAILABLE"}
)
MODS_PLUGIN_BUSY_CODES = frozenset(
    {"MODS_PLUGIN_BUSY", "EQUIPMENT_PLUGIN_BUSY"}
)


@dataclass(frozen=True)
class NteCoreRequestContext:
    """Local request identity only; never retain request or response payloads."""

    method: str
    executable_path: str | None
    executable_sha256: str | None
    handshake_confirmed: bool


class NteCoreError(RuntimeError):
    """Base nte-core integration error."""

    request_context: NteCoreRequestContext | None = None


class NteCoreNotFoundError(NteCoreError):
    """Raised when nte-core.exe cannot be resolved."""


class NteCoreProcessError(NteCoreError):
    def __init__(
        self,
        message: str,
        *,
        return_code: int | None = None,
        stderr_lines: Sequence[str] = (),
    ) -> None:
        super().__init__(message)
        self.return_code = return_code
        self.stderr_lines = tuple(stderr_lines)


class NteCoreProtocolError(NteCoreError):
    """Raised when stdout violates the JSON-RPC/NDJSON contract."""


class NteCoreTimeoutError(NteCoreError):
    def __init__(self, method: str, timeout: float) -> None:
        super().__init__(
            f"nte-core request timed out: {method} ({timeout:.1f}s)"
        )
        self.method = method
        self.timeout = timeout


class NteCoreRpcError(NteCoreError):
    def __init__(self, error: Mapping[str, Any]) -> None:
        self.code = int(error.get("code", -32603))
        self.message = str(error.get("message", "Core error"))
        data = error.get("data")
        self.data = dict(data) if isinstance(data, Mapping) else {}
        domain_code = self.data.get("domain_code")
        self.domain_code = (
            str(domain_code) if domain_code is not None else None
        )
        suffix = f" [{self.domain_code}]" if self.domain_code else ""
        super().__init__(
            f"nte-core RPC error {self.code}{suffix}: {self.message}"
        )


def nte_core_error_has_domain_code(
    error: object, codes: frozenset[str]
) -> bool:
    domain_code = getattr(error, "domain_code", None)
    if isinstance(domain_code, str):
        return domain_code in codes
    message = str(error)
    return any(f"[{code}]" in message for code in codes)


_DISPLAY_NOT_DISPATCHED = {
    "native.plugins.controls": "NATIVE_PLUGIN_CONTROL_NOT_DISPATCHED",
    "native.user.visibility": "NATIVE_USER_VISIBILITY_NOT_DISPATCHED",
}


def is_raw_capture_unavailable(error: object) -> bool:
    """仅接受 Core 在启动前拒绝原始记录的信号；旧客户端可能没有请求上下文。"""
    return (
        isinstance(error, NteCoreRpcError) and error.code == -32000
        and error.domain_code == "NATIVE_RAW_CAPTURE_UNAVAILABLE"
        and (error.request_context is None or error.request_context.method == "capture.start")
    )


def is_display_not_dispatched(error: object, method: str) -> bool:
    """只信本接口明确的派发前拒绝，普通异常、回读失败和错误文本都不能放行重试。"""
    if not isinstance(error, NteCoreRpcError) or error.code != -32000:
        return False
    context = error.request_context
    return ((context is None or context.method == method) and method in _DISPLAY_NOT_DISPATCHED
            and error.domain_code == _DISPLAY_NOT_DISPATCHED[method])


def pending_visibility_uid(error: object) -> str | None:
    """只接受同一显示接口明确给出的未派发 UID 标识，不解析错误文案。"""
    if (not isinstance(error, NteCoreRpcError) or error.code != -32000
            or error.domain_code != "NATIVE_USER_VISIBILITY_UID_PENDING"
            or (error.request_context is not None and error.request_context.method != "native.user.visibility")):
        return None
    value = error.data.get("detail")
    if isinstance(value, str) and len(value) == 16 and all(ch in "0123456789abcdef" for ch in value):
        return value
    return None


def is_native_capture_not_ready(error: object) -> bool:
    """Identify an explicit start rejection; its reason determines retryability."""
    return (
        isinstance(error, NteCoreRpcError)
        and error.code == -32001
        and error.message == "not_ready"
    )


NATIVE_CAPTURE_TRANSIENT_REASONS = frozenset({
    "sdk_initializing", "hook_initializing", "game_thread_pending", "world_unavailable",
    "controller_unavailable", "pawn_unavailable", "scene_transition",
})


def native_capture_readiness_message(error: NteCoreRpcError) -> str:
    """Describe only declared readiness facts, without exposing arbitrary provider text."""
    messages = {
        "sdk_initializing": "采集 DLL 正在初始化游戏数据接口",
        "hook_initializing": "采集 DLL 正在安装逐击 Hook",
        "game_thread_pending": "采集 DLL 尚未识别到游戏主线程回调",
        "world_unavailable": "采集 DLL 尚未读取到有效游戏世界",
        "controller_unavailable": "采集 DLL 尚未读取到本地角色控制器",
        "pawn_unavailable": "采集 DLL 尚未读取到可操作角色",
        "scene_transition": "采集 DLL 正在等待新场景就绪",
        "sdk_unavailable": "采集 DLL 无法初始化游戏数据接口，需要核对当前游戏版本与 SDK",
        "hook_unavailable": "采集 DLL 无法安装逐击 Hook，需要检查采集组件",
        "provider_stopping": "采集 DLL 正在停止，无法开始采集",
    }
    reason = error.data.get("reason")
    return messages.get(reason if isinstance(reason, str) else "",
                        "采集 DLL 未就绪且未提供可识别原因，请核对组件版本并重启游戏")


def translate_native_start_error(error: BaseException, stderr_lines: Sequence[str]) -> BaseException:
    """Translate known startup failures after the process streams have drained."""
    if any(line.strip() == 'error: native capture native_resources_unavailable' for line in stderr_lines):
        return NteCoreProcessError('采集 Core 缺少必需的内置资源，请更新完整的采集组件。')
    if any(line.strip() == 'error: native capture native_context_capability_required_restart_game'
           for line in stderr_lines):
        return NteCoreProcessError('游戏内的采集 DLL 版本过旧，请更新采集组件并重启游戏。')
    if any(line.strip() == 'error: native capture peer_identity_mismatch' for line in stderr_lines):
        return NteCoreProcessError('Core 与游戏的 Windows 登录身份或权限不一致，请以与游戏相同的用户和权限启动 Calc。')
    return error


def is_mods_plugin_unavailable_error(error: object) -> bool:
    return nte_core_error_has_domain_code(
        error, MODS_PLUGIN_UNAVAILABLE_CODES
    )


def hud_receipt_matches(options: dict[str, bool], result: dict) -> dict[str, bool]:
    """分别确认回执中的两个 HUD；V6 不回显旧就绪位，敌人栏关闭时不核对子选项。"""
    mask = result.get("options")
    if type(mask) is not int or not 0 <= mask <= 31 or any(
        type(result.get(key)) is not bool for key in ("installed", "rejected")
    ):
        return {"cooldown": False, "enemy_bars": False}
    enemy = options["enemy_bars"]
    return {
        "cooldown": bool(mask & 1) == options["cooldown"],
        "enemy_bars": bool(mask & 2) == enemy and (not enemy or (
            bool(mask & 8) == options["hp"] and bool(mask & 16) == options["unbalance"]
        )),
    }


def is_mods_plugin_busy_error(error: object) -> bool:
    return nte_core_error_has_domain_code(error, MODS_PLUGIN_BUSY_CODES)


_EQUIPMENT_UNKNOWN_MESSAGES = frozenset({"control_timeout", "equipment_outcome_unknown_no_replay"})


def is_equipment_not_dispatched(error: object) -> bool:
    # V6 只将 control_busy 映射到领域忙碌；未进入受理阶段的取消由 Core 原样转发。
    return (isinstance(error, NteCoreRpcError) and error.code == -32001
            and error.domain_code is None and error.message == "equipment_not_dispatched")


def is_equipment_pre_dispatch_rejection(error: BaseException) -> bool:
    """装配和仓库共用协议判定，重试次数、身份复核和后验确认仍由各自调用方负责。"""
    if isinstance(error, NteCoreRpcError):
        if error.message in _EQUIPMENT_UNKNOWN_MESSAGES:
            return False
        if error.domain_code is None:
            return is_equipment_not_dispatched(error) or (
                error.code == -32001 and error.message == "source_changed"
            )
    return is_mods_plugin_busy_error(error)


def equipment_request_failure_kind(error: object) -> str:
    """Return a stable UI/report category without discarding the original error."""

    if isinstance(error, NteCoreRpcError) and error.code == -32001 and error.message in _EQUIPMENT_UNKNOWN_MESSAGES:
        return "outcome_unknown"
    if is_mods_plugin_busy_error(error):
        return "plugin_busy"
    if is_mods_plugin_unavailable_error(error):
        return "plugin_unavailable"
    if isinstance(error, NteCoreTimeoutError):
        return "core_request_timeout"
    if getattr(error, "domain_code", None) == "EQUIPMENT_OUTCOME_UNKNOWN":
        return "outcome_unknown"
    if is_equipment_not_dispatched(error) or getattr(error, "domain_code", None) == "EQUIPMENT_REQUEST_REJECTED":
        return "request_rejected"
    return "apply_error"


def inventory_item_placement(
    item: Mapping[str, Any],
) -> tuple[int, int] | None:
    placement = item.get("equipped_placement")
    if placement is None:
        return None
    if not isinstance(placement, Mapping):
        raise NteCoreProtocolError(
            "inventory equipped_placement must be an object or null"
        )
    row = placement.get("row")
    column = placement.get("column")
    if (
        isinstance(row, bool)
        or not isinstance(row, int)
        or isinstance(column, bool)
        or not isinstance(column, int)
        or not 1 <= row <= 5
        or not 1 <= column <= 5
    ):
        raise NteCoreProtocolError(
            "inventory equipped_placement row and column "
            "must be integers in 1..5"
        )
    return row, column


def group_inventory_items_by_character(
    snapshot: Mapping[str, Any],
) -> dict[int, list[JsonObject]]:
    items = snapshot.get("items")
    if not isinstance(items, list):
        raise NteCoreProtocolError("inventory snapshot items must be an array")
    grouped: dict[int, list[JsonObject]] = {}
    for item in items:
        if not isinstance(item, Mapping):
            raise NteCoreProtocolError(
                "inventory snapshot item must be an object"
            )
        inventory_item_placement(item)
        character_id = item.get("equipped_character_id")
        if character_id is None:
            continue
        if (
            isinstance(character_id, bool)
            or not isinstance(character_id, int)
            or character_id <= 0
        ):
            raise NteCoreProtocolError(
                "inventory equipped_character_id must be "
                "a positive integer or null"
            )
        grouped.setdefault(character_id, []).append(dict(item))
    return grouped
