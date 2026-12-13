# 验证战报查询请求和装配日志 UID 脱敏。
"""Verify battle query requests and assembly log UID redaction."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from src.features.drive_assembly.assembly_session import _log_assembly_plan_diagnostics
from src.integrations.native_core.nte_core import NteCoreClient
from src.observability.redaction import user_id_hash


class BattleQueryAndRedactionTests(unittest.TestCase):
    def test_battle_queries_forward_parameters_and_reject_invalid_limit(self) -> None:
        client = NteCoreClient(command=("fake-core",))
        recorded: list[tuple[str, dict[str, object]]] = []

        def fake_call(method: str, params: dict[str, object] | None = None) -> dict[str, object]:
            recorded.append((method, dict(params or {})))
            return {"ok": True}

        client.call = fake_call  # type: ignore[method-assign]
        self.assertEqual(
            client.get_battle_record(battle_record_id="rec-1", subtract_time_stop=False),
            {"ok": True},
        )
        self.assertEqual(
            client.get_battle_axis(battle_record_id="rec-1", cursor="cur-2", limit=100),
            {"ok": True},
        )
        self.assertEqual(
            recorded,
            [
                ("battle.get_record", {"battle_record_id": "rec-1", "subtract_time_stop": False}),
                ("battle.get_axis", {"battle_record_id": "rec-1", "cursor": "cur-2", "limit": 100}),
            ],
        )
        with self.assertRaises(ValueError):
            client.get_battle_axis(battle_record_id="rec-1", limit=0)

    def test_user_id_hash_redacts_deterministically(self) -> None:
        raw_uid = "nte-module-42-987654321"
        digest = user_id_hash(raw_uid)
        self.assertEqual(len(digest), 16)
        self.assertEqual(digest, user_id_hash(f"  {raw_uid}  "))
        self.assertNotIn("987654321", digest)
        self.assertNotIn("nte-module", digest)
        self.assertEqual(user_id_hash(None), "unknown")
        self.assertEqual(user_id_hash(""), "unknown")
        self.assertEqual(user_id_hash("未知"), "unknown")

    def test_assembly_session_diagnostics_log_uses_user_id_hash(self) -> None:
        raw_uid = "nte-module-7-123456789"
        plan = {
            "roles": ["测试角色"],
            "ready_count": 1,
            "role_count": 1,
            "role_plans": [
                {
                    "role_name": "测试角色",
                    "available": True,
                    "tape_count": 0,
                    "drive_count": 1,
                    "actions": [],
                    "drive_blocks": [
                        {
                            "block_id": "b1",
                            "drive": {"uid": raw_uid, "quality": "SSR", "shape_id": "1x1"},
                        }
                    ],
                }
            ],
        }
        messages: list[str] = []
        with patch(
            "src.features.drive_assembly.assembly_session.logger.info",
            side_effect=lambda msg, *args: messages.append(str(msg)),
        ):
            _log_assembly_plan_diagnostics(plan, (1920, 1080), (0, 0, 1920, 1080))
        joined = "\n".join(messages)
        self.assertIn(f"user_id_hash={user_id_hash(raw_uid)}", joined)
        self.assertNotIn(raw_uid, joined)


if __name__ == "__main__":
    unittest.main()
