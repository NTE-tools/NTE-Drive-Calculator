# 验证正式配装差异中的新旧驱动能按同形状配对。
from src.features.allocation.results.plan_diff_pairing import pair_drive_diff_items
from src.services.allocation.results.slot_comparisons import refresh_legacy_slot_comparisons
from src.services.equipment.loadouts.weighted_loadout_comparison_service import freeze_role_loadout_comparisons
from tests.allocation.test_allocation_comparison_scoring import StaticDao, UserDao, item, scorer


def test_freezes_changed_slot_with_rich_old_and_new_rows():
    basis = scorer()
    frozen = freeze_role_loadout_comparisons(UserDao(), StaticDao(), 1003, basis)
    score = basis.score_inventory_item(item(quality="purple"))
    drive = {"uid": "nte-module-2-20", "quality": "Purple", "shape_id": "H_2", "area": 2,
             "sub_stats": {"攻击力": 12}, "role_scores": {"测试": score}}
    plans = {"测试": {"valid": True, "assigned_set_drives": [drive]}}
    diff = refresh_legacy_slot_comparisons({"测试": frozen}, plans)["测试"][0].diff
    assert diff["changed"]
    assert diff["removed"][0]["uid"] == "nte-module-1-10"
    assert diff["added"][0]["uid"] == "nte-module-2-20"
    assert diff["added"][0]["quality"] == "Purple"
    pairs, unmatched_old, unmatched_new = pair_drive_diff_items(diff["removed"], diff["added"])
    assert len(pairs) == 1 and not unmatched_old and not unmatched_new
    assert pairs[0][0]["shape_id"] == pairs[0][1]["shape_id"] == "H_2"
    assert pairs[0][0]["area"] == 2
