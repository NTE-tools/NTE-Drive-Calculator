# 验证紧急公告多版本匹配、无效响应和跨进程去重。
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from src.integrations.updates.notices import claim_once, decode_notice

NTE_TEST_TIER = "core"
V = "2.5.0"
B = "2.5.0.202612170114T"
UID = "1" * 32


def data(**overrides):
    item = dict(id=UID, audience="exact", versions=[V, B], title="demo", body="hello",
                starts_at=10, published_at=9, ends_at=20)
    item.update(overrides)
    return json.dumps({"notice": item}).encode()


@pytest.mark.parametrize("version,expected", [(V, True), (B, True), ("2.5.0.20261217T", False),
                                              ("2.5.1", False), ("2.5.0.T261217", False)])
def test_exact(version, expected):
    assert bool(decode_notice(data(), version, 10)) is expected


def test_scopes():
    for version in [V, B, "2.5.0.20261217T", "2.5.0.T261217"]:
        assert decode_notice(data(audience="all"), version, 10)
        for audience in ["stable", "beta"]:
            assert bool(decode_notice(data(audience=audience), version, 10)) == ((version == V) == (audience == "stable"))
    legacy = json.loads(data(version=V))
    del legacy["notice"]["versions"]
    assert decode_notice(json.dumps(legacy).encode(), V, 10)


def test_silent_rejection():
    for raw in [b"bad", b'{"notice":null}', b"x"*33000, data(id="bad"), data(body="<b>"),
                data(audience="unknown"), data(versions=[V, "*"]), data(body="a"*601)]:
        assert decode_notice(raw, V, 10) is None
    assert not decode_notice(data(), V, 9)
    assert not decode_notice(data(), V, 20)


def test_restart_upgrade_and_edit(tmp_path):
    assert claim_once(tmp_path, decode_notice(data(), V, 10)["id"])
    same_id = decode_notice(data(title="revised"), B, 12)["id"]
    cmd = ("import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
           "from src.integrations.updates.notices import claim_once;"
           "assert not claim_once(Path(sys.argv[2]),sys.argv[3])")
    subprocess.run([sys.executable, "-IB", "-c", cmd, str(Path(__file__).resolve().parents[2]),
                    str(tmp_path), same_id], check=True, timeout=15)
    assert claim_once(tmp_path, "2"*32)
    assert not claim_once(tmp_path, UID)


def test_parallel(tmp_path):
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(lambda _: claim_once(tmp_path, UID), range(2))) == 1


def test_invisible_notice_does_not_consume_id(tmp_path):
    assert not claim_once(tmp_path, UID, present=lambda: False)
    with pytest.raises(RuntimeError):
        claim_once(tmp_path, UID, present=lambda: (_ for _ in ()).throw(RuntimeError()))
    assert claim_once(tmp_path, UID, present=lambda: True)
    assert not claim_once(tmp_path, UID, present=lambda: pytest.fail("duplicate"))


def test_notice_network_retry_is_bounded():
    from PySide6.QtWidgets import QWidget
    from src.features.settings.updates.notice_overlay import NoticeController
    from tests.support.auto_sync_ui_fixture import application

    app = application()
    host = QWidget()
    controller = NoticeController(host)
    try:
        for interval in (15000, 60000, 180000, 900000, 900000):
            controller.retry()
            assert controller.timer.interval() == interval
    finally:
        controller.stop()
        host.deleteLater()
        app.processEvents()


def test_notice_real_overlay_is_visible_before_claim_commit(tmp_path):
    from PySide6.QtWidgets import QWidget
    from src.features.settings.updates.notice_overlay import NoticeOverlay
    from src.ui.common.text_catalog import resolve_text_catalog
    from tests.support.auto_sync_ui_fixture import application

    app = application()
    host = QWidget()
    host.text_catalog = resolve_text_catalog(None)
    host._open_project_homepage = host._show_group_chat_notice = lambda: None
    host.resize(950, 700)
    host.show()
    try:
        overlay = NoticeOverlay(host, decode_notice(data(audience="all"), V, 12))
        assert claim_once(tmp_path, UID, present=overlay.present)
        assert overlay.isVisible()
        overlay.dismiss()
        assert not claim_once(tmp_path, UID)
    finally:
        host.close()
        host.deleteLater()
        app.processEvents()
