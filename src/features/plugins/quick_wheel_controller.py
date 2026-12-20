# GUI 线程派发一次轮盘意图，后台单通道轮询，动作完成前保留编号并显示忙碌。
from concurrent.futures import ThreadPoolExecutor
import secrets
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Signal, Qt
from src.domain.localization.catalog import localized_text
from src.observability import OperationContext, log_event
from src.services.native_session.quick_wheel import QuickWheelConnectionChanged
from src.services.native_session.inspection import NativePluginsStarting


# 只记录已知原因码，不将 RPC 正文、菜单注册表或任意异常文本写入日志。
_WHEEL_REASONS = frozenset("""
wheel_owned_by_another_session stale_wheel_ack invalid_wheel_request wheel_transition_busy
quick_wheel_busy quick_wheel_unavailable wheel_outcome_unknown_do_not_retry wheel_not_dispatched
verified_game_context_unavailable sdk_not_ready world_changed_owned_summon_cleanup_unconfirmed
control_function_contract_changed control_function_unavailable control_object_unregistered
object_link_invalid object_type_or_registration_changed object_unregistered
wood_callback_exception wood_cleanup_pending wood_cleanup_source_changed_owned_ledger_retained
wood_cleanup_spawn_outcome_unknown wood_click_failure wood_console_busy
wood_console_cleanup_controller_changed wood_console_cleanup_identity_ambiguous
wood_console_cleanup_missing_registration_or_previous_unknown_no_replay
wood_console_cleanup_not_confirmed_no_replay wood_console_cleanup_previous_unknown_no_replay
wood_console_cleanup_world_changed wood_console_dismiss_function_changed
wood_console_dismiss_layout_unprepared wood_console_dismiss_request_not_observed_no_replay
wood_console_dismiss_size_changed wood_console_invalid_position wood_console_leader_world_changed
wood_console_native_call_outcome_unknown wood_console_not_ai_class wood_console_owned_limit
wood_console_pawn_world_changed wood_console_previous_spawn_outcome_unknown
wood_console_registration_not_captured_no_replay wood_console_request_pending
wood_console_returned_actor_mismatch wood_console_roots_changed
wood_console_server_dismiss_outcome_unknown_no_replay wood_console_server_rejected_summon
wood_console_spawn_outcome_unknown wood_console_stopping wood_console_summon_returned_no_valid_actor
wood_console_summon_returned_null wood_console_unresolved_registration_or_cleanup
wood_event_thread_expired wood_frame_failure wood_object_expired wood_object_identity_mismatch
wood_registry_unavailable wood_template_dynamic_level_unsupported wood_template_index_invalid
wood_template_level_changed_refresh_catalog wood_template_live_row_missing wood_template_path_invalid
wood_template_row_ambiguous wood_template_table_array_changed wood_template_table_schema_changed
wood_template_table_unreadable wood_template_tables_unavailable wood_wheel_child_limit
wood_wheel_click_exec_decode_failed wood_wheel_click_exec_unavailable wood_wheel_click_exec_unreadable
wood_wheel_click_override_unverified wood_wheel_click_target_not_executable
wood_wheel_click_virtual_slot_ambiguous wood_wheel_click_virtual_slot_unavailable wood_wheel_disabled
wood_wheel_event_class_mismatch wood_wheel_event_field_invalid wood_wheel_event_field_limit
wood_wheel_event_hierarchy_incomplete wood_wheel_existing_instances_invalid wood_wheel_foreign_menu
wood_wheel_holder_layout_changed wood_wheel_icon_parent_unsupported wood_wheel_index_mismatch
wood_wheel_layout_changed wood_wheel_native_font_unavailable wood_wheel_native_gate_attach_failed
wood_wheel_native_gate_preparing wood_wheel_requires_eight_native_slots wood_wheel_slot_type_changed
wood_wheel_stale_selection_discarded wood_wheel_unknown_action
""".split())


class QuickWheelController(QObject):
    changed = Signal()
    _completed = Signal(object)

    def __init__(self, *, session, context_key, policy, battle_state, start_battle,
                 stop_battle, hud_settings, change_hud, performance_state, change_performance, restore_window, parent,
                 preferences=None, runtime_allowed=None, pause_reason=lambda: ""):
        super().__init__(parent)
        self.session, self.context_key, self.policy = session, context_key, policy
        self.battle_state, self.start_battle, self.stop_battle = battle_state, start_battle, stop_battle
        self.hud_settings, self.change_hud, self.restore_window = hud_settings, change_hud, restore_window
        self.performance_state, self.change_performance = performance_state, change_performance
        self.preferences = preferences
        self.pause_reason = pause_reason
        self.runtime_allowed = runtime_allowed or (lambda: self.policy.allowed('native_load'))
        self._last_log_state = None
        self.enabled = False
        self.status = '未开启'
        if preferences is not None:
            try:
                self.enabled = (preferences.read() or {}).get('enabled') is True
                if self.enabled:
                    self.status = '等待游戏连接，恢复快捷轮盘'
            except (OSError, ValueError):
                self.status = '轮盘偏好读取失败；请重新选择开关'
                self._log_state('preference_failed')
        self.owned_count = 0
        self._owner = secrets.randbelow(2**53 - 1) + 1
        self._context = self.context_key()
        self._revision = 0
        self._retry_at = 0.0
        self._retry_delay = 1.0
        self._lease_active = False
        self._ack = self._seen = 0
        self._pending = ''
        self._closing = False
        self._account_suspended = False
        self._close_deadline = 0.0
        self._needs_disable = False
        self._future = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='calc-wheel')
        self._completed.connect(self._receive, Qt.QueuedConnection)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._poll)
        if self.enabled:
            self._timer.start()

    def _log_state(self, phase, *, error=None, ready=None, bound=None):
        # 同一状态只写一次；恢复后再次出现同一错误仍会记录。
        reason = None
        code = getattr(error, 'code', None)
        if error is not None:
            candidates = (getattr(error, 'domain_code', None), getattr(error, 'message', None), str(error))
            reason = next((v.lower() for v in candidates if isinstance(v, str)
                           and v.lower() in _WHEEL_REASONS), 'other')
        fields = dict(phase=phase, reason=reason, rpc_code=code if type(code) is int else None,
                      error_type=type(error).__name__ if isinstance(error, Exception) else None,
                      ready=ready if type(ready) is bool else None, wheel_bound=bound if type(bound) is bool else None)
        if fields == self._last_log_state:
            return
        self._last_log_state = fields
        warning = error is not None or phase in {'preference_failed', 'stop_unconfirmed', 'action_failed'}
        log_event('WARNING' if warning else 'INFO', 'quick_wheel.state', 'Training wheel state',
                  OperationContext.create('quick_wheel'), **fields)

    def _renew_owner(self):
        # 菜单租约可以恢复，旧选择不能恢复；旧 owner 的悬而未决动作靠租约到期撤销。
        self._owner = secrets.randbelow(2**53 - 1) + 1
        self._ack = self._seen = 0
        self._pending = ''
        self._lease_active = False
        self.owned_count = 0

    def set_enabled(self, enabled):
        if self._closing:
            return
        if enabled:
            self.policy.require('native_load')
        if self.preferences is not None:
            # 显式选择先原子保存；保存失败保留当前有效开关，不假报成功。
            self.preferences.update({'enabled': bool(enabled)}, recover_corrupt=True)
        self._revision += 1
        self._context = self.context_key()
        if enabled:
            self._renew_owner()
        self._retry_at = 0.0
        self._retry_delay = 1.0
        self.enabled = bool(enabled)
        self._needs_disable = not enabled and (self._lease_active or not self.pause_reason())
        if not enabled and not self._needs_disable:
            self._timer.stop()
            self.status = '已关闭'
            self.changed.emit()
            return
        self.status = '正在启用' if enabled else '关闭待确认'
        self.changed.emit()
        self._timer.start()
        self._poll()

    def _settle_action(self):
        action = self._pending
        if not action:
            return
        state = self.battle_state()
        settled = (action == 'record_start' and state in (2, 4)
                   or action == 'record_stop' and state in (0, 4))
        settings, statuses = self.hud_settings()
        if action.startswith(('cooldown_', 'enemy_')):
            field = 'cooldown' if action.startswith('cooldown_') else 'enemy_bars'
            wanted = action.endswith('_on')
            settled = settings[field] == wanted and statuses[field] in ('运行中', '未启用')
            if any(word in statuses[field] for word in ('失败', '异常', '不支持', '未确认')):
                # ack 表示本次意图已处理，不把失败包装为开关成功，也不再次派发。
                self.status = statuses[field]
                self._log_state('action_failed')
                settled = True
        if action in ('performance_on', 'performance_off'):
            performance = self.performance_state()
            wanted = action.endswith('_on')
            settled = (performance['overlay'] == wanted
                       and performance['overlay_state'] == ('visible' if wanted else 'off'))
            error = performance.get('preference_error')
            if error or performance['overlay_state'] in ('unsupported', 'rejected', 'unconfirmed'):
                self._log_state('action_failed')
                self.status = error or '性能显示切换未确认，请在设置页查看状态'
                settled = True  # 本次已处理，但失败不伪装为成功，也不重发切换。
        if settled:
            self._ack, self._pending = self._seen, ''

    def _poll(self):
        if self._account_suspended:
            return
        if self._future is not None:
            return
        if not self._closing and monotonic() < self._retry_at:
            return
        if self._closing and monotonic() >= self._close_deadline:
            self._needs_disable = False
            self.status = '停用未确认，原生轮盘租约将失效'
            self._log_state('stop_unconfirmed')
            return
        if not self.enabled and not self._needs_disable:
            self._timer.stop()
            return
        if self._context != self.context_key():
            # 旧租约靠游戏端有界心跳失效收尾，绝不向新账号连接派发旧动作。
            self._revision += 1
            self._context = self.context_key()
            self._renew_owner()
            self._needs_disable = False
            self._retry_at = monotonic() + 5.1
            self.status = '账号已切换，等待恢复菜单'
            self.changed.emit()
            return
        paused = self.pause_reason()
        active = self.enabled and not paused and self.runtime_allowed() and not self._closing and not self._needs_disable
        if not active and self._lease_active:
            self._needs_disable = True
        if self.enabled and not active and not self._needs_disable:
            self.status = paused or '等待当前模式允许或组件维护结束'
            self.changed.emit()
            return
        if paused:
            # 交接不再确认上一次菜单动作，停用仍沿用原 owner。
            self._pending = ''
            self._ack = 0
        else:
            self._settle_action()
        settings, _ = self.hud_settings()
        payload = {'owner': self._owner, 'ack': self._ack, 'enabled': active,
                   'recording': self.battle_state(), 'cooldown': settings['cooldown'],
                   'enemy_bars': settings['enemy_bars'], 'performance': self.performance_state()['overlay'],
                   'busy': bool(self._pending)}
        context = self._context
        revision = self._revision
        self._lease_active = active or self._lease_active
        self._future = self._executor.submit(self.session.exchange_quick_wheel, payload, context)
        self._future.add_done_callback(lambda future: self._completed.emit((context, payload, future, revision)))

    def _receive(self, completed):
        context, payload, future, revision = completed
        self._future = None
        if revision != self._revision or context != self.context_key():
            # 迟到结果既不派发动作也不覆盖新偏好；下次轮询建立当前账号的新 owner。
            if self._closing:
                QTimer.singleShot(0, self, self._poll)
            return
        try:
            result = future.result()
        except Exception as error:
            if self._closing or not self.enabled:
                self._needs_disable = self._lease_active = False
                self._timer.stop()
                self.status = '停用未确认，原生轮盘租约将失效'
                self._log_state('stop_unconfirmed', error=error)
            elif isinstance(error, NativePluginsStarting):
                # 还未发出轮盘请求；沿用已有轮询，不套用未知执行结果的租约退避。
                self._renew_owner()
                self._needs_disable = False
                self._log_state('waiting')
                self.status = localized_text(getattr(self, 'text_catalog', None),
                                             'native.session.plugins_starting', '等待原生插件就绪')
                self._timer.start()
            else:
                self._renew_owner()
                self._needs_disable = False
                changed = isinstance(error, QuickWheelConnectionChanged)
                self._log_state('reconnecting' if changed else 'exchange_failed', error=None if changed else error)
                self._retry_at = monotonic() + (0 if changed else max(5.1, self._retry_delay))
                self._retry_delay = min(10.0, self._retry_delay * 2)
                self.status = ('连接已恢复，正在恢复菜单' if changed else localized_text(getattr(self, 'text_catalog', None), 'auto.features.plugins.quick_wheel_controller.receive.f0d4e1b58', '等待连接恢复：{error}', error=f'{error}'))
                self._timer.start()
            self.changed.emit()
            return
        self._retry_delay = 1.0
        self._retry_at = 0.0
        wooden = (result or {}).get('wooden', {})
        stopped = (not payload['enabled'] and (result is None or
                   (result.get('enabled') is False and result.get('ready') is False
                    and wooden.get('enabled') is not True)))
        if stopped:
            self._needs_disable = self._lease_active = False
            if self.enabled:
                self._renew_owner()
            self.status = (self.pause_reason() or '等待当前模式允许') if self.enabled else '已关闭'
            self._log_state('stopped')
            if not self.enabled:
                self._timer.stop()
        elif not payload['enabled']:
            self.status = '关闭待确认'
            self._needs_disable = True
        elif not self.enabled or self._closing or self.pause_reason():
            # 暂停前在途的菜单结果不能再触发操作。原 owner 完成停用后才可恢复。
            self._needs_disable = True
        elif result.get('controller') == 'dps':
            self.status = '由 DPS Toolkit 控制'
            self._log_state('dps_controlled')
        else:
            # ready 只表明控制台已开启，轮盘实际绑定由 Training 单独回报。
            enabled = (result.get('enabled') is True and result.get('ready') is True
                       and wooden.get('enabled') is True)
            ready = enabled and wooden.get('wheelBound') is True
            events = wooden.get('eventFunctionCount')
            # 游戏首次按下 Tab 才可能创建轮盘，已订阅菜单事件时提示用户触发，仍须绑定后才派发动作。
            waiting_tab = (enabled and wooden.get('wheelBound') is False
                           and type(events) is int and events > 0)
            self.owned_count = wooden.get('ownedCount', 0)
            self.status = wooden.get('error') or ('已启用' if ready else '请按住 Tab' if waiting_tab else '等待可操作场景')
            phase = 'training_error' if wooden.get('error') else ('ready' if ready else 'waiting')
            self._log_state(phase, error=wooden.get('error') or None, ready=result.get('ready'),
                            bound=wooden.get('wheelBound'))
            action_id = result.get('action_id', 0)
            if ready and not wooden.get('error') and type(action_id) is int and action_id > self._seen and self.runtime_allowed():
                # 先登记已见编号；动作抛错、弹窗或异步完成都不能重放同一选择。
                self._seen = action_id
                self._dispatch(result.get('action', ''))
        self.changed.emit()
        if self._closing:
            QTimer.singleShot(100, self, self._poll)

    def _dispatch(self, action):
        try:
            if action == 'open_calc':
                self.restore_window()
                self._ack = self._seen
            elif action in ('record_start', 'record_stop'):
                self._pending = action
                (self.start_battle if action == 'record_start' else self.stop_battle)()
                self._settle_action()
                if action == 'record_start' and self.battle_state() == 0:
                    self._ack, self._pending = self._seen, ''
            elif action in ('performance_on', 'performance_off'):
                self._pending = action
                self.change_performance(action.endswith('_on'))
                self._settle_action()
            elif action in ('cooldown_on', 'cooldown_off', 'enemy_on', 'enemy_off'):
                self._pending = action
                self.change_hud('cooldown' if action.startswith('cooldown_') else 'enemy_bars', action.endswith('_on'))
            else:
                self._ack = self._seen
        except Exception as error:
            self._ack, self._pending = self._seen, ''
            self.status = str(error)
            self._log_state('action_failed', error=error)

    def begin_close(self):
        if self._closing:
            return
        self._closing = True
        if self.enabled or self._lease_active or self._needs_disable:
            self._log_state('closing')
        self._revision += 1
        self._close_deadline = monotonic() + 6.0
        self._needs_disable = self._lease_active or self._future is not None or self._needs_disable
        self.enabled = False
        self._timer.stop()
        self._poll()

    def stop_for_account(self):
        # 在账号代次推进前撤销菜单动作资格；连接由共享原生会话 owner 收尾。
        self._account_suspended = True
        self._revision += 1
        self._timer.stop()
        self._renew_owner()
        self._needs_disable = False

    def rebuild_account(self, _account):
        self._context = self.context_key()
        self._account_suspended = False
        self._retry_at = monotonic() + 5.1  # 旧游戏端菜单租约有界失效。
        self.status = '账号已切换，等待恢复菜单' if self.enabled else '已关闭'
        self.changed.emit()

    def resume_account(self):
        self._account_suspended = False
        if self.enabled and not self._closing:
            self._timer.start()

    def is_running(self):
        return self._future is not None or self._needs_disable

    def close(self):
        self._timer.stop()
        self._executor.shutdown(wait=False, cancel_futures=True)
