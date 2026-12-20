# 自选弹窗显示译文；提交和暴击上限预览只消费原始选项。
from src.ui.common.widgets import SearchableComboBox


class GearChoiceCombo(SearchableComboBox):
    def _commit_current_item(self, index=None):
        if not self._search_updating and self.currentIndex() >= 0:
            self.setEditText(self.itemText(self.currentIndex()))
            self.lineEdit().selectAll()


def choice_value(combo):
    # 手动清空或编辑后 currentData 可能仍指向旧索引。
    text = combo.currentText().strip()
    if not text:
        return ""
    index = combo.findText(text)
    return combo.itemData(index) if index >= 0 else text
