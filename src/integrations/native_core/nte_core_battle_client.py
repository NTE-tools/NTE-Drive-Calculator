# nte-core 战斗记录与逐击轴查询辅助函数（无 Mixin 继承耦合）。
"""Battle record and hit-axis RPC query helpers for the nte-core client."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import re
from typing import Any

from src.domain.battle_report.capture.capacity import CAPACITY_FIELDS, capacity_alerts
from src.integrations.native_core.nte_core_protocol import JsonObject, NteCoreProtocolError

_LIVE_CAPABILITY = "native_battle_live_record_v1"
_BUDGET_PAIRS = tuple((used, limit) for _, used, limit in CAPACITY_FIELDS)
_HIT_COUNTS = ("retained_rows", "discarded_rows", "pending_rows")
_PROVIDER_COUNTS = (
    "dropped_records", "dropped_contexts", "source_dropped_records", "rejected_targets", "unresolved_records",
)


def supports_live_record(client: object) -> bool:
    hello = getattr(client, "hello_result", None)
    capabilities = hello.get("capabilities") if isinstance(hello, Mapping) else None
    return (getattr(client, "native_capture", False) is True
            and isinstance(capabilities, (list, tuple)) and _LIVE_CAPABILITY in capabilities)


def capture_capacity(record: Mapping[str, Any], *, projected: bool) -> dict | None:
    """隔离实时投影与终局原始记录。容量只是诊断，缺失或矛盾不阻止有效战报结算。"""
    native = record.get("native_capture") or {}
    if projected and native.get("live_projection") != _LIVE_CAPABILITY:
        raise NteCoreProtocolError("原生实时查询返回了未知投影")
    if not projected and "live_projection" in native:
        raise NteCoreProtocolError("完整战报读取返回了实时投影")
    raw = native.get("live_capacity")
    if not isinstance(raw, Mapping):
        return None
    keys = (*_HIT_COUNTS, *(key for pair in _BUDGET_PAIRS for key in pair))
    if any(type(raw.get(k)) is not int or raw[k] < 0 for k in keys):
        return None
    if (any(not raw[limit] or raw[count] > raw[limit] for count, limit in _BUDGET_PAIRS)
            or sum(raw[k] for k in _HIT_COUNTS) != raw["hit_rows"]):
        return None
    result = {key: raw[key] for key in keys}
    for key in _PROVIDER_COUNTS:
        value = raw.get(key)
        result[key] = value if type(value) is int and value >= 0 else None
    pressure, lost = capacity_alerts(result)
    result["warning"] = bool(pressure) or lost
    return result


def _check_core(client: object, digest: str) -> None:
    if getattr(client, "executable_sha256", None) != digest or not supports_live_record(client):
        raise NteCoreProtocolError("最终复核期间原生采集组件身份发生变化")


def can_confirm_live(
    client: object, digest: str | None, full: Mapping[str, Any], pages: Sequence[Mapping[str, Any]],
) -> bool:
    """只优化原生 v5 的已冻结终局。可选证据缺失时保留原来的两次完整读取。"""
    if (not supports_live_record(client) or not digest or not re.fullmatch("[0-9a-fA-F]{64}", digest)
            or full.get("contract_version") != 5 or full.get("source") != "native_dll"):
        return False
    _check_core(client, digest)
    native = full.get("native_capture") or {}
    capacity = capture_capacity(full, projected=False)
    # 必须使用原始字段。旧 DTO 的 axis_complete 和 axis_total_hits 有兼容默认值。
    if (full.get("state") != "finalized" or full.get("axis_complete") is not True
            or native.get("transportComplete") is not True or capacity is None
            or not all(isinstance(native.get(k), str) and native[k]
                       for k in ("providerId", "captureId", "seq", "hitCount", "contextCount", "effectEventCount"))
            or not all(isinstance(native.get(k), list) for k in ("contextEvents", "buffEvents", "lifecycleEvents"))
            or not full.get("axis_first_sequence") or not full.get("capture_operation_id")):
        return False
    retained = capacity["retained_rows"]
    if (full["battle_record_id"] != full["capture_operation_id"] or full["battle_record_id"] != native["captureId"]
            or full.get("axis_total_hits") != str(retained) or native["hitCount"] != str(capacity["hit_rows"])
            or native["contextCount"] != str(capacity["context_rows"])
            or native["effectEventCount"] != str(capacity["buff_rows"])
            or len(native["contextEvents"]) != capacity["context_rows"]
            or len(native["buffEvents"]) != capacity["buff_rows"]
            or sum(len(page["rows"]) for page in pages) != retained
            or any(not page["complete"] or not page["finalized"] or page["total_hits"] != str(retained)
                   or page["retained_hits"] != retained for page in pages)):
        raise NteCoreProtocolError("原生终局身份或事件计数不一致")
    return True


def confirm_live(
    client: object, digest: str, full: Mapping[str, Any], projection: Mapping[str, Any] | None,
) -> None:
    """复核相同响应的公开字段，保留第一份完整数据。只建立浅引用，避免再复制原始事件。"""
    _check_core(client, digest)
    if projection is None or capture_capacity(projection, projected=True) is None:
        raise NteCoreProtocolError("未收到完整的终局复核信号")
    # 原生桥在 ended 后停止接收事件，迟到时钟不会修改冻结状态。只有三组历史数组的投影不同。
    expected = dict(full)
    native = expected["native_capture"] = dict(full["native_capture"])
    del native["buffEvents"], native["lifecycleEvents"]
    native["contextEvents"] = [row for row in native["contextEvents"] if row.get("kind") == "combat_context"]
    native["live_projection"] = _LIVE_CAPABILITY
    if (projection.get("axis_complete") is not True
            or projection["native_capture"].get("transportComplete") is not True or projection != expected):
        raise NteCoreProtocolError("原生终局复核与冻结记录不一致")


RpcCaller = Callable[[str, Mapping[str, Any] | None], JsonObject]


def query_battle_record(
    call_rpc: RpcCaller,
    *,
    battle_record_id: str | None = None,
    subtract_time_stop: bool = True,
    live: bool = False,
) -> JsonObject | None:
    """Query one battle summary record from nte-core via explicit RPC delegation."""

    return call_rpc(
        "battle.get_live_record" if live else "battle.get_record",
        {
            "battle_record_id": battle_record_id,
            "subtract_time_stop": subtract_time_stop,
        },
    )


def query_battle_axis(
    call_rpc: RpcCaller,
    *,
    battle_record_id: str,
    cursor: str | None = None,
    limit: int = 500,
) -> JsonObject | None:
    """Query one paginated battle hit-axis slice from nte-core via explicit RPC delegation."""

    if (
        not isinstance(limit, int)
        or isinstance(limit, bool)
        or not 1 <= limit <= 500
    ):
        raise ValueError("battle axis limit must be between 1 and 500")
    normalized_record_id = str(battle_record_id).strip()
    if not normalized_record_id:
        raise ValueError("battle_record_id must not be empty")
    normalized_cursor = None if cursor is None else str(cursor).strip()
    if normalized_cursor == "":
        raise ValueError("battle axis cursor must not be empty")
    return call_rpc(
        "battle.get_axis",
        {
            "battle_record_id": normalized_record_id,
            "cursor": normalized_cursor,
            "limit": limit,
        },
    )
