# 验证抓包诊断仅记录固定阶段和聚合数字，拒绝未知字段或非计数。
import json
from unittest.mock import patch

from src.integrations.native_core import native_transport_diagnostics as transport
from src.observability.redaction import redact_log_fields


def test_inventory_diagnostic_redacted_fields_and_invalid_input():
    counts = dict.fromkeys(transport._FLOW + transport._PARSE, 0)
    counts.update(frames=31, marker=4, raw_names=9, sent=1, accepted=1)
    prefix = "nte_inventory_v1 "
    with patch.object(transport, "log_event") as event:
        for stage in ("start", "progress", "stop", "queued", "queue_failed"):
            transport.output_diagnostic(prefix + json.dumps(dict(stage=stage, counts=counts)), core_pid=7)
            assert event.call_args.args[1] == "inventory_sync.packet_stages"
            fields = redact_log_fields(event.call_args.kwargs)
            assert fields["stage"] == stage and fields["core_pid"] == 7
            assert fields["flow"] | fields["parsing"] == counts
        assert event.call_count == 5
        event.reset_mock()
        for bad in ({}, dict(counts, uid=1), dict(counts, frames=True), dict(counts, sent=-1),
                    dict(counts, sent=2**64), dict(counts, sent="invalid")):
            transport.output_diagnostic(prefix + json.dumps(dict(stage="progress", counts=bad)))
        for bad in ("{", "x" * 2000, json.dumps(dict(stage="invalid", counts=counts))):
            transport.output_diagnostic(prefix + bad)
        event.assert_not_called()
