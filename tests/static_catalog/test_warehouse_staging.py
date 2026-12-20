# 验证仓库应用暂存的 Windows 路径兼容、数据校验和失败清理。
from concurrent.futures import CancelledError
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.domain.equipment.eligibility.management_settings import MatchingScope
from src.integrations.static_catalog import warehouse_staging as module
from src.integrations.static_catalog.static_catalog_release import (
    StaticCatalogReleaseError, StaticCatalogReleaseReader,
)
from src.services.inventory.management.management_settings import ManagementSettingsService
from src.services.inventory.recommendation.warehouse_auto_quality import read_warehouse_quality
from src.services.inventory.recommendation.warehouse_quality_assessment import generate_first_rules
from src.services.inventory.recommendation.warehouse_recommendation_preview import build_preview
from src.storage.sqlite.static_game_data_dao import StaticGameDataDao
from src.storage.sqlite.user_data_dao import UserDataDao
from tests.characters.official.test_static_read_unit import release_fixture
from tests.storage.test_user_data_inventory_dao import item, snapshot, stat

ROOT = Path(__file__).resolve().parents[2]
NTE_TEST_TIER = "core"


def incompatible_path(monkeypatch, unsupported):
    resolve = Path.resolve

    def checked(self, strict=False):
        if strict and self.is_relative_to(unsupported):
            raise OSError(22, "synthetic Windows final path failure", str(self), 1)
        return resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", checked)


@pytest.fixture
def release(tmp_path):
    static = release_fixture(tmp_path / "source")
    stats = tmp_path / "stats.json"
    stats.write_bytes(b"{}")
    return static, stats


def test_incompatible_app_cache_uses_only_verified_local_candidate(tmp_path, monkeypatch, release):
    primary, secondary = tmp_path / "primary", tmp_path / "secondary"
    incompatible_path(monkeypatch, primary)
    logged = Mock()
    monkeypatch.setattr(module, "log_event", logged)
    staging = module.WarehouseStaging((("app_data", primary), ("local_appdata", secondary)))
    with staging.freeze(*release, cancel_check=lambda: False) as workspace:
        assert workspace.root.parent == secondary
        assert StaticCatalogReleaseReader().freeze(workspace.static).dataset_id == "same-fixture"
        assert workspace.stats.read_bytes() == b"{}"
    assert not list(primary.iterdir()) and not list(secondary.iterdir())
    fields = logged.call_args.kwargs
    assert (fields["stage"], fields["candidate"], fields["winerror"]) == ("prepare", "app_data", 1)
    assert str(primary) not in repr(logged.call_args)


def test_exhausted_candidates_fail_before_static_copy_and_remove_probe(tmp_path, monkeypatch, release):
    primary = tmp_path / "primary"
    incompatible_path(monkeypatch, primary)
    copy = Mock()
    monkeypatch.setattr(module, "_copy_release", copy)
    staging = module.WarehouseStaging((("app_data", primary),))
    with pytest.raises(module.WarehouseStagingError) as caught:
        with staging.freeze(*release, cancel_check=lambda: False):
            pytest.fail("unverified workspace entered")
    assert caught.value.code == "workspace_unavailable"
    assert caught.value.__cause__.winerror == 1
    assert not list(primary.iterdir())
    copy.assert_not_called()


def test_reparse_candidate_is_rejected_before_writing_any_files(tmp_path, release):
    primary, secondary = tmp_path / "primary", tmp_path / "secondary"
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    made = subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(primary), str(unrelated)],
                          capture_output=True)
    assert made.returncode == 0
    try:
        staging = module.WarehouseStaging((("app_data", primary / "nested"), ("local_appdata", secondary)))
        with staging.freeze(*release, cancel_check=lambda: False) as workspace:
            assert workspace.root.parent == secondary
        assert not list(unrelated.iterdir()) and not list(secondary.iterdir())
    finally:
        os.rmdir(primary)


@pytest.mark.parametrize("member", ["manifest.json", "game_static.sqlite3"])
def test_real_sharing_conflict_is_not_used_as_location_fallback(tmp_path, release, member):
    static, _stats = release
    primary, secondary = tmp_path / "primary", tmp_path / "secondary"
    staging = module.WarehouseStaging((("app_data", primary), ("local_appdata", secondary)))
    with static.with_name(member).open("r+b"), pytest.raises(module.WarehouseStagingError) as caught:
        with staging.freeze(*release, cancel_check=lambda: False):
            pytest.fail("source writer accepted")
    assert caught.value.code == "static_sharing"
    assert caught.value.__cause__.winerror == 32
    assert not list(primary.iterdir()) and not secondary.exists()


@pytest.mark.parametrize("member, code", [
    ("static", "release_bytes_mismatch"), ("manifest", "release_changed"),
])
def test_changed_copy_keeps_formal_error_and_discards_only_its_workspace(tmp_path, release, monkeypatch,
                                                                    member, code):
    primary = tmp_path / "primary"
    staging = module.WarehouseStaging((("app_data", primary),))
    sibling = primary / "unowned-dir"
    sibling.mkdir(parents=True)
    sentinel = sibling / "keep.txt"
    sentinel.write_bytes(b"fixture")
    copy = module._copy_release

    def changed(*args):
        identity = copy(*args)
        target = getattr(args[1], member)
        with target.open("ab") as stream:
            stream.write(b"modified")
        return identity

    monkeypatch.setattr(module, "_copy_release", changed)
    with pytest.raises(StaticCatalogReleaseError) as caught:
        with staging.freeze(*release, cancel_check=lambda: False) as workspace:
            StaticCatalogReleaseReader().freeze(workspace.static)
    assert caught.value.code == code
    assert list(primary.iterdir()) == [sibling] and sentinel.read_bytes() == b"fixture"


def test_cancellation_during_copy_releases_both_source_pins_and_removes_partial_files(tmp_path, release,
                                                                                       monkeypatch):
    primary = tmp_path / "primary"
    staging = module.WarehouseStaging((("app_data", primary),))
    cancelled = False
    original_copy = module.WindowsStaticFilePin.copy_to

    def cancel_after_create(pin, target, checkpoint):
        nonlocal cancelled
        if target.name.endswith(".sqlite3"):
            target.write_bytes(b"partial")
            cancelled = True
            checkpoint()
        return original_copy(pin, target, checkpoint)

    monkeypatch.setattr(module.WindowsStaticFilePin, "copy_to", cancel_after_create)
    with pytest.raises(CancelledError):
        with staging.freeze(*release, cancel_check=lambda: cancelled):
            pytest.fail("cancelled workspace delivered")
    assert not list(primary.iterdir())
    with release[0].open("r+b"), release[0].with_name("manifest.json").open("r+b"):
        pass


def test_warm_probe_is_reused_but_active_workspaces_are_isolated(tmp_path, release, monkeypatch):
    primary = tmp_path / "primary"
    staging = module.WarehouseStaging((("app_data", primary),))
    open_pin = Mock(wraps=module.WindowsStaticFilePin)
    monkeypatch.setattr(module, "WindowsStaticFilePin", open_pin)
    with staging.freeze(*release, cancel_check=lambda: False) as first:
        with staging.freeze(*release, cancel_check=lambda: False) as second:
            assert first.root != second.root
            assert first.static.read_bytes() == second.static.read_bytes()
            # Python 的 CRT 文件打开把原始共享冲突映射为 PermissionError。
            with pytest.raises(PermissionError):
                second.static.open("r+b")
        assert first.static.is_file() and not second.root.exists()
    assert [call.args[0].name for call in open_pin.call_args_list].count(".probe") == 1
    assert not list(primary.iterdir())


def test_direct_relative_config_still_uses_application_cache(tmp_path, release, monkeypatch):
    monkeypatch.chdir(tmp_path)
    owner = module.warehouse_staging(Path("config"), None)
    with owner.freeze(*release, cancel_check=lambda: False) as workspace:
        assert workspace.root.parent == tmp_path / "cache/warehouse-staging"
    assert not workspace.root.exists()


@pytest.fixture
def actual_inputs(tmp_path):
    config_dir = tmp_path / "app" / "config"
    config_dir.mkdir(parents=True)
    shutil.copyfile(ROOT / "config/stats.json", config_dir / "stats.json")
    source = ROOT / "data/game_static.sqlite3"
    database = tmp_path / "accounts" / "fixture.sqlite3"
    database.parent.mkdir()
    with StaticGameDataDao(source, reuse_connection=False) as dao:
        geometry = dao.get_equipment_item(item(1, 1)["item_id"])["geometry_id"]
    row = {**item(13, 23), "geometry": geometry,
           "main_stats": [stat("AtkUp", .1, True), stat("HPMaxUp", .1, True)]}
    with UserDataDao(database, account_id="warehouse-fixture") as dao:
        snapshot_id = dao.import_inventory_snapshot(snapshot(1, [row]))
    config, matching = ManagementSettingsService(database, scope=MatchingScope.WAREHOUSE).load()
    return snapshot_id, dict(database=database, static_database=source, config_dir=config_dir, config=config,
                             matching=matching, check_context=lambda: None, cancel_check=lambda: False)


@pytest.mark.parametrize("action", ["score", "preview", "first_grade"])
def test_real_flows_ignore_incompatible_system_temp_without_touching_account_or_environment(
    tmp_path, monkeypatch, actual_inputs, action,
):
    snapshot_id, inputs = actual_inputs
    database = inputs["database"]
    owner = module.WarehouseStaging.for_application(tmp_path / "app", None)
    candidate = tmp_path / "app/cache/warehouse-staging"
    with UserDataDao.read_only(database) as dao:
        before = tuple(dao._db().iterdump())

    def run():
        if action == "score":
            request = SimpleNamespace(database_path=database, scoring_database_path=inputs["static_database"],
                                      config_dir=inputs["config_dir"])
            result = read_warehouse_quality(request, snapshot_id, lambda: False, staging=owner)
            return tuple(result[k] for k in ("score", "snapshot_id", "core_count", "drive_count"))
        if action == "preview":
            result, guard = build_preview(**inputs, asset_root=ROOT / "data/role_catalog/game_ui", staging=owner)
            guard.require_current()
            assert result["snapshot_id"] == snapshot_id and len(result["rows"]) == 1
            return result
        result = generate_first_rules(**inputs, staging=owner)
        assert result["options"]["initial_grade_advice"]["snapshot_id"] == snapshot_id
        return result["rules"], result["options"]["last_drive_grade"]

    expected = run()
    imdisk = tmp_path / "simulated_imdisk"
    imdisk.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(imdisk))
    for key in ("TEMP", "TMP"):
        monkeypatch.setenv(key, str(imdisk))
    incompatible_path(monkeypatch, imdisk)
    with pytest.raises(OSError) as probe:
        imdisk.resolve(strict=True)
    assert probe.value.winerror == 1
    assert run() == expected
    assert all(os.environ[key] == str(imdisk) for key in ("TEMP", "TMP"))
    assert not list(imdisk.iterdir()) and not list(candidate.iterdir())
    with UserDataDao.read_only(database) as dao:
        assert tuple(dao._db().iterdump()) == before


@pytest.mark.parametrize("member", ["manifest.json", "game_static.sqlite3"])
def test_source_retry_releases_pair_before_wait_and_copies_once(tmp_path, release, monkeypatch, member):
    source, _ = release
    owner = module.WarehouseStaging.for_application(tmp_path, None)
    check = Mock()
    waits = []
    with source.with_name(member).open("r+b") as writer:
        def release_conflict(delay, checkpoint):
            checkpoint()
            waits.append(delay)
            writer.close()
            # 等待前须已释放另一份源文件，且尚未向副本写入。
            with source.open("r+b"), source.with_name("manifest.json").open("r+b"):
                assert not list((tmp_path / "cache").glob("warehouse-staging/task-*/data/*"))

        monkeypatch.setattr(module, "_wait_for_source", release_conflict)
        with owner.freeze(*release, cancel_check=lambda: False, check_context=check) as workspace:
            assert StaticCatalogReleaseReader().freeze(workspace.static).dataset_id == "same-fixture"
    assert waits == [0.05]
    check.assert_called_once_with()
    assert not workspace.root.exists()


def test_cancel_during_source_wait_aborts_before_retry(tmp_path, release, monkeypatch):
    owner = module.WarehouseStaging.for_application(tmp_path, None)
    cancelled = False

    def stop(_seconds):
        nonlocal cancelled
        cancelled = True

    monkeypatch.setattr(module, "sleep", stop)
    with release[0].open("r+b"), pytest.raises(CancelledError):
        with owner.freeze(*release, cancel_check=lambda: cancelled):
            pytest.fail("cancelled workspace delivered")
    assert not list((tmp_path / "cache/warehouse-staging").iterdir())


def test_source_retry_stops_on_stale_context(tmp_path, release, monkeypatch):
    owner = module.WarehouseStaging.for_application(tmp_path, None)
    monkeypatch.setattr(module, "_wait_for_source", Mock())
    check = Mock(side_effect=CancelledError)
    with release[0].open("r+b"), pytest.raises(CancelledError):
        with owner.freeze(*release, cancel_check=lambda: False, check_context=check):
            pytest.fail("stale context accepted")
    check.assert_called_once_with()


def test_cleanup_failure_still_blocks_delivery(tmp_path, release):
    owner = module.WarehouseStaging.for_application(tmp_path, None)
    with pytest.raises(module.WarehouseStagingError) as caught:
        with owner.freeze(*release, cancel_check=lambda: False) as workspace:
            sentinel = workspace.root / "unowned"
            sentinel.write_bytes(b"keep")
    assert caught.value.code == "workspace_cleanup"
    assert sentinel.read_bytes() == b"keep"


@pytest.mark.parametrize("action", ["selected", "smart_variant", "variants", "cancel", "error"])
def test_non_temp_cache_releases_role_readers(tmp_path, actual_inputs, monkeypatch, action):
    from copy import deepcopy
    from src.storage.sqlite import static_game_data_dao as storage

    snap, inputs = actual_inputs
    owner = module.WarehouseStaging.for_application(tmp_path, None)
    cache = tmp_path / "cache/warehouse-staging"
    # pytest 临时路径默认禁用共享连接；模拟真实固定盘缓存，避免掩盖任务句柄滞留。
    original = storage._is_temp_path
    monkeypatch.setattr(storage, "_is_temp_path", lambda p: False if cache in p.parents else original(p))
    service = ManagementSettingsService(inputs["database"], scope=MatchingScope.WAREHOUSE)
    config, matching = service.load()
    variant = {"version": 1, "extra_suits": {"1046": ["Suit6"]}}
    draft = deepcopy(config)
    draft["skip_scoring"] = False
    draft["lock"].update(enabled=True, role_scope="selected", selected_character_ids=[1003])
    if action == "smart_variant":
        from src.domain.equipment.warehouse.intelligent_rules import merge_generated
        from src.services.inventory.recommendation.warehouse_rule_generation import generate_warehouse_rules

        # 跳过前序评分，让智能试算独立解析变体，防止前序评分掩盖第二次读取。
        generated = generate_warehouse_rules(inputs["static_database"], [], grade_choice="SSS")
        draft["skip_scoring"] = True
        draft["preserve_rules"] = merge_generated([], generated["rules"])
        draft["recommendation"] = generated["options"]
    service.save(draft, variant, expected_config=config, expected_matching=matching)
    inputs["config"], inputs["matching"] = service.load()
    if action in ("selected", "smart_variant"):
        result, guard = build_preview(**inputs, asset_root=ROOT / "data/role_catalog/game_ui", staging=owner)
        guard.require_current()
        assert result["snapshot_id"] == snap and len(result["rows"]) == 1
        if action == "smart_variant":
            assert result["role_count"] > 0 and not result["missing_character_ids"]
    else:
        # 已保存 1046 与当前 1051 是同一逻辑角色；走真实后台评分而非直接调用 DAO。
        request = SimpleNamespace(database_path=inputs["database"], scoring_database_path=inputs["static_database"],
                                  config_dir=inputs["config_dir"])
        if action == "variants":
            assert read_warehouse_quality(request, snap, lambda: False, staging=owner)["snapshot_id"] == snap
        else:
            from src.services.inventory.recommendation import warehouse_quality_assessment as assessment
            resolve = assessment.build_equipment_match_context
            error = CancelledError() if action == "cancel" else ValueError("consumer")

            def stop_after_matching(*args, **kwargs):
                resolve(*args, **kwargs)
                raise error

            monkeypatch.setattr(assessment, "build_equipment_match_context", stop_after_matching)
            with pytest.raises(type(error)) as caught:
                read_warehouse_quality(request, snap, lambda: False, staging=owner)
            assert caught.value is error
    assert not list(cache.iterdir())
