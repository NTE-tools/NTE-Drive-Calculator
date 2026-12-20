# 合成装配和背包数据，核对输出可关联且不暴露原始实例标识。
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.features.drive_assembly import assembly_session
from src.observability.redaction import sanitize_local_log_text, user_id_hash
from src.services.equipment.assembly import apply
from src.services.inventory.sync.stabilizer import _validated_content
from tests.storage.test_user_data_inventory_dao import item, snapshot


def test_assembly_log_and_cache_fallback_hide_identifiers(monkeypatch):
    raw = "nte-module-9876123-19283746"
    assert user_id_hash(" " + raw) == user_id_hash(raw) != user_id_hash("other")
    assert user_id_hash(None) == user_id_hash("未知") == "unknown"
    log = Mock()
    monkeypatch.setattr(apply, "logger", log)
    monkeypatch.setattr(assembly_session, "logger", log)
    row = dict(uid_slot=9876123, uid_serial=19283746, source="snapshot", last_seen_snapshot_id=2)
    fake = SimpleNamespace(user_dao=SimpleNamespace(list_character_instance_mappings=lambda _: [row]))
    result = apply.EquipmentApplyService.resolve_character_uid(fake, 11, 3)
    assert result == {"slot": 9876123, "serial": 19283746}
    assembly_session._log_assembly_plan_diagnostics(
        {"role_plans": [{"available": True, "drive_blocks": [{"drive": {"uid": raw}}]}]},
        (1920, 1080), (0, 0, 1920, 1080),
    )
    messages = [args[0].format(*args[1:]) if len(args) > 1 else args[0] for _, args, _ in log.mock_calls]
    body = sanitize_local_log_text(" ".join(messages))
    assert user_id_hash("9876123:19283746") in body and user_id_hash(raw) in body
    assert "9876123" not in body and "19283746" not in body


def test_duplicate_item_error_does_not_disclose_uid():
    row = item(19283746, 9876123)
    with pytest.raises(ValueError, match="重复 UID") as error:
        _validated_content(snapshot(1, [row, row]))
    assert "9876123" not in str(error.value) and "19283746" not in str(error.value)
