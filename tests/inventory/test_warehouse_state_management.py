# 校验仓库状态管理通过本地核心组件写回并等待新快照确认。

NTE_TEST_TIER = "core"
import unittest
from contextlib import nullcontext
from types import SimpleNamespace


class _CompleteSnapshot:
    read_consistent_state = staticmethod(nullcontext)

    def inventory_snapshot_summary(self, snapshot_id):
        count = len(self.list_inventory_items(snapshot_id))
        return {"source": "nte_core", "complete": True, "declared_item_count": count, "stored_item_count": count}


class WarehouseStateManagementTests(unittest.TestCase):
    def test_reviewed_preview_target_reaches_uid_plan_writer_and_confirmed_snapshot(self):
        from src.services.inventory.management.warehouse_state_management import WarehouseStateManagementService

        class Dao(_CompleteSnapshot):
            snapshot_id = 7

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def current_inventory_snapshot_id(self):
                return self.snapshot_id

            def list_inventory_items(self, snapshot_id):
                return [{"kind": "module", "uid_slot": 1, "uid_serial": 10,
                         "locked": snapshot_id == 7, "discarded": snapshot_id == 8}]

            def list_inventory_items_with_runtime_state(self, snapshot_id):
                return self.list_inventory_items(snapshot_id)

            def list_allocation_locked_equipment_owners(self):
                return []

        dao = Dao()

        class Sync:
            is_running = True
            state = SimpleNamespace(phase="listening")
            core_hello_result = {"capabilities": ["equipment"]}

            def __init__(self):
                self.calls = []

            def equipment_batch(self):
                return nullcontext()

            def set_item_discarded(self, *, equipment, discarded):
                self.calls.append(("discarded", equipment, discarded))

            def set_item_locked(self, *, equipment, locked):
                self.calls.append(("locked", equipment, locked))

            def wait_for_snapshot(self, *, after_snapshot_id, timeout):
                if after_snapshot_id != 7:
                    raise AssertionError("confirmation must advance from the frozen plan")
                dao.snapshot_id = 8
                return SimpleNamespace(last_snapshot_id=8)

        sync = Sync()
        service = WarehouseStateManagementService("unused.sqlite3", sync, dao_factory=lambda _path: dao)
        plan = service.plan_manual_changes(7, {"nte-module-1-10": "discarded"})
        self.assertEqual(7, plan.snapshot_id)
        self.assertEqual("discarded", plan.changes[0]["target_state"])
        self.assertEqual({"slot": 1, "serial": 10}, plan.changes[0]["equipment"])
        result = service.apply(plan)
        self.assertEqual([("locked", {"slot": 1, "serial": 10}, False),
                          ("discarded", {"slot": 1, "serial": 10}, True)], sync.calls)
        self.assertTrue(result.verified)
        self.assertEqual(8, result.after_snapshot_id)
        self.assertEqual(1, result.summary["discard_set_count"])
        self.assertEqual(["discarded"], [change["target_state"] for change in result.reported_changes])

    def test_manual_plan_uses_pinned_snapshot_and_omits_unchanged_target(self):
        from src.services.inventory.management.warehouse_state_management import WarehouseStateManagementService

        rows = [
            {"kind": "module", "uid_slot": 1, "uid_serial": 10, "locked": False, "discarded": False},
            {"kind": "core", "uid_slot": 2, "uid_serial": 20, "locked": True, "discarded": False},
        ]

        class Dao:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def current_inventory_snapshot_id(self):
                return 7

            def list_inventory_items(self, snapshot_id):
                if snapshot_id != 7:
                    raise AssertionError("unexpected snapshot")
                return rows

            def list_inventory_items_with_runtime_state(self, snapshot_id):
                return self.list_inventory_items(snapshot_id)

            def list_allocation_locked_equipment_owners(self):
                return []

        dao = Dao()
        service = WarehouseStateManagementService("unused.sqlite3", object(), dao_factory=lambda _path: dao)

        plan = service.plan_manual_changes(
            7,
            {"nte-module-1-10": "discarded", "nte-core-2-20": "locked"},
        )

        self.assertEqual(7, plan.snapshot_id)
        self.assertEqual(1, len(plan.changes))
        self.assertEqual({"slot": 1, "serial": 10}, plan.changes[0]["equipment"])
        self.assertEqual("discarded", plan.changes[0]["target_state"])

    def test_apply_waits_through_intermediate_snapshot_until_changes_match(self):
        from src.services.inventory.management.warehouse_state_management import (
            WarehouseStateManagementPlan,
            WarehouseStateManagementService,
        )

        before_rows = [
            {"uid_slot": 1, "uid_serial": 10, "locked": False, "discarded": False},
            {"uid_slot": 2, "uid_serial": 20, "locked": True, "discarded": False},
        ]
        intermediate_rows = [
            {"uid_slot": 1, "uid_serial": 10, "locked": False, "discarded": True},
            {"uid_slot": 2, "uid_serial": 20, "locked": True, "discarded": False},
        ]
        confirmed_rows = [
            {"uid_slot": 1, "uid_serial": 10, "locked": False, "discarded": True},
            {"uid_slot": 2, "uid_serial": 20, "locked": False, "discarded": False},
        ]

        class Dao(_CompleteSnapshot):
            snapshot_id = 7

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def current_inventory_snapshot_id(self):
                return self.snapshot_id

            def list_inventory_items(self, snapshot_id):
                return {
                    7: before_rows,
                    8: intermediate_rows,
                    9: confirmed_rows,
                }[snapshot_id]

            def list_inventory_items_with_runtime_state(self, snapshot_id):
                return self.list_inventory_items(snapshot_id)

        dao = Dao()

        class Sync:
            def equipment_batch(self):
                from contextlib import nullcontext
                return nullcontext()

            is_running = True
            state = SimpleNamespace(phase="listening")
            core_hello_result = {"capabilities": ["equipment"]}

            def __init__(self):
                self.calls = []
                self.snapshot_waits = []
                self.guards = []

            def set_item_discarded(self, *, equipment, discarded):
                self.calls.append(("discarded", equipment, discarded))

            def set_item_locked(self, *, equipment, locked):
                self.calls.append(("locked", equipment, locked))

            def wait_for_snapshot(self, *, after_snapshot_id, timeout):
                self.snapshot_waits.append(after_snapshot_id)
                next_snapshot_id = {7: 8, 8: 9}[after_snapshot_id]
                dao.snapshot_id = next_snapshot_id
                return SimpleNamespace(last_snapshot_id=next_snapshot_id)

            def begin_full_inventory_guard(self, item_uids, *, source_snapshot_id=None):
                token = object()
                self.guards.append(("begin", item_uids, token, source_snapshot_id))
                return token

            def end_full_inventory_guard(self, token):
                self.guards.append(("end", token))

        sync = Sync()
        service = WarehouseStateManagementService("unused.sqlite3", sync, dao_factory=lambda _path: dao)
        plan = WarehouseStateManagementPlan(
            snapshot_id=7,
            changes=(
                {"equipment": {"slot": 1, "serial": 10}, "target_state": "discarded", "current_state": "normal"},
                {"equipment": {"slot": 2, "serial": 20}, "target_state": "normal", "current_state": "locked"},
            ),
            filter_summary={},
        )

        progress_messages = []
        result = service.apply(
            plan,
            progress_callback=progress_messages.append,
        )

        self.assertEqual(
            [
                ("discarded", {"slot": 1, "serial": 10}, True),
                ("locked", {"slot": 2, "serial": 20}, False),
            ],
            sync.calls,
        )
        self.assertEqual(7, result.before_snapshot_id)
        self.assertEqual(9, result.after_snapshot_id)
        self.assertTrue(result.verified)
        self.assertIsNone(result.verification_error)
        self.assertEqual([7, 8], sync.snapshot_waits)
        self.assertEqual("begin", sync.guards[0][0])
        self.assertEqual(frozenset({(1, 10), (2, 20)}), sync.guards[0][1])
        self.assertEqual(7, sync.guards[0][3])
        self.assertEqual(("end", sync.guards[0][2]), sync.guards[1])
        self.assertIn("正在向游戏提交装备状态：1/2", progress_messages)
        self.assertIn("正在向游戏提交装备状态：2/2", progress_messages)
        self.assertTrue(any("快照 #8 尚有" in message for message in progress_messages))
        self.assertTrue(
            any("新快照 #9 已确认" in message for message in progress_messages)
        )
        self.assertEqual(1, result.summary["discard_set_count"])
        self.assertEqual(1, result.summary["lock_clear_count"])
        self.assertEqual(
            (
                {"uid": "nte-core-1-10", "target_state": "discarded", "current_state": "normal", "equipment": {"slot": 1, "serial": 10}},
                {"uid": "nte-core-2-20", "target_state": "normal", "current_state": "locked", "equipment": {"slot": 2, "serial": 20}},
            ),
            result.changes,
        )

    def test_apply_preserves_dispatched_result_when_snapshot_confirmation_times_out(self):
        from src.services.inventory.management.warehouse_state_management import (
            WarehouseStateManagementPlan,
            WarehouseStateManagementService,
        )

        rows = [
            {
                "uid_slot": 1,
                "uid_serial": 10,
                "locked": False,
                "discarded": False,
            },
        ]

        class Dao:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def current_inventory_snapshot_id(self):
                return 7

            def list_inventory_items(self, snapshot_id):
                self.snapshot_id = snapshot_id
                return rows

            def list_inventory_items_with_runtime_state(self, snapshot_id):
                return self.list_inventory_items(snapshot_id)

        class Sync:
            def equipment_batch(self):
                from contextlib import nullcontext
                return nullcontext()

            is_running = True
            state = SimpleNamespace(phase="listening")
            core_hello_result = {"capabilities": ["equipment"]}

            def __init__(self):
                self.calls = []

            def set_item_discarded(self, *, equipment, discarded):
                self.calls.append((equipment, discarded))

            def set_item_locked(self, *, equipment, locked):
                raise AssertionError("unexpected lock RPC")

            def wait_for_snapshot(self, *, after_snapshot_id, timeout):
                raise TimeoutError("test timeout")

        sync = Sync()
        service = WarehouseStateManagementService(
            "unused.sqlite3",
            sync,
            dao_factory=lambda _path: Dao(),
        )
        plan = WarehouseStateManagementPlan(
            snapshot_id=7,
            changes=(
                {
                    "equipment": {"slot": 1, "serial": 10},
                    "target_state": "discarded",
                    "current_state": "normal",
                },
            ),
            filter_summary={},
        )

        result = service.apply(plan, confirmation_timeout=0.01)

        self.assertEqual(
            [({"slot": 1, "serial": 10}, True)],
            sync.calls,
        )
        self.assertIsNone(result.after_snapshot_id)
        self.assertFalse(result.verified)
        self.assertIn("未在限定时间", result.verification_error or "")
        self.assertEqual("discarded", result.changes[0]["target_state"])

    def test_one_key_management_projects_submitted_state_without_a_snapshot(self):
        from src.services.inventory.management.warehouse_state_management import (
            WarehouseStateManagementPlan,
            WarehouseStateManagementService,
        )

        rows = [{
            "uid_slot": 1, "uid_serial": 10, "locked": False,
            "discarded": False, "equipped": False,
            "equipped_character_uid": None, "equipped_character_id": None,
            "equipped_placement": None,
        }]

        class Dao:
            def __init__(self):
                self.projected = []

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def current_inventory_snapshot_id(self):
                return 7

            def list_inventory_items(self, _snapshot_id):
                return rows

            def apply_inventory_command_state_projection(self, snapshot_id, projection):
                self.projected.append((snapshot_id, projection))
                return len(projection)

            def list_inventory_items_with_runtime_state(self, snapshot_id):
                return self.list_inventory_items(snapshot_id)

        class Sync:
            def equipment_batch(self):
                from contextlib import nullcontext
                return nullcontext()

            is_running = True
            state = SimpleNamespace(phase="listening")
            core_hello_result = {"capabilities": ["equipment"]}

            def set_item_discarded(self, **_kwargs):
                return None

            def set_item_locked(self, **_kwargs):
                raise AssertionError("unexpected lock RPC")

            def wait_for_snapshot(self, **_kwargs):
                raise TimeoutError

        dao = Dao()
        plan = WarehouseStateManagementPlan(
            snapshot_id=7,
            changes=({
                "equipment": {"slot": 1, "serial": 10},
                "target_state": "discarded",
                "current_state": "normal",
            },),
            filter_summary={"discard": 1},
            command_projection_allowed=True,
        )

        result = WarehouseStateManagementService(
            "unused.sqlite3", Sync(), dao_factory=lambda _path: dao,
        ).apply(plan, confirmation_timeout=0.01)

        self.assertFalse(result.verified)
        self.assertEqual(7, dao.projected[0][0])
        self.assertTrue(dao.projected[0][1][0]["discarded"])
        self.assertFalse(dao.projected[0][1][0]["locked"])

    def test_one_key_management_reports_observed_inventory_reduction(self):
        from src.services.inventory.management.warehouse_state_management import (
            WarehouseStateManagementPlan,
            WarehouseStateManagementService,
        )

        class Dao:
            def __enter__(self): return self
            def __exit__(self, *_args): return None
            def current_inventory_snapshot_id(self): return 7
            def list_inventory_items(self, _snapshot_id):
                return [{"uid_slot": 1, "uid_serial": 10, "locked": False, "discarded": False}]
            def apply_inventory_command_state_projection(self, *_args): return 1

            def list_inventory_items_with_runtime_state(self, snapshot_id):
                return self.list_inventory_items(snapshot_id)

        class Sync:
            def equipment_batch(self):
                from contextlib import nullcontext
                return nullcontext()

            is_running = True
            state = SimpleNamespace(phase="listening")
            core_hello_result = {"capabilities": ["equipment"]}
            def begin_full_inventory_guard(self, *_args, **_kwargs): return "guard"
            def end_full_inventory_guard(self, _token): return None
            def guard_observed_inventory_reduction(self, token): return token == "guard"
            def set_item_discarded(self, **_kwargs): return None
            def set_item_locked(self, **_kwargs): raise AssertionError("unexpected lock RPC")
            def wait_for_snapshot(self, **_kwargs): raise TimeoutError

        result = WarehouseStateManagementService(
            "unused.sqlite3", Sync(), dao_factory=lambda _path: Dao(),
        ).apply(WarehouseStateManagementPlan(
            snapshot_id=7,
            changes=({"equipment": {"slot": 1, "serial": 10}, "target_state": "discarded"},),
            filter_summary={"discard": 1},
            command_projection_allowed=True,
        ), confirmation_timeout=0.01)

        self.assertTrue(result.inventory_reduction_observed)

    def test_one_key_management_replaces_inventory_when_one_packet_covers_all_targets(self):
        from src.services.inventory.management.warehouse_state_management import (
            WarehouseStateManagementPlan,
            WarehouseStateManagementService,
        )

        action_packet = {
            "method": "event.inventory.snapshot",
            "params": {"complete": True, "item_count": 1, "items": [{"uid": {"slot": 1, "serial": 10}}]},
        }

        class Dao:
            def __init__(self): self.imported = []
            def __enter__(self): return self
            def __exit__(self, *_args): return None
            def current_inventory_snapshot_id(self): return 7
            def list_inventory_items(self, snapshot_id):
                if snapshot_id == 7:
                    return [{"uid_slot": 1, "uid_serial": 10, "locked": False, "discarded": False}]
                return [{"uid_slot": 1, "uid_serial": 10, "locked": False, "discarded": True}]
            def apply_inventory_command_state_projection(self, *_args): return 1
            def import_inventory_snapshot(self, packet, *, source):
                self.imported.append((packet, source))
                return 8

            def list_inventory_items_with_runtime_state(self, snapshot_id):
                return self.list_inventory_items(snapshot_id)

        class Sync:
            def equipment_batch(self):
                from contextlib import nullcontext
                return nullcontext()

            is_running = True
            state = SimpleNamespace(phase="listening")
            core_hello_result = {"capabilities": ["equipment"]}
            def begin_full_inventory_guard(self, *_args, **_kwargs): return "guard"
            def end_full_inventory_guard(self, _token): return None
            def scoped_equipment_snapshot_cursor(self): return 4
            def set_item_discarded(self, **_kwargs): return None
            def set_item_locked(self, **_kwargs): raise AssertionError("unexpected lock RPC")
            def wait_for_snapshot(self, **_kwargs): raise TimeoutError
            def wait_for_action_inventory_snapshot(self, required, *, after_cursor, timeout):
                assert required == frozenset({(1, 10)})
                assert after_cursor == 4
                return action_packet

        dao = Dao()
        result = WarehouseStateManagementService(
            "unused.sqlite3", Sync(), dao_factory=lambda _path: dao,
        ).apply(WarehouseStateManagementPlan(
            snapshot_id=7,
            changes=({"equipment": {"slot": 1, "serial": 10}, "target_state": "discarded"},),
            filter_summary={"discard": 1},
            command_projection_allowed=True,
        ), confirmation_timeout=0.01)

        self.assertEqual(8, result.after_snapshot_id)
        self.assertTrue(result.verified)
        self.assertEqual("nte_core", dao.imported[0][1])

    def test_state_rpc_timeout_keeps_guard_for_late_local_state_delta(self):
        from src.services.inventory.management.warehouse_state_management import (
            WarehouseStateManagementPlan,
            WarehouseStateManagementService,
        )

        class Dao:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def current_inventory_snapshot_id(self):
                return 7

            def list_inventory_items(self, snapshot_id):
                assert snapshot_id == 7
                return [{
                    "uid_slot": 1,
                    "uid_serial": 10,
                    "locked": False,
                    "discarded": False,
                }]

            def list_inventory_items_with_runtime_state(self, snapshot_id):
                return self.list_inventory_items(snapshot_id)

        class Sync:
            def equipment_batch(self):
                from contextlib import nullcontext
                return nullcontext()

            is_running = True
            state = SimpleNamespace(phase="listening")
            core_hello_result = {"capabilities": ["equipment"]}

            def __init__(self):
                self.guards = []

            def begin_full_inventory_guard(self, item_uids, *, source_snapshot_id=None):
                token = object()
                self.guards.append(("begin", item_uids, source_snapshot_id, token))
                return token

            def finish_full_inventory_guard(self, token, *, grace_seconds):
                self.guards.append(("finish", token, grace_seconds))
                return True

            def end_full_inventory_guard(self, _token):
                raise AssertionError("timeout must retain the guard")

            def set_item_discarded(self, **_kwargs):
                raise TimeoutError("equipment.set_item_discarded timeout")

            def set_item_locked(self, **_kwargs):
                raise AssertionError("unexpected lock RPC")

        sync = Sync()
        service = WarehouseStateManagementService(
            "unused.sqlite3",
            sync,
            dao_factory=lambda _path: Dao(),
        )
        plan = WarehouseStateManagementPlan(
            snapshot_id=7,
            changes=({
                "equipment": {"slot": 1, "serial": 10},
                "target_state": "discarded",
                "current_state": "normal",
            },),
            filter_summary={},
        )

        with self.assertRaisesRegex(TimeoutError, "set_item_discarded"):
            service.apply(plan)

        self.assertEqual(("begin", frozenset({(1, 10)}), 7, sync.guards[0][3]), sync.guards[0])
        self.assertEqual(("finish", sync.guards[0][3], 90.0), sync.guards[1])


def test_saved_snapshot_confirms_without_notification(tmp_path):
    from src.services.inventory.management.warehouse_state_management import WarehouseStateManagementService
    from src.storage.sqlite.user_data_dao import UserDataDao
    from tests.storage.test_user_data_inventory_dao import item, snapshot

    path = tmp_path / "account.sqlite3"
    row = item(11, 1)
    with UserDataDao(path, account_id="fixture") as dao:
        before = dao.import_inventory_snapshot(snapshot(1, [row]))
        saved = dao.import_inventory_snapshot(snapshot(2, [dict(row, discarded=True)]))

    calls = []

    def wait_for_snapshot(*, after_snapshot_id, timeout):
        calls.append(after_snapshot_id)
        raise TimeoutError("notification not published yet")

    service = WarehouseStateManagementService(path, SimpleNamespace(wait_for_snapshot=wait_for_snapshot))
    changes = ({"equipment": {"slot": 1, "serial": 11}, "target_state": "discarded"},)

    assert service._wait_for_confirmation(before, changes, timeout=1, progress_callback=None) == (saved, True, None)
    assert calls == [before]
    assert service._wait_for_confirmation(before, changes, timeout=0, progress_callback=None) == (saved, True, None)
    assert calls == [before]


def test_saved_snapshot_does_not_confirm_mismatches_or_visual_data(tmp_path):
    from src.services.inventory.management.warehouse_state_management import WarehouseStateManagementService
    from src.storage.sqlite.user_data_dao import UserDataDao
    from tests.storage.test_user_data_inventory_dao import item, snapshot

    path = tmp_path / "account.sqlite3"
    with UserDataDao(path, account_id="fixture") as dao:
        row = item(11, 1)
        before = dao.import_inventory_snapshot(snapshot(1, [row]))
        saved = dao.import_inventory_snapshot(snapshot(2, [row]))

    service = WarehouseStateManagementService(path, SimpleNamespace())
    changes = ({"equipment": {"slot": 1, "serial": 11}, "target_state": "discarded"},)
    latest, verified, detail = service._wait_for_confirmation(before, changes, timeout=0, progress_callback=None)
    assert latest == saved and not verified
    assert "1 件状态尚未确认" in detail

    with UserDataDao(path) as dao:
        dao.import_inventory_snapshot(snapshot(3, [dict(row, discarded=True)]), source="vision")
    latest, verified, detail = service._wait_for_confirmation(saved, changes, timeout=0, progress_callback=None)
    assert latest is None and not verified
    assert "未在限定时间" in detail and "nte-core" not in detail


def test_notified_snapshot_must_still_be_current_and_complete():
    from src.services.inventory.management.warehouse_state_management import WarehouseStateManagementService

    changes = ({"equipment": {"slot": 1, "serial": 11}, "target_state": "discarded"},)
    for current, source, complete, count in (
        (3, "nte_core", True, 1), (2, "visual", True, 1),
        (2, "nte_core", False, 1), (2, "nte_core", True, 2),
    ):
        dao = SimpleNamespace(
            current_inventory_snapshot_id=lambda: current,
            read_consistent_state=nullcontext,
            inventory_snapshot_summary=lambda _: {
                "source": source, "complete": complete, "declared_item_count": count,
                "stored_item_count": count,
            },
            list_inventory_items=lambda n: [{"uid_slot": 1, "uid_serial": 11, "discarded": n == 2}],
        )

        def wait_for_snapshot(*, after_snapshot_id, timeout):
            if after_snapshot_id == 1:
                return SimpleNamespace(last_snapshot_id=2)
            raise TimeoutError

        service = WarehouseStateManagementService(
            "fixture", SimpleNamespace(wait_for_snapshot=wait_for_snapshot), dao_factory=lambda _: nullcontext(dao),
        )
        latest, verified, _ = service._wait_for_confirmation(1, changes, timeout=1, progress_callback=None)
        assert not verified and latest != 2


def test_late_confirmation_rejects_incomplete_or_superseded_snapshots():
    from src.services.inventory.management.warehouse_state_management import WarehouseStateManagementService

    changes = ({"equipment": {"slot": 1, "serial": 11}, "target_state": "discarded"},)
    for complete, declared, stored, current in (
        (False, 1, 1, 2), (True, 2, 1, 2), (True, 2, 2, 2), (True, 1, 1, 3),
    ):
        reads = iter((2, current))
        dao = SimpleNamespace(
            current_inventory_snapshot_id=lambda: next(reads),
            read_consistent_state=nullcontext,
            inventory_snapshot_summary=lambda _: {
                "source": "nte_core", "complete": complete, "declared_item_count": declared,
                "stored_item_count": stored,
            },
            list_inventory_items=lambda _: [{"uid_slot": 1, "uid_serial": 11, "discarded": True}],
        )
        service = WarehouseStateManagementService("fixture", SimpleNamespace(), dao_factory=lambda _: nullcontext(dao))
        latest, verified, _ = service._wait_for_confirmation(1, changes, timeout=0, progress_callback=None)
        assert latest is None and not verified


if __name__ == "__main__":
    unittest.main()
