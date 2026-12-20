# 验证当前目录的开关回读、动作归属和未派发保护。
import pytest

from src.integrations.native_core.nte_core_protocol import NteCoreRpcError
from tests.plugins.test_control_catalog import Catalog, LIVE, METHOD, descriptor
from tests.plugins.test_plugins import make_service

CONSOLE = "combat.test_panel"
RECORD = "combat.test_sync"
SELECT = "user.test_pick"
PRESET = "user.test_profile"


def switches(tmp_path, probe=None):
    c = Catalog(tmp_path, probe)
    c.items = [
        descriptor(CONSOLE, group="replay", title="示例面板"),
        descriptor(RECORD, group="replay", title="同步提示"),
        descriptor(SELECT, title="列表选择", waiting="等待打开列表"),
        descriptor(PRESET, title="配置选项"),
    ]
    return c, {item["key"]: item for item in c.items}


def test_console_closed_in_game_is_not_reopened(tmp_path):
    c, actual = switches(tmp_path)
    c.open()
    c.change(True, CONSOLE)
    c.change(True, RECORD)
    c.service.observe(LIVE)
    assert c.service.status_for(CONSOLE) == "运行中"
    assert not c.session.close_if_idle()
    actual[CONSOLE]["value"] = False
    c.service.observe(LIVE)
    c.service.apply_current()
    assert not c.service.control_value(CONSOLE)
    assert not c.service.store.load().switch_payload()[CONSOLE]
    assert c.service.control_value(RECORD) and len(c.writes) == 2
    c.session.close()
    assert c.writes[-1]["key"] == RECORD and not c.writes[-1]["value"]


def test_pause_and_mode_downgrade(tmp_path):
    dps = [False]
    c, actual = switches(tmp_path, lambda: dps[0])
    c.open()
    c.change(True, SELECT)
    c.change(True, RECORD)
    c.items.remove(actual[RECORD])
    c.service.observe(LIVE)
    assert len(c.writes) == 1 and not c.service.can_update_control(RECORD)
    dps[0] = True
    c.service.observe(LIVE)
    with pytest.raises(PermissionError):
        c.change(True, PRESET)
    assert len(c.writes) == 1
    dps[0] = False
    actual[SELECT]["value"] = False
    c.service.observe(LIVE)
    assert len(c.writes) == 2
    c.policy.enabled = False
    c.service.apply_current()
    assert not actual[SELECT]["value"]
    assert not any(c.service.store.load().switch_payload().values())
    c.session.close()


def test_unknown_write_only_queries(tmp_path):
    c, actual = switches(tmp_path)
    c.open()

    def timeout(method, params=None, **kw):
        if method == METHOD and params:
            c.writes.append(params)
            raise TimeoutError
        return c.call(method, params, **kw)

    c.core.call = timeout
    c.change(True, PRESET)
    c.service.observe(LIVE)
    c.service.apply_current()
    assert len(c.writes) == 1 and c.service.status_for(PRESET) == "显示未确认"
    actual[PRESET].update(value=True, phase="waiting")
    c.service.apply_current()
    assert c.service.status_for(PRESET) == "等待可操作场景"
    c.session.close()


def test_declared_waiting_prompt_without_reissuing_enable(tmp_path):
    c, actual = switches(tmp_path)
    actual[SELECT]["phase"] = "waiting"
    c.open()
    c.change(True, SELECT)
    c.service.observe(LIVE)
    assert c.service.status_for(SELECT) == "等待打开列表"
    for phase, status in (("active", "运行中"), ("waiting", "等待打开列表"), ("fault", "显示未确认")):
        actual[SELECT]["phase"] = phase
        c.service.apply_current()
        assert c.service.status_for(SELECT) == status
    assert len(c.writes) == 1
    c.session.close()


@pytest.mark.parametrize("closed_while_waiting", [False, True])
def test_uid_startup_rechecks_after_explicit_non_dispatch_only(tmp_path, closed_while_waiting):
    service, session, core, _ = make_service(tmp_path)
    core.hello_result["capabilities"].append("native_user_visibility_v1")
    attempts = []
    active = False

    def call(method, params=None, **kwargs):
        nonlocal active
        assert method == "native.user.visibility"
        attempts.append(dict(params))
        if len(attempts) == 1:
            raise NteCoreRpcError({"code": -32000, "message": "Core error", "data": {
                "domain_code": "NATIVE_USER_VISIBILITY_NOT_DISPATCHED", "detail": "refresh_before_apply"}})
        if params:
            active = params["hide_uid"]
        return dict(anti_fade=True, hide_uid=active, applied=True, fade_state="applied",
                    uid_state="hidden" if active else "disabled", tracked=int(active))

    core.call = call
    both = dict(anti_fade=True, hide_uid=True)
    service.update(visibility=True, **both)
    service.observe(LIVE)
    assert service.status_for("visibility") == "等待原生插件就绪"
    assert service.store.load().visibility_payload() == both
    if closed_while_waiting:
        service.update(visibility=False)
        service.observe(LIVE)
        session.close()
        assert attempts == [both]
        return
    service.observe(LIVE)
    service.observe(LIVE)
    assert attempts == [both, both, {}]
    assert service.status_for("visibility") == "运行中"
    session.close()


def test_uid_continues_only_the_unsent_option_after_a_fresh_check(tmp_path):
    service, session, core, _ = make_service(tmp_path)
    core.hello_result["capabilities"].append("native_user_visibility_v1")
    calls = []
    both = dict(anti_fade=True, hide_uid=True)
    receipt = "ab" * 8

    def call(method, params=None, **kwargs):
        assert method == "native.user.visibility"
        calls.append(dict(params))
        if len(calls) == 1:
            raise NteCoreRpcError({"code": -32000, "data": {
                "domain_code": "NATIVE_USER_VISIBILITY_UID_PENDING", "detail": receipt}})
        hidden = any(row.get("resume_uid") == receipt for row in calls)
        return dict(anti_fade=True, hide_uid=hidden, applied=True, fade_state="applied",
                    uid_state="hidden" if hidden else "disabled", tracked=int(hidden))

    core.call = call
    service.update(visibility=True, **both)
    service.observe(LIVE)
    service.observe(LIVE)
    service.observe(LIVE)
    assert calls == [both, {**both, "resume_uid": receipt}, {}]
    assert service.status_for("visibility") == "运行中"
    session.close()


@pytest.mark.parametrize("outcome", [
    "busy", "timeout", "changed", "dps", "cancel", "bad_receipt", "wrong_method", "account",
])
def test_uid_continuation_obeys_ownership_retry_limit_and_latest_preference(tmp_path, outcome):
    from src.integrations.native_core.nte_core_protocol import NteCoreRequestContext

    owner = [False]
    service, session, core, _ = make_service(tmp_path, lambda: owner[0])
    core.hello_result["capabilities"].extend(["native_user_visibility_v1", "native_plugins_pause_v1"])
    original = core.call
    receipt = "ab" * 8
    both = dict(anti_fade=True, hide_uid=True)
    calls = []

    def call(method, params=None, **kwargs):
        if method != "native.user.visibility":
            return original(method, params, **kwargs)
        calls.append(dict(params))
        if not params or not params.get("hide_uid"):
            return dict(anti_fade=True, hide_uid=False, applied=True, fade_state="applied",
                        uid_state="disabled", tracked=0)
        if outcome == "timeout" and "resume_uid" in params:
            raise TimeoutError
        detail = "not-an-instance" if outcome == "bad_receipt" else receipt
        if "resume_uid" in params and outcome == "changed":
            detail = "cd" * 8
        error = NteCoreRpcError({"code": -32000, "data": {
            "domain_code": "NATIVE_USER_VISIBILITY_UID_PENDING", "detail": detail}})
        if outcome == "wrong_method":
            error.request_context = NteCoreRequestContext("native.plugins.controls", None, None, True)
        raise error

    core.call = call
    service.observe(LIVE)  # 首次探测确认 DPS 未接管，才允许手动开启。
    service.update(visibility=True, **both)
    service.observe(LIVE)
    if outcome in {"dps", "account"}:
        if outcome == "dps":
            owner[0] = True
            service.observe(LIVE)
        else:
            session.request_close()
        assert calls == [both]
        session.close()
        assert not any("resume_uid" in row for row in calls)
        return
    if outcome == "cancel":
        service.update(hide_uid=False)
    for _ in range(5):
        service.observe(LIVE)
    writes = [row for row in calls if row]
    if outcome == "cancel":
        assert writes == [both, dict(anti_fade=True, hide_uid=False)]
        assert service.status_for("visibility") == "运行中"
    else:
        retries = {"busy": 3, "timeout": 1, "changed": 1}.get(outcome, 0)
        assert writes == [both] + [{**both, "resume_uid": receipt}] * retries
        assert calls[-1] == {} and service.status_for("visibility") == "显示未确认"
    session.close()


@pytest.mark.parametrize("code,domain", [
    (-32000, "NATIVE_USER_VISIBILITY_UNCONFIRMED"),
    (-32000, "NATIVE_PLUGIN_CONTROL_NOT_DISPATCHED"),
    (-32001, "NATIVE_USER_VISIBILITY_NOT_DISPATCHED"),
])
def test_unknown_uid_change_must_not_retry_or_hide_a_partial_result(tmp_path, code, domain):
    service, session, core, _ = make_service(tmp_path)
    core.hello_result["capabilities"].append("native_user_visibility_v1")
    calls = []

    def call(method, params=None, **kwargs):
        assert method == "native.user.visibility"
        calls.append(dict(params))
        if params:
            raise NteCoreRpcError({"code": code, "message": "[NATIVE_USER_VISIBILITY_NOT_DISPATCHED]",
                                   "data": {"domain_code": domain, "detail": "read_status_before_retry"}})
        return dict(anti_fade=True, hide_uid=False, applied=True, fade_state="applied",
                    uid_state="disabled", tracked=0)

    core.call = call
    service.update(visibility=True, anti_fade=True, hide_uid=True)
    service.observe(LIVE)
    service.observe(LIVE)
    assert calls == [dict(anti_fade=True, hide_uid=True), {}]
    assert service.status_for("visibility") == "显示未确认"
    session.close()


def test_page_native_switches(tmp_path):
    from PySide6.QtWidgets import QCheckBox, QLabel

    from src.features.plugins.page import PluginsPage
    from tests.support.auto_sync_ui_fixture import application, dispose

    app = application()
    c, actual = switches(tmp_path)
    c.open()
    page = PluginsPage(service=c.service, request_apply=c.service.apply_current, show_detection=lambda: None)
    try:
        page.resize(720, 560)
        page.show()
        app.processEvents()
        toggles = [page.findChild(QCheckBox, f"plugin_{key}") for key in actual]
        for toggle in toggles:
            toggle.click()
        c.service.observe(LIVE)
        page.refresh()
        assert {row["key"] for row in c.writes} == set(actual)
        assert all(toggle.isChecked() for toggle in toggles)
        assert not c.service.settings.enabled and not c.service.settings.visibility_enabled
        actual[SELECT]["phase"] = "waiting"
        c.service.apply_current()
        page.refresh()
        app.processEvents()
        labels = [label.text() for label in page.findChildren(QLabel)]
        assert actual[SELECT]["waiting"] in labels
        assert actual[SELECT]["waiting"] not in page.notice.text()
        actual[SELECT]["phase"] = "active"
        c.service.apply_current()
        page.refresh()
        app.processEvents()
        labels = [label.text() for label in page.findChildren(QLabel)]
        assert actual[SELECT]["waiting"] not in labels and "已启用" in labels
    finally:
        dispose(page)
        app.processEvents()
        c.session.close()


def test_missing_capability_has_no_controls_no_calls_and_no_fallback(tmp_path):
    c, _ = switches(tmp_path)
    c.core.hello_result["capabilities"].remove("native_plugin_controls_v1")
    c.service.request_discovery()
    c.service.observe(LIVE)
    assert c.service.controls == () and not c.queries and not c.writes
    with pytest.raises(PermissionError):
        c.change(True, CONSOLE)
    assert not c.service.settings.switch_payload()
    c.session.close()


def test_external_console_survives_cleanup_and_pending_close_is_polled(tmp_path):
    c, actual = switches(tmp_path)
    actual[CONSOLE]["value"] = True
    c.open()
    c.change(True, CONSOLE)
    c.change(True, PRESET)
    c.service.observe(LIVE)
    actual[PRESET]["phase"] = "active"
    c.change(False, PRESET)
    c.service.apply_current()
    assert c.service.status_for(PRESET) == "关闭显示待确认"
    actual[PRESET]["phase"] = "idle"
    c.service.apply_current()
    assert c.service.status_for(PRESET) == "未启用"
    c.session.close()
    assert [row["value"] for row in c.writes] == [True, False]
    assert actual[CONSOLE]["value"]


def test_stale_intent_during_query_never_dispatched(tmp_path):
    c, _ = switches(tmp_path)
    c.open()
    def not_dispatched(method, params=None, **options):
        if method == METHOD and params:
            raise NteCoreRpcError({"code": -32000, "message": "not ready",
                                   "data": {"domain_code": "NATIVE_PLUGIN_CONTROL_NOT_DISPATCHED"}})
        return c.call(method, params, **options)

    # 首次明确未派发后，用户能在下一次查询期间撤回待恢复的旧意向。
    c.core.call = not_dispatched
    c.change(True, PRESET)
    c.service.apply_current()
    assert c.service.can_update_control(PRESET) and c.service.store.load().switch_payload()[PRESET]
    c.core.call = c.call
    c.before_query = lambda: c.change(False, PRESET)
    c.service.observe(LIVE)
    assert not c.service.store.load().switch_payload()[PRESET]
    assert not c.writes and not c.service.control_value(PRESET)
    c.session.close()


def test_idle_refresh_uses_only_this_connections_declared_controls(tmp_path):
    c, actual = switches(tmp_path)
    c.items.remove(actual[RECORD])
    c.open()
    c.change(True, CONSOLE)
    c.service.observe(LIVE)
    assert not c.service.can_update_control(RECORD)
    c.change(False, CONSOLE)
    c.service.observe(LIVE)
    count = len(c.writes)
    c.service.observe(LIVE)
    c.service.apply_current()
    assert c.core.is_running and len(c.writes) == count
    assert not c.service.can_update_control(RECORD)
    assert c.service.status_for(CONSOLE) == "未启用"
    c.session.close()
    c.items.append(actual[RECORD])
    actual[RECORD]["binding"] = "fixture/2"
    c.open()
    assert c.service.status_for(RECORD) == "未启用"
    c.change(True, RECORD, binding="fixture/2")
    c.service.apply_current()
    assert c.service.status_for(RECORD) == "运行中"
    c.session.close()
