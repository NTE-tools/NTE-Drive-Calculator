# 验证普通方案保存持有静态发行 pin，最终提交不会切换冻结来源。
import hashlib
import os

import pytest

from src.integrations.static_catalog.static_catalog_release import StaticCatalogReleaseReader
from src.services.allocation.inputs.locks import build_allocation_lock_snapshot
from src.services.allocation.results import plan_save
from src.storage.sqlite.user_data_dao import UserDataDao
from tests.allocation.release_freeze_inputs import PublicReleaseInputs

NTE_TEST_TIER = "core"


def rows(database):
    with UserDataDao(database) as dao:
        return dao.list_loadout_plans(), dao.list_visible_loadout_slots()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ReleaseScenario(PublicReleaseInputs):
    def __init__(self, root):
        super().__init__(root)
        self.b = self.other
        self.release_a = StaticCatalogReleaseReader().freeze(self.static)
        self.release_b = StaticCatalogReleaseReader().freeze(self.b)
        self.bytes_a, self.bytes_b = self.static.read_bytes(), self.b.read_bytes()
        self.manifest_b = self.b.with_name("manifest.json").read_bytes()
        self.swaps = []

    def swap(self, *, manifest=True):
        stat = self.static.stat()
        # actor只替换同一当前来源的真实字节；不改Preview、reader结果或权限判定。
        staging = self.static.with_name(".next-static.tmp")
        staging.write_bytes(self.bytes_b)
        os.replace(staging, self.static)
        os.utime(self.static, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        assert (self.static.stat().st_size, self.static.stat().st_mtime_ns) == (stat.st_size, stat.st_mtime_ns)
        assert digest(self.static) == digest(self.b)
        if manifest:
            self.static.with_name("manifest.json").write_bytes(self.manifest_b)

    def attempt_swap_under_pin(self):
        try:
            self.swap()
        except PermissionError:
            self.swaps.append("blocked_by_real_pin")
            assert digest(self.static) == hashlib.sha256(self.bytes_a).hexdigest()
        else:
            self.swaps.append("replaced")

    def attempt_manifest_change_under_pin(self):
        manifest = self.static.with_name("manifest.json")
        original = manifest.read_bytes()
        try:
            manifest.write_bytes(self.manifest_b)
        except PermissionError:
            # 保存期提交单元同时 pin 住发行清单；替换企图失败，清单保持 A。
            self.swaps.append("manifest_blocked_by_real_pin")
            assert manifest.read_bytes() == original
        else:
            self.swaps.append("manifest_replaced")


@pytest.mark.parametrize("changed", [False, True])
def test_classic_save_uses_same_release_and_final_commit_recheck(tmp_path, changed):
    s = ReleaseScenario(tmp_path)
    with UserDataDao(s.database) as user:
        locks = build_allocation_lock_snapshot(user, inventory_snapshot_id=s.snapshot)
    drive = {"uid": "nte-module-21-200100", "shape_id": "H_2"}
    state = {"blueprint_layout": [["H_2", "H_2"]], "equipped_drives": [drive],
             "drive_blocks": [{**drive, "cells": [[1, 1], [1, 2]]}],
             "equipped_tape": {"uid": "nte-core-22-2001"}}
    row = {"role_name": "Byte-A-2001", "role_state": state,
           "character_id": 2001, "snapshot_id": s.snapshot, "name": "fixture",
           "score": 50, "slot_id": s.slots[2001], "payload": {}}
    stat = s.static.stat()
    before = rows(s.database)
    def progress(stage):
        if changed and stage[0].startswith("正在写入"):
            s.attempt_swap_under_pin()
            s.attempt_manifest_change_under_pin()
    kwargs = dict(database_path=s.database, static_database_path=s.static,
                  static_identity=(s.static, s.release_a.dataset_id, (stat.st_size, stat.st_mtime_ns)),
                  static_release=s.release_a, lock_snapshot=locks, rows=[row], checkpoint=lambda: None, progress=progress)
    if changed:
        # 写入阶段的替换被真实 pin 拒绝，最终提交复核仍看到同一 A 发行。
        assert plan_save.save_allocation_plans(**kwargs) == 1
        assert rows(s.database) != before
        assert s.swaps == ["blocked_by_real_pin", "manifest_blocked_by_real_pin"]
        assert digest(s.static) == s.release_a.sha256
    else:
        assert plan_save.save_allocation_plans(**kwargs) == 1
        assert rows(s.database) != before
