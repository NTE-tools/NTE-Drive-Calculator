# 通过采集 DTO 和同页历史切换验证明确输出、方向待定与局部范围的统计边界。
from types import SimpleNamespace

import pytest

from src.integrations.native_core.nte_core_battle import parse_battle_summary
from src.integrations.native_core.nte_core_protocol import NteCoreProtocolError
from src.services.battle_report.analysis.metrics import direction_breakdown, project_report_metrics


def summary(**parts):
    return parse_battle_summary(dict(total_hits=7, total_damage=235.0, duration_seconds=7,
        quality=dict({"outgoing_hits": 6, "unknown_direction_hits": 1, "outgoing_damage": 220.0,
                      "unknown_direction_damage": 15.0}, **parts)))


def test_unresolved_amount_is_visible_without_changing_total_or_claiming_a_character():
    value = summary()
    result = direction_breakdown(value)
    assert (result.outgoing, result.pending, result.pending_hits) == (220, 15, 1)
    assert result.reconciled and result.whole
    assert value.total_hits == 7 and value.total_damage == 235
    assert not direction_breakdown(summary(unknown_direction_damage=17)).reconciled
    assert not direction_breakdown(summary(unknown_direction_damage=None)).reconciled
    assert direction_breakdown(summary(unknown_direction_damage=0, unknown_direction_hits=0)) is None
    with pytest.raises(NteCoreProtocolError):
        summary(unknown_direction_damage=True)


def test_range_never_borrows_pending_from_whole_or_mixes_damage_taken():
    analysis = SimpleNamespace(battle_start_us=0, battle_end_us=7000000, range_start_us=0,
        range_end_us=5000000, axis_complete=True, effective_damage=67.0, timeline_damage_correction_total=0,
        hits=(SimpleNamespace(direction="incoming", damage=80), SimpleNamespace(direction="outgoing", damage=67)))
    assert direction_breakdown(summary(), analysis) is None
    analysis.hits += (SimpleNamespace(direction="other", damage=4, sequence=12),
                      SimpleNamespace(direction="other", damage=3, sequence=12))
    report = direction_breakdown(summary(), analysis)
    assert (report.whole, report.pending, report.pending_hits) == (False, 7, 1)
    assert project_report_metrics(summary(), analysis).damage == 67
    analysis.range_end_us = analysis.battle_end_us
    analysis.discarded_attempt_intervals = ((100, 200),)
    assert not direction_breakdown(summary(), analysis).whole
    analysis.discarded_attempt_intervals = ()
    assert direction_breakdown(summary(), analysis).pending == 15


@pytest.fixture
def page():
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    from src.features.battle_report.page import BattleReportPage

    qapp = QApplication.instance() or QApplication([])
    page = BattleReportPage(game_ui_asset_root=None)
    try:
        yield page
    finally:
        page.close()
        page.deleteLater()
        QCoreApplication.sendPostedEvents(page, QEvent.Type.DeferredDelete)
        qapp.processEvents()


def test_summary_page_clears_old_pending_when_report_changes(page):
    from src.domain.battle_report.capture.state import BattleCaptureState

    page.update_state(BattleCaptureState("history", "", False, battle_record_id=1, summary=summary()))
    assert not page.direction_note.isHidden()
    assert "220" in page.direction_note.text() and "15" in page.direction_note.text()
    assert page.metric_labels["damage"].text() == "235"
    page.clear_summary()
    assert page.direction_note.isHidden()
    page.update_state(BattleCaptureState("history", "", False, battle_record_id=2, summary=summary()))
    page.update_state(BattleCaptureState("history", "", False, battle_record_id=3,
        summary=summary(unknown_direction_hits=0, unknown_direction_damage=0)))
    assert page.direction_note.isHidden()


def test_capture_capacity_explains_row_and_drop_warnings_without_stopping(page):
    from src.domain.battle_report.capture.state import BattleCaptureState

    stopped = []
    page.stop_requested.connect(lambda: stopped.append(1))
    state = dict(used_bytes=3 << 20, limit_bytes=128 << 20, hit_rows=11, hit_limit=1000,
                 buff_rows=2, buff_limit=1000, context_rows=1, context_limit=1000, warning=False)
    page.update_state(BattleCaptureState("running", "", True, capacity=state))
    assert not page.capacity_note.isHidden()
    assert "3.0 / 128.0 MiB" in page.capacity_note.text()
    for used, reading in [(0, "0.0"), (3916, "<0.1"), (104858, "0.1")]:
        page.update_state(BattleCaptureState("running", "", True, capacity=dict(state, used_bytes=used)))
        assert reading + " / 128.0 MiB" in page.capacity_note.text()
    state.update(warning=True, buff_rows=910, dropped_contexts=1)
    page.update_state(BattleCaptureState("running", "", True, capacity=state))
    assert "Buff" in page.capacity_note.text() and "丢弃" in page.capacity_note.text()
    assert not stopped
    page.update_state(BattleCaptureState("stopped", "", False, capacity=state))
    assert page.capacity_note.isHidden()
    page.update_state(BattleCaptureState("running", "", True))
    assert page.capacity_note.isHidden()
