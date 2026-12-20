# 验证配装导航、同步通知与写回并发时的读取次数、重绘范围和失效边界。
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.features.inventory.equipment.display import display_view as view, master_detail_view as master
from src.ui.controllers.inventory_sync_controller import (
    InventorySyncNotification, InventorySyncState, _on_inventory_sync_state,
)
from src.ui.main_window.main_window_navigation_mixin import MainWindowNavigationMixin
from src.ui.main_window.navigation import nav_index_map, nav_item_by_key
from tests.equipment.test_display_read_lifecycle import app as app, make_host, until, dispose, game_result


@pytest.fixture
def page(app, tmp_path, monkeypatch):
    publish = view._publish_equipment_states
    host = make_host(tmp_path, monkeypatch)
    monkeypatch.setattr(view, "_publish_equipment_states", publish)
    host.detail = Mock()
    monkeypatch.setattr(master, "show_equipment_role_detail", host.detail)
    host.draw = Mock(wraps=view._queue_equipment_render)
    monkeypatch.setattr(view, "_queue_equipment_render", host.draw)
    host.warn = Mock()
    monkeypatch.setattr(view.QMessageBox, "warning", host.warn)
    host.read = Mock(side_effect=lambda *args, **kw: {"first": {"version": 1}})
    monkeypatch.setattr(view, "_load_sqlite_equipment_display_states", host.read)
    def game(path, **kw):
        result = game_result(path)
        result["states"]["first"]["_game_mode"] = True
        return result

    host.game_read = Mock(side_effect=game)
    monkeypatch.setattr(view, "_load_game_equipment_display_states", host.game_read)
    monkeypatch.setattr(view, "score_equipment_display_states", Mock())
    host._inventory_sync_service = object()
    host._inventory_sync_state_token = object()
    host.auto_sync_controller = Mock()
    host.stack = SimpleNamespace(currentIndex=lambda: nav_index_map()["equipment"])
    host._nav_key_for_index = lambda index: "equipment"
    host._go = lambda page: MainWindowNavigationMixin._refresh_navigation_item(host, nav_item_by_key(page))
    host.nav = MainWindowNavigationMixin._nav(host, "equip", "equipment")
    host.show()
    app.processEvents()
    try:
        yield host
    finally:
        dispose(app, host)


def notify(page, revision):
    _on_inventory_sync_state(page, InventorySyncNotification(
        "first", page.app_context.generation, page._inventory_sync_service, page._inventory_sync_state_token,
        InventorySyncState(character_sync_revision=revision)))


def settle(app, page):
    until(app, lambda: hasattr(page, "_equip_read_lane") and not page._equip_read_lane.is_running())


def test_repeat_navigation(page, app):
    for _ in range(5):
        page.nav.click()
    settle(app, page)
    print("METRICS nav reads/rebuilds", page.read.call_count, page.draw.call_count)
    assert page.read.call_count == page.draw.call_count == 1
    page.nav.click()
    settle(app, page)
    assert page.read.call_count == 2 and page.draw.call_count == 1


@pytest.mark.parametrize("mode", ["saved", "game"])
def test_batch_sync(page, app, mode):
    page._set_equipment_mode(mode) if mode == "game" else page._refresh_equip()
    settle(app, page)
    assert page.equip_content.isVisible() and not page.warn.called
    reader = page.read if mode == "saved" else page.game_read
    reader.reset_mock()
    page.draw.reset_mock()
    page.detail.reset_mock()
    button = page._equip_role_buttons["first"]
    notify(page, 1)
    notify(page, 2)
    preserved = page._equip_role_buttons.get("first") is button
    blocked = not page.equip_content.isEnabled() and not page.equip_import_all_btn.isEnabled()
    until(app, lambda: reader.called and not page._equip_read_lane.is_running())
    print("METRICS sync", mode, "reads/rebuilds/details/retained", reader.call_count,
          page.draw.call_count, page.detail.call_count, preserved)
    assert reader.call_count == 1 and not page.draw.called
    assert preserved and blocked and page.equip_content.isEnabled()
    assert page._equip_role_buttons["first"] is button
    assert page.detail.call_count == 1
    latest = page._game_loadout_states if mode == "game" else page._saved_equipment_states
    role = page.detail.call_args.args[2]
    assert role.get("_role_slot_states", [role])[0] is latest["first"]
    if mode == "game":
        assert reader.call_args.kwargs["saved_states"] is None


def test_write_supersedes_queued_sync(page, app):
    page._refresh_equip()
    settle(app, page)
    notify(page, 1)
    page.read.side_effect = lambda *a, **k: {"first": {"version": 2}}
    page.refresh_saved_equipment_after_mutation(restore_role_name="first")
    settle(app, page)
    assert page.read.call_count == 2
    assert page._saved_equipment_states["first"]["version"] == 2
    assert page.equip_content.isEnabled() and page._equip_saved_action_buttons[0].isEnabled()


def test_account_reset_discards_queued_sync(page, app, tmp_path):
    page._refresh_equip()
    settle(app, page)
    notify(page, 1)
    page.app_context.switch_account(replace(page.app_context.account, active_account_id="next",
                                            user_database_path=tmp_path / "next.sqlite3"))
    app.processEvents()
    assert page.read.call_count == 1 and not page._equip_role_buttons
    assert not page._saved_equipment_states and not page.equip_content.isEnabled()
    page._refresh_equip()
    settle(app, page)
    assert page.read.call_args.args[0] == tmp_path / "next.sqlite3"


def test_sync_failure_blocks_actions_until_retry(page, app):
    page._refresh_equip()
    settle(app, page)
    button = page._equip_role_buttons["first"]
    page.read.side_effect = RuntimeError("read interrupted")
    notify(page, 1)
    until(app, lambda: page.warn.called and not page._equip_read_lane.is_running())
    assert page._equip_role_buttons["first"] is button
    assert not page._saved_equipment_cache_valid and not page.equip_content.isEnabled()
    assert not any(b.isEnabled() for b in page._equip_saved_action_buttons)
    page.read.side_effect = lambda *a, **k: {"first": {"version": 3}}
    page.nav.click()
    settle(app, page)
    assert page.equip_content.isEnabled() and page._saved_equipment_states["first"]["version"] == 3


def test_changed_projection_and_duplicate_revision(page, app):
    page._refresh_equip()
    settle(app, page)
    page.read.side_effect = lambda *a, **k: {"first": {"version": 2}, "new": {}}
    notify(page, 1)
    until(app, lambda: page.read.call_count == 2 and not page._equip_read_lane.is_running())
    notify(page, 1)
    settle(app, page)
    assert page.read.call_count == 2 and page.draw.call_count == 2
    assert page._equip_selected_role_by_mode["saved"] == "first"
    assert page._equip_role_states["first"]["version"] == 2


@pytest.mark.parametrize("change", ["sync", "invalidate"])
def test_new_sync_during_read_is_not_merged_into_stale_result(page, app, change):
    page._refresh_equip()
    settle(app, page)
    ready, release = Event(), Event()

    def load(*a, **k):
        if not ready.is_set():
            ready.set()
            assert release.wait(5)
            return {"stale": {}}
        return {"latest": {}}

    page.read.side_effect = load
    try:
        notify(page, 1)
        until(app, ready.is_set)
        if change == "sync":
            notify(page, 2)
        else:
            page.invalidate_saved_equipment_cache()
    finally:
        release.set()
    until(app, lambda: page.read.call_count == 3 and not page._equip_read_lane.is_running())
    assert list(page._equip_role_states) == ["latest"] and page.draw.call_count == 2


def test_snapshot_change_while_navigating_requires_fresh_read(page, app):
    state = SimpleNamespace(last_snapshot_id=1)
    page._inventory_sync_service = SimpleNamespace(state=state)
    page.nav.click()
    state.last_snapshot_id = 2
    page.nav.click()
    settle(app, page)
    assert page.read.call_count == 2 and page.draw.call_count == 1


def test_mode_switch_does_not_replay_pending_sync(page, app):
    page._refresh_equip()
    settle(app, page)
    notify(page, 1)
    page._set_equipment_mode("game")
    settle(app, page)
    assert page.read.call_count == page.game_read.call_count == 1
    assert page._equip_rendered_mode == "game"
    assert page.game_read.call_args.kwargs["saved_states"] is None


def test_sync_does_not_enable_previously_disabled_action(page, app):
    page._refresh_equip()
    settle(app, page)
    action = page._equip_saved_action_buttons[0]
    action.setEnabled(False)
    notify(page, 1)
    until(app, lambda: page.read.call_count == 2 and not page._equip_read_lane.is_running())
    assert not action.isEnabled() and page._equip_saved_action_buttons[1].isEnabled()


def test_profile_sync_restores_selection_and_detail_scroll(page, app):
    page.read.side_effect = lambda *a, **k: {"first": {}, "second": {}}
    page.equip_content.setMinimumHeight(2200)
    page._refresh_equip()
    settle(app, page)
    page._equip_role_buttons["second"].click()
    app.processEvents()
    bar = page.equip_scroll.verticalScrollBar()
    bar.setValue(250)
    assert bar.value() == 250
    page.detail.side_effect = lambda *a, **kw: bar.setValue(0)
    notify(page, 1)
    until(app, lambda: page.read.call_count == 2 and not page._equip_read_lane.is_running()
          and bar.value() == 250)
    assert page._equip_selected_role_by_mode["saved"] == "second"
    assert page.detail.call_args.args[1] == "second"
