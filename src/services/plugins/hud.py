# 将全局插件偏好同步到既有原生会话，显示状态与战报采集独立。
from dataclasses import replace
from threading import RLock

from src.domain.preferences.plugin_controls import PluginControl
from src.domain.preferences.plugin_settings import PluginSettings
from src.services.native_session.plugin_switches import SwitchResult, UNKNOWN
from src.services.native_session.handoff import DpsBattlePending
from src.services.native_session.inspection import NativePluginsStarting
from src.integrations.native_core.nte_core_protocol import hud_receipt_matches


_PLUGIN_FIELDS = {
    "visibility": frozenset({"visibility", "anti_fade", "hide_uid"}),
    "cooldown": frozenset({"cooldown"}),
    "enemy_bars": frozenset({"enemy_bars", "hp", "unbalance"}),
}


class PluginService:
    def __init__(self, *, store, policy, session, probe_dps=None):
        self.store, self.policy, self.session = store, policy, session
        self._lock = RLock()
        self._apply_lock = RLock()
        self._probe_dps = probe_dps
        self.pause_reason = "等待检测 DPS 状态" if probe_dps else ""
        self._game_running = None
        self._owns_display = False
        self._suspended = False
        self.controls: tuple[PluginControl, ...] = ()
        self.discovery_error = ""
        self._catalog_scope = None
        self._absent_switches = frozenset()
        self._discover = self._panel_visible = False
        self._manual: dict[str, tuple[PluginControl, int | bool]] = {}
        self._stop_unknown = False
        self._resume_unknown = False
        self.status = "未启用"
        self._statuses = {key: "未启用" for key in _PLUGIN_FIELDS}
        self.load_error = ""
        try:
            self.settings = store.load()
        except (ValueError, OSError):
            self.settings = PluginSettings()
            self.load_error = "插件设置读取失败，当前均已关闭；重新保存设置后恢复。"

    @staticmethod
    def _plugin_enabled(settings: PluginSettings, key: str) -> bool:
        if key == "visibility":
            return settings.visibility_enabled
        return bool(settings.cooldown) if key == "cooldown" else bool(
            settings.enemy_bars and (settings.hp or settings.unbalance)
        )

    def _refresh_aggregate_status(self, settings: PluginSettings) -> None:
        enabled = [
            self._statuses[key] for key in _PLUGIN_FIELDS
            if self._plugin_enabled(settings, key)
        ]
        enabled.extend(self._statuses.get(key, "未启用") for key, value in settings.dynamic_switches if value)
        values = enabled or [self._statuses[key] for key in ("cooldown", "enemy_bars", "visibility")]
        self.status = values[0] if values and len(set(values)) == 1 else "部分插件状态不同"

    def status_for(self, key: str) -> str:
        with self._lock:
            return self._statuses[key]

    def _switch_scope(self):
        # 即使暂停后又恢复到相同模式，之前排队的按钮点击也已失效。
        return self.session.switch_scope(), getattr(self.policy, "operation_revision", None)

    def request_discovery(self) -> None:
        """插件页只排队。沿用现有后台观察与共享会话，空闲时不为默认偏好启动 Core。"""
        with self._lock:
            self._discover = self._panel_visible = True

    def release_discovery(self) -> bool:
        """离开插件页后由后台按各功能租约判断是否空闲，不主动关闭共享会话。"""
        with self._lock:
            visible = self._panel_visible
            self._discover = self._panel_visible = False
            self.session.keep_control_catalog(False)
            return visible

    def _control(self, key):
        item = next((item for item in self.controls if item.key == key), None)
        if item is None:
            raise KeyError(key)
        return item

    def control_value(self, key):
        with self._lock:
            # 开关位置只取最近一次有效回读。已保存的意向不能证明插件已经执行。
            return self._control(key).value

    def can_update_control(self, key) -> bool:
        with self._lock:
            try:
                item = self._control(key)
            except KeyError:
                return False
            return (item.lifecycle != "observe" and key not in self._manual
                    and not (item.lifecycle == "manual" and item.phase == "waiting")
                    and self.session.controls_connected() and self._catalog_scope == self._switch_scope()
                    and not self.pause_reason and not self.discovery_error and self._game_running is True
                    and not self.policy.settings.paused and self.policy.allowed("native_load")
                    and (item.phase != "fault" or (item.kind == "toggle" and self.control_value(key))))

    def update_control(self, key, value, *, binding) -> None:
        with self._lock:
            if not self.can_update_control(key) or self._control(key).binding != binding:
                raise PermissionError("插件状态已变化，请刷新后重试。")
            item = self._control(key)
            if not item.accepts(value):
                raise ValueError("插件选项无效，请检查后重试。")
            if item.kind == "toggle":
                updated = self.settings.with_switches({key: value})
                self.store.save(updated)
                self.settings, self.load_error = updated, ""
            # 只有本次点击能关闭原本由其他来源启用的功能。绑定随请求消费，
            # 不写入配置，避免重连或退出时用旧的关闭意向覆盖新状态。
            self._manual[key] = (item, value)
            self._statuses[key] = "等待应用"
            if item.kind == "toggle":
                self._refresh_aggregate_status(self.settings)

    def update(self, **changes):
        if any(not isinstance(value, bool) for value in changes.values()):
            raise ValueError("插件开关必须为布尔值")
        with self._lock:
            if not changes.keys() <= frozenset().union(*_PLUGIN_FIELDS.values()):
                raise PermissionError("插件状态已变化，请刷新后重试。")
            if self.pause_reason and changes.keys() & _PLUGIN_FIELDS["visibility"]:
                raise PermissionError(self.pause_reason)
            updated = replace(self.settings, **changes)
            if changes.get("enemy_bars") and not (updated.hp or updated.unbalance):
                raise ValueError("请先勾选血量或倾陷，再开启敌人状态。")
            if not self.policy.allowed("native_load"):
                # 低风险仍可编辑显示偏好，只有启用插件的副作用受授权门禁限制。
                if any(changes.get(key) is True for key in ("cooldown", "enemy_bars", "visibility")):
                    raise PermissionError("请先在设置中切换到中风险或开发模式，再开启插件。")
            previous = self.settings
            self.store.save(updated)
            self.settings = updated
            self.load_error = ""
            changed = set(changes)
            for key, fields in _PLUGIN_FIELDS.items():
                # 关闭期间只改子项没有发送停用指令，既不制造缺失回执，也不覆盖未决关闭。
                if changed & fields and (self._plugin_enabled(previous, key) or self._plugin_enabled(updated, key)):
                    self._statuses[key] = (
                        "设置已保存，等待应用"
                        if self._plugin_enabled(updated, key) else "关闭显示待确认"
                    )
            self._refresh_aggregate_status(updated)

    def observe(self, probe):
        with self._apply_lock:
            self._game_running = probe.game_running
            self._apply(game_running=probe.game_running, connect=probe.game_running is True)

    def apply_current(self):
        """仅在已有游戏运行观测时允许按需建立共享会话，不启停战报。"""
        with self._apply_lock:
            self._apply(game_running=self._game_running, connect=self._game_running is True)

    def _apply(self, *, game_running, connect):
        self.apply_mode_policy()
        with self._lock:
            settings = self.settings
            previous = self._statuses.copy()
            scope = self._switch_scope()
            manual = self._manual.copy()
            discover = self._discover
            if connect:
                self._discover = False
        allowed = self.policy.allowed("native_load") and not self.policy.settings.paused
        if not allowed or game_running is False:
            self._owns_display = False
        statuses = dict.fromkeys(("cooldown", "enemy_bars"), "未启用")
        # 后台观察和手动应用串行探测；界面轮盘仅读取最近一次结果。
        try:
            running = self._probe_dps() if self._probe_dps else False
        except Exception:
            # 探测异常按控制权未知让权，不能将本次点击延迟到下次轮询。
            running = None
        if running is False and self._suspended:
            try:
                if not self._resume_unknown:
                    self.session.pause_plugins(False)
            except Exception:
                self._resume_unknown = True
            if self._resume_unknown:
                self._resume_unknown = bool(self.session.plugins_resume_pending())
        elif running is True:
            self._resume_unknown = False
        self.pause_reason = ("显示未确认" if self._resume_unknown else
                             "等待检测 DPS 状态" if running is None else
                             "DPS 运行中，插件已暂停" if running else "")
        if self.pause_reason:
            if not self._suspended:
                self._suspended = True
                options = PluginSettings().payload()
                try:
                    # 旧组件只支持关闭显示，不将其当成已经让出控制权。
                    if self.session.pause_plugins(True):
                        self._stop_unknown = False
                    else:
                        result = self.session.configure_hud(options, connect=False)
                        self._stop_unknown = bool(result and result.get("controller") != "dps"
                                                  and not all(hud_receipt_matches(options, result).values()))
                except Exception:
                    self._stop_unknown = True
            for key in statuses:
                if self._stop_unknown:
                    statuses[key] = "关闭显示未确认，等待连接恢复"
                elif self._plugin_enabled(settings, key):
                    statuses[key] = self.pause_reason
        elif not allowed or not settings.enabled:
            try:
                options = PluginSettings().payload()
                # Combat 默认显示 HUD。首次全关只同步到已有连接，不为默认偏好启动 Core。
                result = self.session.configure_hud(
                    options, connect=connect and self._owns_display,
                    sync_off=allowed and connect and not self._owns_display and not self.session.discovery_only(),
                )
                status = "未启用" if allowed else "当前模式不可启用" if not self.policy.allowed("native_load") else "连接已暂停"
            except Exception:
                status = "关闭显示未确认，等待连接恢复"
            for key in statuses:
                if (status == "关闭显示未确认，等待连接恢复" or self._plugin_enabled(settings, key)
                        or not self.policy.allowed("native_load")):
                    statuses[key] = status
            if allowed and status == "未启用":
                self._mark_unconfirmed(statuses, options, result, previous)
        elif game_running is False:
            status = "等待游戏"
            for key in statuses:
                if self._plugin_enabled(settings, key):
                    statuses[key] = status
        else:
            try:
                options = settings.payload()
                result = self.session.configure_hud(options, connect=connect)
                if result and result.get("controller") == "calc":
                    self._owns_display = True
                status = ("等待游戏" if not result and not connect else
                          "当前游戏版本不支持此显示组件" if result.get("rejected") else
                          "运行中" if result.get("installed") else "等待可操作场景")
            except NativePluginsStarting as error:
                status = str(error)
            except DpsBattlePending:
                status = "等待战报结束"
            except Exception as error:
                status = str(error) or "插件连接失败，请重新检测组件"
                for key in statuses:
                    if not self._plugin_enabled(settings, key):
                        statuses[key] = "关闭显示未确认，等待连接恢复"
            else:
                if result or connect:
                    self._mark_unconfirmed(statuses, options, result, previous)
            for key in statuses:
                if self._plugin_enabled(settings, key) and statuses[key] == "未启用":
                    statuses[key] = status
        statuses["visibility"] = self._visibility_status(settings, allowed, game_running, connect)
        switches = self._switch_status(
            settings, allowed, game_running, connect, discover,
            manual if scope == self._catalog_scope else {}, scope,
        )
        statuses.update(switches.statuses)
        if not self.pause_reason:
            self._suspended = False
        with self._lock:
            # 手动请求只在一次后台任务内有效。丢弃过时代次，但不删除新排队的操作。
            for key, request in manual.items():
                if self._manual.get(key) is request:
                    self._manual.pop(key)
                    if self._statuses.get(key) == "等待应用":
                        self._statuses[key] = UNKNOWN
            # 各卡只回填本次设置快照，新的并发修改保留独立待应用状态。
            if settings is self.settings and scope == self._switch_scope():
                self._publish_controls(switches, statuses, scope, allowed, game_running)
                if switches.closed:
                    self.settings = settings.with_switches(dict.fromkeys(switches.closed, False))
                    try:
                        self.store.save(self.settings)
                    except OSError:
                        self.load_error = "插件已关闭，但关闭状态保存失败，请检查配置目录权限。"
                    settings = self.settings
                self._statuses = statuses
                self._refresh_aggregate_status(settings)
        if (not (settings.enabled or settings.visibility_enabled or self._has_active_switch(settings))
                and not self.policy.allowed("native_sync", automatic=True)):
            self.session.close_if_idle()

    def _has_active_switch(self, settings):
        return any(enabled for key, enabled in settings.switch_payload().items() if key not in self._absent_switches)

    def _publish_controls(self, result, statuses, scope, allowed, game_running):
        self._catalog_scope = None
        self.discovery_error = ""
        if game_running is False:
            self._absent_switches = frozenset()
        if result.unconfirmed:
            # 暂时读不到目录时保留上次完整视图，暂停所有通用操作。
            self.discovery_error = "插件目录未确认，请刷新。"
        elif result.controls is not None:
            self.controls = result.controls
            # 缺项的历史偏好继续留存。显式发现、已有连接或下次启动游戏时重新核实，
            # 不因保存的旧偏好持续启动随后又立即释放的 Core。
            present = {item.key for item in self.controls if item.kind == "toggle"}
            self._absent_switches = self.settings.switch_payload().keys() - present
            if allowed:
                self._catalog_scope = scope
        available = allowed and not self.pause_reason and game_running is True
        if self._panel_visible and not available:
            self._discover = True
        self.session.keep_control_catalog(self._panel_visible and available and bool(self.controls))
        for item in self.controls:
            if self.pause_reason:
                statuses[item.key] = self.pause_reason
            elif not allowed:
                statuses[item.key] = "连接已暂停"
            elif game_running is False:
                statuses[item.key] = "等待游戏"
            elif result.unconfirmed or result.controls is None:
                statuses[item.key] = UNKNOWN
            elif item.key in self._manual:
                statuses[item.key] = "等待应用"

    def _switch_status(self, settings, allowed, game_running, connect, discover, manual, scope):
        if self.pause_reason:
            return SwitchResult(dict.fromkeys(settings.switch_payload(), self.pause_reason))
        options = (settings if allowed else PluginSettings()).switch_payload()
        if game_running is False:
            return SwitchResult({k: "等待游戏" if v else "未启用" for k, v in options.items()})
        try:
            result = self.session.configure_switches(
                options, connect=connect and (discover or bool(manual) or self._has_active_switch(settings)),
                probe_dps=self._probe_dps, allowed=allowed,
                manual=manual if allowed else {}, discover=discover and allowed,
                current=lambda: self.settings is settings and scope == self._switch_scope() and (
                    not allowed or (self.policy.allowed("native_load") and not self.policy.settings.paused)),
            )
        except (NativePluginsStarting, DpsBattlePending):
            return SwitchResult(dict.fromkeys(options, "等待可操作场景"))
        except Exception:
            return SwitchResult({k: UNKNOWN if v or self._statuses.get(k) in {"关闭显示待确认", UNKNOWN} else "未启用"
                                 for k, v in options.items()}, unconfirmed=bool(self.controls) or discover)
        if not allowed:
            for key, value in settings.switch_payload().items():
                if value:
                    result.statuses[key] = "连接已暂停"
        return result

    def _visibility_status(self, settings, allowed, game_running, connect):
        if self.pause_reason:
            return self.pause_reason
        if allowed and settings.visibility_enabled and game_running is False:
            return "等待游戏"
        options = (settings if allowed else PluginSettings()).visibility_payload()
        try:
            status = self.session.configure_visibility(
                options, connect=connect, probe_dps=self._probe_dps,
                current=lambda: self.settings is settings and (
                    not allowed or (self.policy.allowed("native_load") and not self.policy.settings.paused)),
            )
        except NativePluginsStarting as error:
            return str(error)
        except DpsBattlePending:
            return "等待战报结束"
        except Exception:
            return "显示未确认" if any(options.values()) else "关闭显示未确认，等待连接恢复"
        if not allowed and status == "未启用":
            if not self.policy.allowed("native_load"):
                return "当前模式不可启用"
            if settings.visibility_enabled:
                return "连接已暂停"
        return status

    @staticmethod
    def _mark_unconfirmed(statuses, options, result, previous):
        if result.get("controller") == "dps":
            statuses.update(dict.fromkeys(statuses, "由 DPS Toolkit 控制"))
            return
        for key, matches in hud_receipt_matches(options, result).items():
            if not matches and (result or options[key] or previous[key] in {
                "关闭显示待确认", "关闭显示未确认，等待连接恢复", "显示未确认",
            }):
                statuses[key] = "显示未确认"

    def apply_mode_policy(self):
        """降级先撤销启用开关，保留显示选项；保存失败不伪报完成。"""
        with self._lock:
            if self.policy.settings.paused or not self.policy.allowed("native_load"):
                self._catalog_scope = None
                self.session.keep_control_catalog(False)
                for key in self._manual:
                    self._statuses[key] = "连接已暂停"
                self._manual.clear()
            if self.policy.allowed("native_load"):
                return
            if not (self.settings.cooldown or self.settings.enemy_bars or self.settings.visibility
                    or any(self.settings.switch_payload().values())):
                return
            self.settings = replace(self.settings, cooldown=False, enemy_bars=False, visibility=False,
                                    dynamic_switches=())
            self._statuses = dict.fromkeys(self._statuses, "当前模式不可启用")
            self._refresh_aggregate_status(self.settings)
            try:
                self.store.save(self.settings)
            except OSError:
                self.load_error = "插件已关闭，但关闭状态保存失败，请检查配置目录权限。"
                raise
            self.load_error = ""
