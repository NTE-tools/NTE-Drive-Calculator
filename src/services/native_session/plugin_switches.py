# 共享会话只消费 Core 审核过的控件投影；写入绑定当前实例，回执未知时只查询。
from dataclasses import dataclass, field

from src.domain.preferences.plugin_controls import PluginControl, is_dynamic_key, parse_control_catalog
from src.integrations.native_core.nte_core_protocol import is_display_not_dispatched

_CONTROLS = "native.plugins.controls"
UNSUPPORTED = "组件需更新"
UNKNOWN = "显示未确认"


@dataclass
class SwitchResult:
    statuses: dict[str, str]
    closed: set[str] = field(default_factory=set)
    controls: tuple[PluginControl, ...] | None = None
    unconfirmed: bool = False


@dataclass
class _Request:
    binding: str
    enabled: bool
    confirmed: bool = False
    owned: bool = True
    present: bool = True


def _supports_controls(client):
    return "native_plugin_controls_v1" in (client.hello_result or {}).get("capabilities", ())


def _send(client, key, binding, value, *, timeout):
    if not is_dynamic_key(key) or not _supports_controls(client):
        raise RuntimeError("plugin controls unavailable")
    return client.call(_CONTROLS, {"key": key, "binding": binding, "value": value}, timeout=timeout)


def _write(client, control, desired):
    reply = _send(client, control.key, control.binding, desired, timeout=1.5)
    (after,) = parse_control_catalog(reply)
    if not control.same_control(after) or (after.kind != "action" and after.value != desired):
        raise ValueError("unconfirmed plugin control")
    return after


def _status(control, *, submitted=False):
    if control.phase == "fault":
        return UNKNOWN
    if control.phase == "waiting":
        return control.waiting or "等待可操作场景"
    if control.kind == "toggle":
        return "运行中"
    if submitted and control.kind == "action":
        return "已受理"
    return "已就绪"


class NativeSwitches:
    _switch_requests = None
    _switch_probe = None
    _discovery_client = _catalog_client = None

    def _has_switch_requests(self):
        return any(item.present for item in (self._switch_requests or {}).values())

    def controls_connected(self):
        # UI 仅观察连接归属。实时进程身份、能力和绑定仍在后台逐次复核。
        client = self._client
        return (client is not None and _supports_controls(client) and not self._failed and not self._closing
                and not self._close_requested.is_set() and not self._plugins_paused)

    def keep_control_catalog(self, visible):
        # 页面退出只撤销空闲保留，不在 Qt 线程等待 IPC 锁；DPS 让权不依赖此标记。
        self._catalog_client = self._client if visible else None

    def discovery_only(self):
        # 仅为读目录而建立的连接不应触发 HUD 全关同步，否则会意外接管 Toolkit 的显示权。
        return (self._discovery_client is not None and self._discovery_client is self._client
                and self._lease is None and self._inventory_lease is None and self._hud_applied is None)

    def switch_scope(self):
        """只读当前代次；UI 提交时不等待正在持锁读取核心的后台任务。"""
        return self._hud_enable_epoch, self._current_context()

    def configure_switches(self, options, *, connect, probe_dps, current, discover=False,
                           manual=None, allowed=True):
        scope = self.switch_scope()
        result = SwitchResult(dict.fromkeys(options, "未启用"))
        manual = manual or {}
        with self._lock:
            if self._plugins_paused:
                return SwitchResult(dict.fromkeys(options, "DPS 运行中，插件已暂停"))
            active = any(options.values()) or bool(manual)
            if active or discover:
                if not allowed or not current() or scope != self.switch_scope():
                    raise RuntimeError("stale plugin request")
                self._guard("native_load")
            previous = self._client
            client = self._connect() if connect and (active or discover) else previous
            if client is None or not client.is_running:
                return SwitchResult({k: "等待游戏" if v else "未启用" for k, v in options.items()})
            if discover and client is not previous and not active:
                self._discovery_client = client
            if not allowed and not self._has_switch_requests():
                return result
            pending = self._switch_requests or {}
            self._switch_requests, self._switch_probe = pending, probe_dps

            def check_scope():
                if (not current() or self._failed or self._connected_context != scope[1]
                        or self.switch_scope() != scope or self._closing or self._plugins_paused
                        or self._close_requested.is_set() or self._permanently_closed.is_set()
                        or self._client is not client or not client.is_running):
                    raise RuntimeError("stale plugin owner")

            def before_write(enable=True):
                check_scope()
                if probe_dps and probe_dps() is not False:
                    raise RuntimeError("plugin owner changed")
                if enable:
                    self._guard("native_load")
                check_scope()

            check_scope()
            try:
                # 缺少目录能力等同本次没有通用项。保留同绑定的未知回执，能力恢复时不重发。
                rows = parse_control_catalog(client.call(_CONTROLS, {}, timeout=1.5)) if _supports_controls(client) else ()
            except Exception:
                return SwitchResult(dict.fromkeys(options, UNKNOWN), unconfirmed=True)
            controls = {item.key: item for item in rows}
            check_scope()
            states = result.statuses
            # 成功读取的完整目录才能撤销控制权。未知回执仅保留同实例防重发依据，
            # 不占用会话，也不能向已经消失或转为只读的控件发送退出指令。
            for key, request in tuple(pending.items()):
                item = controls.get(key)
                request.present = bool(item and item.kind == "toggle" and item.binding == request.binding)
                if not request.present and request.confirmed:
                    pending.pop(key)
            for key in options.keys() - controls.keys():
                states[key] = UNSUPPORTED
            for key, item in controls.items():
                states[key] = "未启用" if item.kind == "toggle" else _status(item)
                if item.kind != "toggle":
                    if key in manual:
                        origin, desired = manual[key]
                        if (not origin.same_control(item) or item.phase in {"waiting", "fault"}
                                or item.lifecycle != "manual" or not item.accepts(desired)):
                            states[key] = UNKNOWN
                            continue
                        before_write()
                        try:
                            after = _write(client, item, desired)
                        except Exception:
                            result.unconfirmed = True
                            states[key] = UNKNOWN
                            break
                        controls[key] = after
                        states[key] = _status(after, submitted=True)
                    continue
                want, last = options.get(key, False), pending.get(key)
                clicked = manual.get(key)
                if clicked is not None:
                    origin, desired = clicked
                    if not allowed or not origin.same_control(item) or desired is not want:
                        states[key] = UNKNOWN
                        continue
                if last and last.binding != item.binding:
                    # 旧实例的关闭不能用于新实例。只恢复用户当前仍要求开启的偏好。
                    pending.pop(key)
                    last = None
                # 未操作时只观察外部开关。明确点击关闭可操作同一实例一次，
                # 后续轮询、降级和退出仍然只能自动释放本连接实际开启的项。
                if not want and clicked is None and (not last or not last.owned):
                    pending.pop(key, None)
                    if item.value:
                        states[key] = UNKNOWN if item.phase == "fault" else "游戏内已启用"
                    continue
                if clicked is None and last and last.enabled == want and item.value != want:
                    if last.confirmed and want and item.phase != "fault":
                        # 游戏内 X 只在确认开启后才构成新意图，未知结果不会触发补发。
                        result.closed.add(key)
                        last.owned = False
                    else:
                        states[key] = UNKNOWN
                    continue
                if want and item.phase == "fault":
                    states[key] = UNKNOWN
                    continue
                owned = last.owned if last else False
                if item.value != want:
                    before_write(want or clicked is not None)
                    owned = True
                    pending[key] = _Request(item.binding, want)
                    try:
                        item = _write(client, item, want)
                    except Exception as error:
                        if is_display_not_dispatched(error, _CONTROLS):
                            # 尚未交给插件。保留原有归属，下一轮用新目录与当前偏好重新判断。
                            if last is None:
                                pending.pop(key)
                            else:
                                pending[key] = last
                            states[key] = "等待原生插件就绪" if want else "关闭显示待确认"
                            continue
                        states[key] = UNKNOWN
                        result.unconfirmed = True
                        break
                    controls[key] = item
                if not want:
                    pending.pop(key, None)
                    if item.phase != "idle":
                        states[key] = "关闭显示待确认"
                        pending[key] = _Request(item.binding, False)
                    continue
                pending[key] = _Request(item.binding, True, confirmed=True, owned=owned)
                states[key] = _status(item)
            if result.unconfirmed:
                for key in controls.keys() - states.keys():
                    states[key] = UNKNOWN
            check_scope()
            result.controls = tuple(controls.values())
            return result

    def _release_switches(self):
        # 退出时只释放本连接曾经派发过开启的项；手动命令和外部开启的项不归本连接。
        pending, self._switch_requests = self._switch_requests, None
        client = self._client
        if not pending or self._plugins_paused or not client or not client.is_running:
            return
        for key, request in pending.items():
            if not request.present or not request.enabled or not request.owned:
                continue
            try:
                if self._switch_probe and self._switch_probe() is not False:
                    break
                _send(client, key, request.binding, False, timeout=0.65)
            except Exception:
                break
