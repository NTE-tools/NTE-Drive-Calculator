# 验证低风险抓包快照在游戏配装页面被明确拒绝并提示使用中风险数据同步，中风险原生快照不受影响。
from __future__ import annotations

from copy import deepcopy

import pytest

from src.features.inventory.equipment.display import display_view as view
from src.services.equipment.loadouts.game_loadout_projection_service import (
    GameLoadoutProjectionError,
    GameLoadoutProjectionService,
)
from src.storage.sqlite.user_data_dao import UserDataDao
from tests.equipment.test_display_read_lifecycle import app as app, dispose, make_host
from tests.equipment.test_loadout_import_management import StaticFixture
from tests.equipment.test_role_loadout_slots import inventory_snapshot

EXPECTED_MESSAGE = "游戏配装信息无法通过低风险抓包获得，请使用中风险数据同步。"


def _snapshot(*, native: bool, with_direct_id: bool = True) -> dict:
    event = inventory_snapshot()
    data = event["params"]
    uid = {"slot": 5, "serial": 33}
    item = data["items"][0]
    item.update(
        equipped=True,
        equipped_character_id=1003 if with_direct_id else None,
        equipped_character_uid=uid,
    )
    data.update(
        items=[item],
        item_count=1,
        characters=[{"uid": uid, "character_id": 1003}],
        character_count=1,
    )
    if native:
        data["native_snapshot"] = {"provider": "fixture"}
    return event


@pytest.mark.parametrize("with_direct_id", [True, False])
def test_low_risk_packet_snapshot_is_unsupported_with_expected_message(tmp_path, with_direct_id):
    event = _snapshot(native=False, with_direct_id=with_direct_id)
    with UserDataDao(tmp_path / "packet.sqlite3", account_id="owner", account_name="fixture") as dao:
        sid = dao.import_inventory_snapshot(event)
        result = GameLoadoutProjectionService(dao, StaticFixture()).project_current()
        assert result.snapshot_id == sid
        assert result.source == "nte_core"
        assert not result.supported
        assert result.roles == ()
        assert result.message == EXPECTED_MESSAGE


def test_native_snapshot_continues_to_project_and_import_and_rejects_switch_to_packet(tmp_path):
    native = _snapshot(native=True, with_direct_id=True)
    with UserDataDao(tmp_path / "native.sqlite3", account_id="owner", account_name="fixture") as dao:
        dao.import_inventory_snapshot(native)
        service = GameLoadoutProjectionService(dao, StaticFixture())
        projection = service.project_current()
        assert projection.supported
        assert projection.message == ""
        role, = projection.roles
        assert role.importable and role.character_id == 1003
        uid = native["params"]["items"][0]["uid"]
        scores = {f"nte-module-{uid['slot']}-{uid['serial']}": 20.0}
        plan_id = service.import_role(role, score=20.0, assignment_scores=scores)
        saved = dao.get_loadout_plan(plan_id)
        assert saved is not None

        # 后续同步切换为低风险抓包时，旧投影导入复核拒绝，且不改动已保存方案。
        packet = deepcopy(_snapshot(native=False, with_direct_id=True))
        packet["params"]["sequence"] += 1
        dao.import_inventory_snapshot(packet)
        after = service.project_current()
        assert not after.supported and after.message == EXPECTED_MESSAGE
        with pytest.raises(GameLoadoutProjectionError):
            service.import_role(role, score=20.0, assignment_scores=scores)
        assert dao.get_loadout_plan(plan_id) == saved


def test_display_view_shows_packet_unsupported_message_and_disables_actions(app, tmp_path, monkeypatch):
    host = make_host(tmp_path, monkeypatch)
    try:
        host._equipment_mode = "game"
        token = object()
        host._equip_load_token = token
        with UserDataDao(tmp_path / "view_packet.sqlite3", account_id="owner", account_name="fixture") as dao:
            dao.import_inventory_snapshot(_snapshot(native=False, with_direct_id=True))
            projection = GameLoadoutProjectionService(dao, StaticFixture()).project_current()
        view._on_game_equipment_display_loaded(
            host,
            token,
            {"projection": projection, "states": {}, "saved_states": {}},
        )
        assert host._game_loadout_message == EXPECTED_MESSAGE
        assert not host.equip_import_all_btn.isEnabled()
        assert not host.equip_practice_share_btn.isEnabled()
    finally:
        dispose(app, host)
