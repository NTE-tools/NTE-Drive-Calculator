# 对照补丁原始键及前端显示行为，验证回退、图像文本和扫描失败边界。
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import ImageDraw

from src.domain.localization.catalog import make_catalog
from src.domain.sharing.practice_share import PracticeEntry, PracticeSharePanel, PracticeValue
from src.features.battle_report.capture.summary_clock import summary_clock_label
from src.features.battle_report.timeline.layout import format_analysis_evidence
from src.features.scanning.vision import incremental_workflow as scan
from src.integrations.preferences.locale_files import bundled_text_catalog, enum_text
from src.integrations.sharing.loadout_share_image import render_loadout_share_png, share_text_translation
from src.integrations.sharing.practice_share_image import render_practice_share_png
from tests.equipment.test_loadout_share_panel import sample_panel
from tools.quality.locale_diff import compare, main


def payload(locale, messages):
    return dict(format_version=1, catalog_id="nte-ui", locale=locale, display_name="Fixture", messages=messages)


def test_diff_compares_raw_patch_not_fallback_and_lists_all_changes():
    old = payload("zh-CN", {"a.b": "旧", "a.c": "保留 {value}", "a.d": "删除"})
    new = payload("zh-CN", {"a.b": "新", "a.c": "保留 {value}", "a.e": "新增"})
    patch = payload("en-US", {"a.b": "Original", "a.c": "Keep {amount}", "a.d": "Removed"})
    assert compare(new, old, patch) == {
        "added": {"a.e": "新增"}, "removed": {"a.d": "删除"},
        "changed": {"a.b": {"before": "旧", "after": "新"}},
        "missing": {"a.e": "新增"}, "obsolete": {"a.d": "Removed"},
        "parameter_mismatch": {"a.c": {"expected": ["value"], "actual": ["amount"]}},
    }


def test_diff_cli_read_only_strict_and_invalid(tmp_path, capsys):
    base, patch = tmp_path / "base.json", tmp_path / "patch.json"
    base.write_text(json.dumps(payload("zh-CN", {"a.b": "确定"})), encoding="utf8")
    patch.write_text(json.dumps(payload("en-US", {})), encoding="utf8")
    args = ["--base", str(base), str(patch), "--json"]
    original = patch.read_bytes()
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)[str(patch)]["missing"] == {"a.b": "确定"}
    assert main(args + ["--strict"]) == 1
    assert patch.read_bytes() == original
    patch.write_text('{"locale":"en-US","locale":"en-US"}', encoding="utf8")
    assert main(args) == 2
    assert "duplicate_key" in capsys.readouterr().err
    patch.write_text(json.dumps(payload("en-US", {"a.b": "OK {extra}"})), encoding="utf8")
    assert main(args) == 2


def localized(values):
    base = bundled_text_catalog()
    translations = {k: values[v] for k, v in base.messages.items() if v in values}
    return make_catalog(payload("en-US", translations), base=base)


def test_clock_and_analysis_translate_without_changing_source():
    catalog = localized({"有效时间": "Active", "计时未知": "Unknown", "未取得时停": "No stops",
                         "完整轴": "Full", "正式逐击证据": "Hits", "采集到时停 {count} 段": "{count} stops"})
    assert summary_clock_label("subtract_time_stop", text_catalog=catalog) == "Active"
    assert summary_clock_label("other", text_catalog=catalog) == "Unknown"
    analysis = SimpleNamespace(capability_level="hit_axis", axis_complete=True, time_stop_intervals=((1, 10),))
    assert format_analysis_evidence(analysis, text_catalog=catalog) == "Hits · Full · No stops"
    analysis.time_stop_source_kind = "nte_core"
    assert format_analysis_evidence(analysis, text_catalog=catalog) == "Hits · Full · 1 stops"
    assert format_analysis_evidence(analysis) == "正式逐击证据 · 完整轴 · 采集到时停 1 段"
    assert analysis.time_stop_intervals == ((1, 10),)


def test_capture_translates_guidance_not_log_or_external_error(monkeypatch):
    guidance = "自动采集结果缺少本批扫描标记，请重新采集。"
    catalog = localized({"截图扫描": "Capture", guidance: "Retry"})
    owner, worker = Mock(), Mock(mode="auto", capture_template=None)
    owner._scan_worker = worker
    worker.is_cancelled.return_value = False
    monkeypatch.setattr(scan, "scanning_dependencies_are_current", lambda *_: True)
    record, display = Mock(), Mock()
    monkeypatch.setattr(scan, "scan_event", record)
    monkeypatch.setattr(scan, "show_input_unavailable", display)
    scan.finish_incremental_capture(owner, 1, worker, object(), text_catalog=catalog)
    display.assert_called_once_with(owner, "Capture", "Retry")
    assert record.call_args.kwargs["error"] == guidance
    owner._start_vision_processing.assert_not_called()
    scan.fail_incremental_capture(owner, guidance, text_catalog=catalog)
    display.assert_called_with(owner, "Capture", guidance)


def test_share_png_uses_catalog_preserves_names_and_restores_context(monkeypatch):
    catalog = localized({"角色属性": "Stats", "词条属性": "Affixes", "面板练度统计": "Growth",
                         "{stage}阶": "R{stage}", "{score}分": "{score}pt", "· {active_set_count}件": "x{active_set_count}"})
    drawn = []
    original = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        drawn.append(text)
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    panel = replace(sample_panel(1), role_name="角色属性", fork_refinement=3)
    entry = PracticeEntry(1, "角色属性", fork_name="Example", fork_refinement=PracticeValue("2"), active_set_count=4)
    with share_text_translation(lambda s: enum_text(catalog, s), catalog=catalog):
        assert render_loadout_share_png(panel).startswith(b"\x89PNG")
        assert {"Stats", "角色属性", "Affixes", "R3", "30.0pt"} <= set(drawn)
        drawn.clear()
        assert render_practice_share_png(PracticeSharePanel((entry,))).startswith(b"\x89PNG")
        assert {"Growth", "角色属性", "R2", "x4"} <= set(drawn)
    drawn.clear()
    render_loadout_share_png(panel)
    assert "Stats" not in drawn and "3阶" in drawn and panel.score == 246.8
