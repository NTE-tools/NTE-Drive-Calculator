# 在规则页顶部同步总量、驱动保留百分比与额外保护开关。
from src.ui.common.text_catalog import ElidedTextLabel, plain_label, plain_tooltip, resolve_text_catalog
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QCheckBox, QGridLayout, QHBoxLayout, QPushButton, QVBoxLayout, QWidget
from src.app.theme import themed_style
from src.ui.common.widgets import NoWheelSpinBox
from src.domain.equipment.warehouse.drive_retention import drive_percent, mapped_percent

from src.domain.equipment.warehouse.intelligent_rules import preserve_origin


class IntelligentBudgetBar(QWidget):
    def __init__(self, rules, changed, parent=None, *, advice=lambda: None, text_catalog=None):
        super().__init__(parent)
        self.text_catalog = resolve_text_catalog(text_catalog)
        self.rules, self.changed = rules, changed
        self.advice = advice
        self.current_rule = None
        self.grade_rule = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        line = QGridLayout()
        label = ElidedTextLabel(resolve_text_catalog(text_catalog).render('ui.equipment_management.init.label'))
        self.amount = NoWheelSpinBox()
        self.amount.setKeyboardTracking(False)
        self.amount.setRange(0, 100000)
        self.amount.setSpecialValueText(resolve_text_catalog(text_catalog).render('ui.equipment_management.init.amount'))
        self.amount.setSuffix(resolve_text_catalog(text_catalog).render('ui.equipment_management.init.amount_2'))
        self.amount.setAccessibleName(resolve_text_catalog(text_catalog).render('ui.equipment_management.init.amount_3'))
        self.amount.setMinimumWidth(150)
        label.setBuddy(self.amount)
        grade_label = ElidedTextLabel(resolve_text_catalog(text_catalog).render('ui.equipment_management.init.grade_label'))
        text = self.text_catalog.render
        self.grade = NoWheelSpinBox()
        self.grade.setMinimumWidth(78)
        self.grade.setRange(0, 100)
        self.grade.setSuffix("%")
        self.grade.setKeyboardTracking(False)
        self.grade.setAccessibleName(text("ui.equipment_management.init.grade_label"))
        grade_label.setBuddy(self.grade)
        self.no_extra = QCheckBox(text("ui.equipment_management.init.grade"))
        self.use_default = QPushButton()
        self.use_default.setAutoDefault(False)
        controls = QWidget()
        row = QHBoxLayout(controls)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.grade, 1)
        row.addWidget(self.use_default)
        row.addWidget(self.no_extra)
        self._fields = label, self.amount, grade_label, controls
        self._field_grid, self._wide = line, None
        self._reflow_fields(self.width() >= 800)
        root.addLayout(line)
        self.hint = plain_label()
        self.hint.setWordWrap(True)
        self.hint.setVisible(False)
        root.addWidget(self.hint)
        self.amount.valueChanged.connect(self._change)
        self.grade.valueChanged.connect(self._change_grade)
        self.no_extra.toggled.connect(self._change_grade)
        self.use_default.clicked.connect(self._restore_default)
        self._apply_style()

    def _reflow_fields(self, wide):
        if self._wide == wide:
            return
        self._wide = wide
        grid = self._field_grid
        while grid.count():
            grid.takeAt(0)
        for column in range(4):
            grid.setColumnStretch(column, 1 if column == 1 or (wide and column == 3) else 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        width = 4 if wide else 2
        for index, field in enumerate(self._fields):
            grid.addWidget(field, index // width, index % width)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, '_fields'):
            # 长译文与窄窗采用两行，不让预算栏撑宽整个规则区并挤走行内动作。
            self._reflow_fields(self.width() >= 800)

    def _apply_style(self):
        style = themed_style(
            "QSpinBox:disabled,QComboBox:disabled{background:#161b22;color:#6e7681;border-color:#30363d;}"
        )
        if self.styleSheet() != style:
            self.setStyleSheet(style)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.StyleChange, QEvent.ApplicationPaletteChange):
            self._apply_style()

    def refresh(self):
        rules = [r for r in self.rules() if r.get("smart_kind") == "future"]
        enabled = [r for r in rules if r.get("enabled")]
        self.current_rule = enabled[0] if len(enabled) == 1 else None
        display = self.current_rule or (rules[0] if len(rules) == 1 else {})
        self.amount.blockSignals(True)
        self.amount.setValue(display.get("target_inventory_size", 1000))
        self.amount.blockSignals(False)
        self.amount.setEnabled(self.current_rule is not None)
        grades = [r for r in self.rules() if r.get("smart_kind") == "grade"]
        active = [r for r in grades if r.get("enabled")]
        self.grade_rule = active[0] if len(active) == 1 else grades[0] if len(grades) == 1 else None
        rule = self.grade_rule
        suggestion = self.advice() or {}
        self.default_percent = mapped_percent(suggestion.get("score"))
        self.grade.blockSignals(True)
        self.no_extra.blockSignals(True)
        self.grade.setValue(drive_percent(rule["grade"]) if rule else 0)
        self.no_extra.setChecked(not active)
        self.grade.blockSignals(False)
        self.no_extra.blockSignals(False)
        self.grade.setEnabled(rule is not None and bool(active))
        self.no_extra.setEnabled(rule is not None)
        self.use_default.setVisible(rule is not None and self.default_percent is not None)
        self.use_default.setEnabled(rule is not None and self.default_percent is not None)
        text = self.text_catalog.render
        help_text = text("ui.rules.summary.kind.grade")
        if self.default_percent is not None:
            self.use_default.setText(text("warehouse.percent.reset", value=self.default_percent))
            self.use_default.setToolTip(plain_tooltip(text("warehouse.percent.mapping",
                score=f"{suggestion['score']:.2f}", value=self.default_percent)))
        elif rule and rule.get("auto_percent"):
            help_text = text("warehouse.percent.fallback") + help_text
        self.grade.setToolTip(plain_tooltip(help_text))
        self.no_extra.setToolTip(plain_tooltip(help_text))
        self.hint.clear()
        self.hint.hide()
        budget = suggestion.get("budget") or {}
        if (budget.get("fits_target") is False and budget.get("target") == self.amount.value()
                and self.current_rule and self.grade.isEnabled() and self.grade.value() <= 80):
            self.hint.setText(text("warehouse.overflow.exceeded", target=budget["target"]))
            self.hint.show()

    def _change(self, value):
        if self.current_rule is None:
            return
        updated = preserve_origin(self.current_rule, {**self.current_rule, "target_inventory_size": value})
        self.current_rule.clear()
        self.current_rule.update(updated)
        self.changed()

    def _restore_default(self):
        if self.default_percent is not None:
            self._write_grade(self.default_percent, enabled=True, automatic=True)

    def _change_grade(self, _value):
        self._write_grade(self.grade.value(), enabled=not self.no_extra.isChecked(), automatic=False)

    def _write_grade(self, percent, *, enabled, automatic):
        if self.grade_rule is None:
            return
        values = {**self.grade_rule, "enabled": enabled, "grade": f"{percent}%"}
        values.pop("auto_percent", None)
        if automatic:
            values["auto_percent"] = True
        updated = preserve_origin(self.grade_rule, values)
        self.grade_rule.clear()
        self.grade_rule.update(updated)
        self.changed()
