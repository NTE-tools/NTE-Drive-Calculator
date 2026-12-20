# 展示复合显示设置、轮盘和由当前原生插件声明的交互卡片。
from itertools import pairwise

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QCheckBox, QFrame, QHBoxLayout, QLabel, QMessageBox, QScrollArea, QVBoxLayout, QWidget,
)

from src.app.theme import theme_color
from src.features.plugins.control_card import ControlCard, ToggleSwitch, card_layout, confirm_action
from src.ui.common.enum_text import ui_enum_text
from src.ui.common.text_catalog import TextActionButton, plain_label, plain_tooltip, resolve_text_catalog


def _section_key(group):
    return group if group in ("display", "training") else "other"


class PluginsPage(QWidget):
    def __init__(self, *, service, request_apply, show_detection, quick_wheel=None, parent=None, text_catalog=None):
        super().__init__(parent)
        self.text_catalog = resolve_text_catalog(text_catalog)
        self.service, self.request_apply, self.show_detection = service, request_apply, show_detection
        self.quick_wheel = quick_wheel
        self.cards = {}
        self.option_boxes = {}
        self._option_rows = {}
        self._refresh_pending = False
        self._resume_discovery = False
        self._controls = {}
        self._sections = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = self._scroll = QScrollArea(self)
        scroll.viewport().installEventFilter(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        scroll.setWidget(content)
        outer.addWidget(scroll)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)
        hint = plain_label(resolve_text_catalog(text_catalog).render('ui.plugins.init.hint'))
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{theme_color('#c9d1d9')}")
        layout.addWidget(hint)
        tr = self.text_catalog.render

        def section(key):
            label = plain_label(tr(f"plugins.section.{key}"))
            font = label.font()
            font.setBold(True)
            font.setPointSizeF(max(11, font.pointSizeF() + 1))
            label.setFont(font)
            layout.addWidget(label)
            cards = QVBoxLayout()
            cards.setSpacing(14)
            layout.addLayout(cards)
            self._sections[key] = (label, cards)
            return cards

        display = section("display")

        self._add_card(
            display, "cooldown", resolve_text_catalog(text_catalog).render('ui.plugins.init.self'), resolve_text_catalog(text_catalog).render('ui.plugins.init.self_2'),
            (),
        )
        self._add_card(
            display, "enemy_bars", resolve_text_catalog(text_catalog).render('ui.plugins.init.self_3'), resolve_text_catalog(text_catalog).render('ui.plugins.init.self_4'),
            # 敌人状态使用现有总开关，不能将已退休的 ready_cue 当成第三种数值。
            (("hp", "血量"), ("unbalance", "倾陷")),
        )

        self.visibility_toggle, self.visibility_badge, _ = self._add_card(
            display, "visibility", tr("plugins.visibility.title"), tr("plugins.visibility.description"),
            (("anti_fade", tr("plugins.visibility.anti_fade")), ("hide_uid", tr("plugins.visibility.hide_uid"))),
        )

        training = section("training")
        if quick_wheel is not None:
            self.wheel_toggle, self.wheel_badge, wheel_layout = self._add_card(
                training, "quick_wheel", resolve_text_catalog(text_catalog).render('ui.plugins.init.wheel_badge_wheel_layout'),
                resolve_text_catalog(text_catalog).render('ui.plugins.init.wheel_badge_wheel_layout_2'), (),
                on_toggle=self._toggle_wheel,
            )
            self.wheel_status = plain_label()
            self.wheel_status.setTextFormat(Qt.PlainText)
            self.wheel_status.setWordWrap(True)
            self.wheel_status.setStyleSheet(f"color:{theme_color('#8b949e')};font-size:12px")
            wheel_layout.insertWidget(1, self.wheel_status)
            quick_wheel.changed.connect(self._refresh_wheel)
            self._refresh_wheel()

        section("other")
        self._managed_rows = {key: layout.count() for key, (_, layout) in self._sections.items()}

        self.notice = plain_label(resolve_text_catalog(text_catalog).render('ui.plugins.init.notice'))
        self.notice.setObjectName("pluginPageNotice")
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet(f"color:{theme_color('#8b949e')};font-size:12px")
        layout.addWidget(self.notice)

        actions = QHBoxLayout()
        self.refresh_button = TextActionButton(resolve_text_catalog(text_catalog).render('ui.plugins.init.refresh_button'))
        self.refresh_button.clicked.connect(self._request_refresh)
        self.environment_button = TextActionButton(resolve_text_catalog(text_catalog).render('home.page.build_home_page.check'))
        self.environment_button.clicked.connect(self.show_detection)
        actions.addWidget(self.refresh_button)
        actions.addWidget(self.environment_button)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addStretch()
        self.refresh()

    def _toggle_wheel(self, enabled):
        try:
            self.quick_wheel.set_enabled(enabled)
        except (OSError, RuntimeError, ValueError) as error:
            QMessageBox.warning(self, resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.plugins.init.wheel_badge_wheel_layout'), ui_enum_text(self.text_catalog, str(error)))
        self._refresh_wheel()

    def _refresh_wheel(self):
        if self.quick_wheel is None:
            return
        self.wheel_toggle.blockSignals(True)
        self.wheel_toggle.setChecked(self.quick_wheel.enabled)
        self.wheel_toggle.setText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.plugins.refresh_wheel.wheel_toggle') if self.quick_wheel.enabled else resolve_text_catalog(getattr(self, 'text_catalog', None)).render('teams.graduation.state.closed'))
        self.wheel_toggle.blockSignals(False)
        self.wheel_toggle.setEnabled(self.service.policy.allowed("native_load") or self.quick_wheel.enabled)
        text, tone = self._wheel_status_presentation(self.quick_wheel.status, self.quick_wheel.enabled)
        self._set_badge(self.wheel_badge, text, tone, self.quick_wheel.status, self.text_catalog)
        self.wheel_status.setText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.plugins.refresh_wheel.wheel_status', owned_count=f'{self.quick_wheel.owned_count}'))

    @staticmethod
    def _wheel_status_presentation(raw: str, checked: bool) -> tuple[str, str]:
        # 偏好与后验状态分开：关闭请求尚未确认时，不能因开关已关就显示成功。
        if raw == "关闭待确认" or "停用未确认" in raw:
            return "关闭待确认", "warning"
        if not checked and raw in {"未开启", "已关闭"}:
            return "已关闭", "neutral"
        if checked and raw in {"由 DPS Toolkit 控制", "DPS 运行中，插件已暂停", "等待检测 DPS 状态"}:
            return raw, "warning"
        if checked and raw == "已启用":
            return "已启用", "success"
        if checked and raw == "请按住 Tab":
            return raw, "active"
        if checked and raw == "等待可操作场景":
            return "等待进入可操作场景", "active"
        if raw == "正在启用":
            return "正在启用", "active"
        if raw.startswith(("等待", "账号已切换")):
            return "等待就绪", "warning"
        if raw.startswith("连接已恢复"):
            return "正在恢复", "active"
        return "状态异常", "error"

    def _add_card(self, layout, key: str, title: str, description: str, fields, *, on_toggle=None):
        frame = QFrame()
        card, row, status = card_layout(frame, title, description)
        toggle = ToggleSwitch()
        toggle.setObjectName(f"plugin_{key}")
        toggle.setAccessibleName(title)
        toggle.setAccessibleDescription(description)
        if on_toggle is None:
            toggle.toggled.connect(lambda enabled, key=key: self._update(**{key: enabled}))
        else:
            toggle.toggled.connect(on_toggle)
        row.addWidget(toggle)
        options = QHBoxLayout()
        options.setSpacing(24)
        boxes = {}
        for field, text in fields:
            box = QCheckBox(ui_enum_text(self.text_catalog, text))
            box.toggled.connect(lambda enabled, field=field: self._update(**{field: enabled}))
            options.addWidget(box)
            boxes[field] = box
        options.addStretch()
        if fields:
            card.addLayout(options)
            self._option_rows[key] = options
        # 轮盘由独立 controller 管理，不登记成 HUD 设置字段，也不参与 HUD 的刷新和提交。
        if on_toggle is None:
            self.cards[key] = toggle, status
            self.option_boxes[key] = boxes
        layout.addWidget(frame)
        return toggle, status, card

    @staticmethod
    def _status_presentation(raw: str, checked: bool) -> tuple[str, str]:
        if raw in {"显示未确认", "由 DPS Toolkit 控制", "DPS 运行中，插件已暂停", "等待检测 DPS 状态"}:
            return raw, "warning"
        if not checked:
            if raw == "关闭显示待确认":
                return "正在关闭", "active"
            if raw == "关闭显示未确认，等待连接恢复":
                return "关闭待确认", "warning"
            return "已关闭", "neutral"
        if raw == "等待游戏":
            return "等待启动游戏", "warning"
        if raw == "等待原生插件就绪":
            return raw, "active"
        if raw == "运行中":
            return "显示中", "success"
        if raw == "等待可操作场景":
            return "等待进入可操作场景", "active"
        if raw == "设置已保存，等待应用":
            return "正在应用", "active"
        if raw == "未启用":
            return "等待连接", "active"
        if raw in {"当前模式不可启用", "连接已暂停"}:
            return raw, "warning"
        if "不支持" in raw or "更新配套" in raw or "需要更新" in raw:
            return "组件需更新", "error"
        if "失败" in raw or raw:
            return "连接异常", "error"
        return "等待连接", "active"

    @staticmethod
    def _set_badge(status: QLabel, text: str, tone: str, detail: str, catalog=None) -> None:
        # 状态判定用服务原文；只有展示文字经目录投影，原文不同于标签时作为诊断提示保留。
        label = ui_enum_text(catalog, text)
        status.setText(label)
        if not status.accessibleName():
            status.setWordWrap(status.fontMetrics().horizontalAdvance(label) > 160)
        if detail and detail != text:
            status.setToolTip(plain_tooltip(ui_enum_text(catalog, detail)))
        elif not status.accessibleName():
            status.setToolTip("")
        if status.property("tone") != tone:
            status.setProperty("tone", tone)
            status.style().unpolish(status)
            status.style().polish(status)

    def discover(self):
        """从插件页入口发起一次发现，只把请求交给已有的后台应用任务。"""
        self.service.request_discovery()
        self.request_apply()
        self.refresh()

    def hideEvent(self, event):
        super().hideEvent(event)
        # 离开页面后后台可释放仅用于发现的连接，既有战报、同步和开关仍由各自的会话持有。
        if self.service.release_discovery():
            self._resume_discovery = event.spontaneous() or not self.window().isVisible()
            if not QApplication.closingDown():
                self.request_apply()

    def showEvent(self, event):
        super().showEvent(event)
        # 托盘恢复不会重新走侧栏导航，需恢复上次可见页面的发现请求。
        if self._resume_discovery:
            self._resume_discovery = False
            self.discover()

    def _retire(self, group, widget):
        self._sections[group][1].removeWidget(widget)
        widget.setEnabled(False)
        widget.hide()
        for child in widget.findChildren(QWidget):
            child.setObjectName("")
        widget.deleteLater()

    def _reconcile(self, controls):
        # 仅展示当前目录明确列出的控件；空目录仍保留 HUD、隐藏处理和轮盘。
        incoming = {item.key: item for item in controls}
        changed = False
        for key, card in tuple(self._controls.items()):
            if key not in incoming or not card.control.same_control(incoming[key]):
                self._retire(_section_key(card.control.group), card)
                del self._controls[key]
                changed = True

        # 只重建声明或绑定发生变化的行，保留其它行的焦点、下拉选项和数字草稿。
        for group, (_, layout) in self._sections.items():
            start = self._managed_rows[group]
            items = (item for item in controls if _section_key(item.group) == group)
            for index, item in enumerate(items, start):
                card = self._controls.get(item.key)
                if card is None:
                    card = ControlCard(item, self.text_catalog)
                    card.submitted.connect(self._submit_control)
                    for widget in card.focus_order:
                        widget.installEventFilter(self)
                    self._controls[item.key] = card
                if layout.indexOf(card) != index:
                    layout.insertWidget(index, card)
                    changed = True
        for heading, layout in self._sections.values():
            heading.setVisible(layout.count() > 0)
        if changed:
            self._set_control_order()

    def _set_control_order(self):
        # 控件可能在页面显示后加入，Qt 默认会把新控件排到末尾，需与视觉顺序对齐。
        order = []
        for _, layout in self._sections.values():
            for index in range(layout.count()):
                frame = layout.itemAt(index).widget()
                if isinstance(frame, ControlCard):
                    order.extend(frame.focus_order)
                else:
                    order.extend(frame.findChildren(QCheckBox))
        order.extend((self.refresh_button, self.environment_button))
        for before, after in pairwise(order):
            QWidget.setTabOrder(before, after)

    def _arrange_options(self, width):
        # 语言补丁可以使两个子项的总宽度超过卡片。切换排列方向，保留完整选项文字。
        for key, row in self._option_rows.items():
            boxes = self.option_boxes[key].values()
            frame = row.parentWidget()
            margins = (self._scroll.widget().layout().contentsMargins()
                       + frame.contentsMargins() + frame.layout().contentsMargins())
            required = sum(box.sizeHint().width() for box in boxes) + 24 * (len(boxes) - 1)
            stacked = required > width - margins.left() - margins.right()
            row.setDirection(QBoxLayout.TopToBottom if stacked else QBoxLayout.LeftToRight)
            row.setSpacing(7 if stacked else 24)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Resize and watched is self._scroll.viewport():
            self._arrange_options(event.size().width())
        elif event.type() == QEvent.FocusIn:
            self._scroll.ensureWidgetVisible(watched)
        return super().eventFilter(watched, event)

    def _submit_control(self, card, value):
        item = card.control
        if self._controls.get(item.key) is not card:
            return
        if item.kind == "action" and not confirm_action(self, item, self.text_catalog):
            return
        # 确认期间插件可重载、被接管或退出，绝不能把点击应用到新的同名卡片。
        if self._controls.get(item.key) is not card or not self.service.can_update_control(item.key):
            self.refresh()
            return
        try:
            self.service.update_control(item.key, value, binding=item.binding)
        except (OSError, ValueError, KeyError) as error:
            QMessageBox.warning(self, self.text_catalog.render("ui.plugins.update.qmessagebox"),
                                ui_enum_text(self.text_catalog, str(error)))
        else:
            self.request_apply()
        self.refresh()

    def _refresh_controls(self):
        controls = self.service.controls
        self._reconcile(controls)
        for item in controls:
            card = self._controls[item.key]
            try:
                editable = self.service.can_update_control(item.key)
                raw = self.service.status_for(item.key)
                value = self.service.control_value(item.key)
            except KeyError:
                # 读取这一版目录时后台可能已发布新一版。下一次刷新会对齐。
                card.setEnabled(False)
                continue
            if self.service.controls is not controls:
                card.setEnabled(False)
                continue
            card.setEnabled(True)
            card.sync(item, value=value, editable=editable, raw_status=raw)
            if item.kind == "toggle" and raw == "等待应用":
                text, tone = self.text_catalog.render("plugins.controls.confirming"), "active"
            elif item.kind == "toggle" and raw == "显示未确认":
                # 只有已重新读到可操作的状态，才允许用户根据当前值再次决定。
                message = ("plugins.controls.unconfirmed_change" if editable and item.phase != "fault"
                           else "plugins.controls.unconfirmed_state")
                text, tone = self.text_catalog.render(message), "warning"
            elif item.kind == "toggle" and raw == "关闭显示待确认":
                text, tone = self.text_catalog.render("plugins.badge.closing_unconfirmed"), "active"
            elif item.kind == "toggle" and raw == "等待原生插件就绪":
                text, tone = raw, "active"
            elif raw == "运行中" and item.kind == "toggle" and value:
                text, tone = self.text_catalog.render("plugins.badge.enabled"), "success"
            elif raw in {"已就绪", "已受理"}:
                text, tone = raw, "success"
            elif raw in {"等待应用", "游戏内已启用"} or (item.waiting and raw == item.waiting):
                text, tone = raw, "active"
            else:
                text, tone = self._status_presentation(raw, item.kind != "toggle" or value)
            self._set_badge(card.status, text, tone, raw, self.text_catalog)

    def refresh(self, result=None):
        self._refresh_controls()
        self._refresh_wheel()
        # 各卡分别读取后验状态；设置已开不代表已显示，模式降级后仍允许关闭已开的卡。
        allowed = self.service.policy.allowed("native_load")
        settings = self.service.settings
        for key, (toggle, status) in self.cards.items():
            checked = getattr(settings, key)
            raw_status = self.service.status_for(key)
            toggle.blockSignals(True)
            toggle.setChecked(checked)
            caption = "ui.plugins.refresh_wheel.wheel_toggle" if checked else "teams.graduation.state.closed"
            toggle.setText(self.text_catalog.render(caption))
            editable = key != "visibility" or not self.service.pause_reason
            if not editable:
                raw_status = self.service.pause_reason
            has_options = (key == "cooldown" or
                           (settings.hp or settings.unbalance if key == "enemy_bars"
                            else settings.anti_fade or settings.hide_uid))
            toggle.setEnabled(editable and (checked or (allowed and has_options)))
            toggle.blockSignals(False)
            text, tone = self._status_presentation(raw_status, checked)
            if key == "visibility" and raw_status == "运行中" and checked:
                text = self.text_catalog.render("plugins.status.running")
            self._set_badge(status, text, tone, raw_status, self.text_catalog)
            for field, box in self.option_boxes[key].items():
                box.blockSignals(True)
                box.setChecked(getattr(settings, field))
                box.setEnabled(editable and allowed)
                box.blockSignals(False)

        active_statuses = [
            self.service.status_for(key) for key in self.cards
            if getattr(settings, key)
        ]
        known_statuses = {
            "", "未启用", "等待游戏", "运行中", "等待可操作场景", "等待原生插件就绪",
            "设置已保存，等待应用", "当前模式不可启用", "连接已暂停", "由 DPS Toolkit 控制",
            "DPS 运行中，插件已暂停", "等待检测 DPS 状态",
        }
        self.notice.setText(
            ui_enum_text(self.text_catalog, self.service.load_error)
            or ui_enum_text(self.text_catalog, self.service.discovery_error)
            or ui_enum_text(self.text_catalog, next((status for status in active_statuses if status not in known_statuses), ""))
            or (resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.plugins.init.notice') if allowed else
                resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.plugins.refresh.notice'))
        )
        if result is not None and self._refresh_pending:
            self._refresh_pending = False
            self.refresh_button.setText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.plugins.init.refresh_button'))
            self.refresh_button.setEnabled(True)

    def _request_refresh(self) -> None:
        if self._refresh_pending:
            return
        self._refresh_pending = True
        self.refresh_button.setText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.plugins.request_refresh.refresh_button'))
        self.refresh_button.setEnabled(False)
        self.discover()

    def _update(self, **changes):
        # 总开关不写子项；取消最后一项只关闭对应卡。
        for master, fields in (("enemy_bars", ("hp", "unbalance")), ("visibility", ("anti_fade", "hide_uid"))):
            if changes.keys() & set(fields) and not any(
                    changes.get(field, getattr(self.service.settings, field)) for field in fields):
                changes[master] = False
        try:
            self.service.update(**changes)
        except (PermissionError, OSError, ValueError) as error:
            QMessageBox.warning(self, resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.plugins.update.qmessagebox'), ui_enum_text(self.text_catalog, str(error)))
        else:
            self.request_apply()
        self.refresh()
