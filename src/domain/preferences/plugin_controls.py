# 校验配套客户端可展示的控件投影，原生命令和表单动作不进入 Calc。
from dataclasses import dataclass, replace
import re


# 控件身份由插件域和声明中的局部键共同组成。
_KEY = re.compile(r"(?:combat|user|training)\.[a-z][a-z0-9_]{0,39}")
_LIFECYCLES = {
    "toggle": "restore", "integer": "manual", "choice": "manual", "action": "manual", "status": "observe",
}
_FIELDS = {"key", "kind", "group", "title", "description", "lifecycle", "binding", "value", "phase"}
_INVALID = "invalid plugin control catalog"


# 共享组件仍可声明这些控件，Calc 不展示、恢复偏好或派发写入。
_EXCLUDED = frozenset({
    "combat.demo_console", "combat.sync_demo", "user.decompose_select", "user.equip_preset",
})


def _valid_wire_key(value) -> bool:
    return isinstance(value, str) and _KEY.fullmatch(value) is not None


def is_dynamic_key(value) -> bool:
    return _valid_wire_key(value) and value not in _EXCLUDED


def _text(value, limit):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or not value.isprintable() or "<" in value or ">" in value):
        raise ValueError(_INVALID)
    return value


def _integer(value):
    if type(value) is not int or not 0 <= value <= 2_147_483_647:
        raise ValueError(_INVALID)
    return value


def _choices(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 32:
        raise ValueError(_INVALID)
    options = []
    for option in raw:
        if not isinstance(option, dict) or set(option) != {"value", "label"}:
            raise ValueError(_INVALID)
        options.append((_integer(option["value"]), _text(option["label"], 48)))
    if len({key for key, _ in options}) != len(options):
        raise ValueError(_INVALID)
    return tuple(options)


@dataclass(frozen=True)
class PluginControl:
    key: str
    kind: str
    group: str
    title: str
    description: str
    lifecycle: str
    binding: str
    value: bool | int | str | None
    phase: str
    waiting: str = ""
    minimum: int | None = None
    maximum: int | None = None
    choices: tuple[tuple[int, str], ...] = ()

    def accepts(self, value) -> bool:
        if self.kind == "toggle":
            return type(value) is bool
        if self.kind == "integer":
            return type(value) is int and self.minimum <= value <= self.maximum
        if self.kind == "choice":
            return type(value) is int and any(n == value for n, _ in self.choices)
        return self.kind == "action" and value is True

    def same_control(self, other) -> bool:
        # 同一实例的回执只允许改变值和生效阶段，绑定、范围和控件语义不能换掉。
        return self == replace(other, value=self.value, phase=self.phase)


def _read_control(row) -> PluginControl:
    if not isinstance(row, dict) or not _FIELDS <= row.keys():
        raise ValueError(_INVALID)
    key, kind = row["key"], row["kind"]
    if not isinstance(kind, str) or kind not in _LIFECYCLES or row["lifecycle"] != _LIFECYCLES[kind]:
        raise ValueError(_INVALID)
    if not _valid_wire_key(key):
        raise ValueError(_INVALID)
    if row["phase"] not in ("active", "idle", "waiting", "fault") or row["group"] not in (
            "training", "replay", "interaction", "display"):
        raise ValueError(_INVALID)
    extra = {"integer": {"min", "max"}, "choice": {"choices"}}.get(kind, set())
    if row.keys() - {"waiting"} != _FIELDS | extra:
        raise ValueError(_INVALID)
    control = PluginControl(
        key=key, kind=kind, group=row["group"], title=_text(row["title"], 48),
        description=_text(row["description"], 200), lifecycle=row["lifecycle"],
        binding=_text(row["binding"], 256), value=row["value"], phase=row["phase"],
        waiting=_text(row["waiting"], 48) if "waiting" in row else "",
        minimum=_integer(row["min"]) if kind == "integer" else None,
        maximum=_integer(row["max"]) if kind == "integer" else None,
        choices=_choices(row["choices"]) if kind == "choice" else (),
    )
    if kind == "status":
        _text(control.value, 100)
    elif (control.value is not None if kind == "action" else not control.accepts(control.value)):
        raise ValueError(_INVALID)
    return control


def parse_control_catalog(reply) -> tuple[PluginControl, ...]:
    if (not isinstance(reply, dict) or set(reply) != {"version", "managed", "controls"}
            or type(reply["version"]) is not int or reply["version"] != 1):
        raise ValueError(_INVALID)
    managed = reply["managed"]
    if (not isinstance(managed, list) or len(managed) > 3
            or any(key not in ("hud", "visibility", "quick_wheel") for key in managed)
            or len(set(managed)) != len(managed)):
        raise ValueError(_INVALID)
    if not isinstance(reply["controls"], list) or len(reply["controls"]) > 48:
        raise ValueError(_INVALID)
    controls = tuple(_read_control(row) for row in reply["controls"])
    if len({item.key for item in controls}) != len(controls):
        raise ValueError(_INVALID)
    return tuple(item for item in controls if is_dynamic_key(item.key))
