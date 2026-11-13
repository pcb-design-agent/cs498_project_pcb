"""一份电路的内部表示。这是模型唯一允许产出的设计本体。

KiCad 文件从这里生成，所以原理图和 PCB 使用同一份元件和连接。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.generation.symbols import PARTS, canonical_type


class CircuitError(ValueError):
    """模型交回的电路不符合约定。这是设计内容问题，不是网络故障。"""


class UnsupportedRequest(CircuitError):
    """需求里有目前画不出来的元件。再问模型一次也解决不了。"""

    def __init__(self, items: list[str]) -> None:
        super().__init__("需求里有目前画不出来的元件: " + "；".join(items))
        self.items = items


@dataclass
class Component:
    ref: str
    type: str
    value: str

    def to_dict(self) -> dict:
        return {"ref": self.ref, "type": self.type, "value": self.value}


@dataclass
class Circuit:
    components: list[Component]
    connections: list[tuple[str, str]]
    outputs: dict[str, str]

    def to_dict(self) -> dict:
        return {
            "components": [item.to_dict() for item in self.components],
            "connections": [list(pair) for pair in self.connections],
            "outputs": dict(self.outputs),
        }

    def component(self, ref: str) -> Component:
        for item in self.components:
            if item.ref == ref:
                return item
        raise CircuitError(f"连接使用了不存在的元件 {ref}")

    def grouped_nets(self) -> list[set[str]]:
        parent = {endpoint: endpoint for pair in self.connections for endpoint in pair}

        def find(endpoint: str) -> str:
            while parent[endpoint] != endpoint:
                parent[endpoint] = parent[parent[endpoint]]
                endpoint = parent[endpoint]
            return endpoint

        for left, right in self.connections:
            parent[find(right)] = find(left)
        groups: dict[str, set[str]] = {}
        for endpoint in parent:
            groups.setdefault(find(endpoint), set()).add(endpoint)
        return list(groups.values())

    def net_name(self, members: set[str]) -> str:
        for name, endpoint in self.outputs.items():
            if endpoint in members:
                return _net_token(name)
        for endpoint in sorted(members):
            ref, _pin = endpoint.split(".", 1)
            item = self.component(ref)
            if PARTS[item.type].power:
                return item.value
        # 没有名字的网络，KiCad 用其中一个引脚来命名：有功能名的引脚优先，再按字母顺序。
        names = [self._pin_net_name(endpoint) for endpoint in members]
        return min(names, key=lambda name: ("-Pad" in name, name))

    def _pin_net_name(self, endpoint: str) -> str:
        ref, pin = endpoint.split(".", 1)
        name = PARTS[self.component(ref).type].pins[pin].name
        return f"Net-({ref}-{name})" if name else f"Net-({ref}-Pad{pin})"

    def net_of(self, endpoint: str) -> str:
        for members in self.grouped_nets():
            if endpoint in members:
                return self.net_name(members)
        ref, pin = endpoint.split(".", 1)
        name = PARTS[self.component(ref).type].pins[pin].name
        if name:
            return f"unconnected-({ref}-{name}-Pad{pin})"
        return f"unconnected-({ref}-Pad{pin})"


def from_dict(data: object) -> Circuit:
    if not isinstance(data, dict):
        raise CircuitError("电路必须是一个 JSON 对象")
    unsupported = [str(item).strip() for item in data.get("unsupported") or [] if str(item).strip()]
    if unsupported:
        raise UnsupportedRequest(unsupported)
    raw_components = data.get("components")
    raw_connections = data.get("connections", [])
    raw_outputs = data.get("outputs") or []
    if isinstance(raw_outputs, dict):
        output_items = raw_outputs.items()
    elif isinstance(raw_outputs, list):
        output_items = []
        for item in raw_outputs:
            if not isinstance(item, dict) or "name" not in item or "pin" not in item:
                raise CircuitError(f"输出节点必须包含 name 和 pin: {item!r}")
            output_items.append((item["name"], item["pin"]))
    else:
        raise CircuitError("outputs 必须是数组")
    if not isinstance(raw_components, list) or not raw_components:
        raise CircuitError("电路至少要有一个元件")
    if not isinstance(raw_connections, list):
        raise CircuitError("connections 必须是数组")

    components = [_component(item) for item in raw_components]
    _unique_refs(components)
    by_ref = {item.ref: item for item in components}
    connections = [_connection(item, by_ref) for item in raw_connections]
    _ensure_ground_symbols(components, connections)
    by_ref = {item.ref: item for item in components}
    connections = [(_canonicalize(left, by_ref), _canonicalize(right, by_ref)) for left, right in connections]
    outputs = {
        _net_token(str(name)): _canonicalize(str(endpoint), by_ref)
        for name, endpoint in output_items
    }
    _give_refs_a_number(components, connections, outputs)
    return Circuit(components, connections, outputs)


def _give_refs_a_number(
    components: list[Component],
    connections: list[tuple[str, str]],
    outputs: dict[str, str],
) -> None:
    """KiCad 只把末尾带数字的参考名当成已经编号。GND 会变成 GND1。"""
    used = {item.ref for item in components}
    mapping: dict[str, str] = {}
    for item in components:
        if item.ref[-1].isdigit():
            continue
        number = 1
        while f"{item.ref}{number}" in used:
            number += 1
        renamed = f"{item.ref}{number}"
        used.add(renamed)
        mapping[item.ref] = renamed
        item.ref = renamed
    if not mapping:
        return

    def rename(endpoint: str) -> str:
        ref, pin = endpoint.split(".", 1)
        return f"{mapping.get(ref, ref)}.{pin}"

    connections[:] = [(rename(left), rename(right)) for left, right in connections]
    for name, endpoint in list(outputs.items()):
        outputs[name] = rename(endpoint)


def _component(item: object) -> Component:
    if not isinstance(item, dict):
        raise CircuitError("每个元件必须是对象")
    ref = str(item.get("ref", "")).strip()
    raw_type = str(item.get("type", "")).strip()
    value = str(item.get("value", "")).strip()
    if not ref or any(ch in ref for ch in ' \t."'):
        raise CircuitError(f"元件参考名不合法: {ref!r}")
    part_type = canonical_type(raw_type)
    if not part_type:
        allowed = ", ".join(PARTS)
        raise CircuitError(f"不支持的元件类型 {raw_type!r}。目前可以画: {allowed}")
    part = PARTS[part_type]
    if part_type == "ground":
        # 地符号的 Value 就是 KiCad 里的网络名，统一取参考名里的字母部分。
        letters = ref.rstrip("0123456789").upper()
        value = letters if letters in {"GND", "AGND", "DGND"} else "GND"
    elif part_type == "power":
        # 电源轨符号的 Value 也是网络名，必须由模型写明，例如 VCC、+5V。
        if not value:
            raise CircuitError(f"电源符号 {ref} 的 value 要写网络名，例如 VCC 或 +5V")
        value = _net_token(value)
    elif not value:
        value = part_type
    if not part.accepts_value(value):
        raise CircuitError(
            f"{ref} 的型号写的是 {value!r}。{part_type} 目前只有这些型号的引脚表: {part.value_hint}。"
            "别的型号引脚顺序可能不同，不能套用"
        )
    return Component(ref, part_type, value)


def _unique_refs(components: list[Component]) -> None:
    seen: set[str] = set()
    for item in components:
        if item.ref in seen:
            raise CircuitError(f"参考名重复: {item.ref}")
        seen.add(item.ref)


def _connection(item: object, by_ref: dict[str, Component]) -> tuple[str, str]:
    if isinstance(item, dict):
        pair = [item.get("a"), item.get("b")]
    elif isinstance(item, list) and len(item) == 2:
        pair = item
    else:
        raise CircuitError(f"连接必须是两个端点: {item!r}")
    left, right = (_endpoint(pair[0], by_ref), _endpoint(pair[1], by_ref))
    if left == right:
        raise CircuitError(f"连接的两端相同: {left}")
    return left, right


def _endpoint(token: object, by_ref: dict[str, Component]) -> str:
    text = str(token).strip()
    if "." not in text:
        return _bare_endpoint(text, by_ref)
    ref, _pin = text.rsplit(".", 1)
    if ref in by_ref:
        return text
    # 地可以不先声明元件。GND.1 会在后面补上地符号。
    if ref.upper() in {"GND", "AGND", "DGND"}:
        return f"{ref.upper()}.1"
    raise CircuitError(f"连接使用了不存在的元件 {ref}")


def _bare_endpoint(text: str, by_ref: dict[str, Component]) -> str:
    """没有写引脚时，只有地和单引脚元件能确定接到哪。

    提示里的参考名例子是 GND1，地又允许写成 GND。模型因此常把端点写成 GND1，
    而不是 GND1.1。GND1 若已经是地元件，就接到它的唯一引脚；否则收成 GND。
    """
    component = _component_named(text, by_ref)
    if component is not None:
        pins = PARTS[component.type].pins
        if len(pins) == 1:
            return f"{component.ref}.{next(iter(pins))}"
        raise CircuitError(f"端点要写成 参考名.引脚，收到的是 {text!r}")
    ground = _ground_name(text)
    if ground is not None:
        return f"{ground}.1"
    raise CircuitError(f"端点要写成 参考名.引脚，收到的是 {text!r}")


def _component_named(text: str, by_ref: dict[str, Component]) -> Component | None:
    if text in by_ref:
        return by_ref[text]
    matches = [item for ref, item in by_ref.items() if ref.upper() == text.upper()]
    if len(matches) == 1:
        return matches[0]
    return None


def _ground_name(text: str) -> str | None:
    """GND、GND1、AGND2 都表示那一种地。编号只是参考名后缀，网络名仍是 GND。"""
    letters = text.rstrip("0123456789")
    if letters.upper() not in {"GND", "AGND", "DGND"}:
        return None
    if text[len(letters):] and not text[len(letters):].isdigit():
        return None
    return letters.upper()


def _ensure_ground_symbols(components: list[Component], connections: list[tuple[str, str]]) -> None:
    present = {item.ref for item in components}
    for left, right in connections:
        for endpoint in (left, right):
            ref = endpoint.split(".", 1)[0]
            if ref in {"GND", "AGND", "DGND"} and ref not in present:
                components.append(Component(ref, "ground", ref))
                present.add(ref)


def _canonicalize(endpoint: str, by_ref: dict[str, Component]) -> str:
    ref, pin = endpoint.rsplit(".", 1)
    if ref not in by_ref:
        raise CircuitError(f"连接使用了不存在的元件 {ref}")
    part = PARTS[by_ref[ref].type]
    if pin in part.pins and not part.named_pins_only:
        number = pin
    elif pin.upper() in part.aliases:
        number = part.aliases[pin.upper()]
    elif pin in part.aliases:
        number = part.aliases[pin]
    else:
        allowed = "、".join(part.model_pin_names())
        raise CircuitError(f"{ref} 没有引脚 {pin}。{by_ref[ref].type} 的引脚要写成: {allowed}")
    return f"{ref}.{number}"


def _net_token(name: str) -> str:
    # + 留着，这样 +5V、+12V 这样的电源名不会变成 _5V。
    cleaned = "".join(ch if ch.isalnum() or ch in {"_", "-", "+"} else "_" for ch in name.strip())
    return cleaned or "NET"
