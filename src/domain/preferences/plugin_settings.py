# 定义跨账号的显示插件及其不可变选项。
from dataclasses import dataclass, replace

from src.domain.preferences.plugin_controls import is_dynamic_key


@dataclass(frozen=True)
class PluginSettings:
    cooldown: bool = False
    enemy_bars: bool = False
    hp: bool = True
    unbalance: bool = True

    visibility: bool = False
    anti_fade: bool = True
    hide_uid: bool = False

    # 只存按名恢复的布尔偏好。实例绑定、读回结果、手动操作均随进程结束失效。
    dynamic_switches: tuple[tuple[str, bool], ...] = ()

    def switch_payload(self) -> dict[str, bool]:
        return dict(self.dynamic_switches)

    def with_switches(self, changes: dict[str, bool]) -> "PluginSettings":
        if any(type(value) is not bool or not is_dynamic_key(key) for key, value in changes.items()):
            raise ValueError("invalid plugin preference")
        values = self.switch_payload() | changes
        return replace(self, dynamic_switches=tuple(sorted(values.items())))

    @property
    def visibility_enabled(self) -> bool:
        return self.visibility and (self.anti_fade or self.hide_uid)

    def visibility_payload(self) -> dict[str, bool]:
        return {"anti_fade": self.visibility and self.anti_fade, "hide_uid": self.visibility and self.hide_uid}

    def payload(self) -> dict[str, bool]:
        # 原生协议仍携带就绪位，但它随技能显示总开关派生，不再是独立偏好。
        return {"cooldown": self.cooldown, "enemy_bars": self.enemy_bars,
                "hp": self.hp, "unbalance": self.unbalance, "ready_cue": self.cooldown}

    @property
    def enabled(self) -> bool:
        """技能卡独立启用；敌人卡须同时启用且至少选择一种状态栏。"""
        return self.cooldown or (self.enemy_bars and (self.hp or self.unbalance))
