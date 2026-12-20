# 同一组容量门槛供实时状态、外部查询和战报提示使用。只接收经采集协议校验的数据。
from __future__ import annotations

from collections.abc import Mapping

CAPACITY_FIELDS = (
    ("bytes", "used_bytes", "limit_bytes"),
    ("hit", "hit_rows", "hit_limit"),
    ("buff", "buff_rows", "buff_limit"),
    ("context", "context_rows", "context_limit"),
)


def capacity_alerts(capacity: Mapping[str, int | bool | None]) -> tuple[tuple[str, ...], bool]:
    # 到达 80% 只提醒，不动采集。来源待定与目标被过滤也不能单独证明发生丢弃。
    pressure = tuple(
        name for name, field, limit in CAPACITY_FIELDS
        if (used := capacity.get(field)) is not None and (total := capacity.get(limit))
        and used * 5 >= total * 4
    )
    lost = any(capacity.get(key) for key in ("dropped_records", "dropped_contexts", "source_dropped_records"))
    return pressure, lost
