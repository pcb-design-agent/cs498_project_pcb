"""一份电路的内部表示。这是模型唯一允许产出的设计本体。

KiCad 文件从这里生成，所以原理图和 PCB 使用同一份元件和连接。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.generation.symbols import PARTS, canonical_type


class CircuitError(ValueError):
    """模型交回的电路不符合约定。这是设计内容问题，不是网络故障。"""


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
        for endpoint in members:
            ref, _pin = endpoint.split(".", 1)
            item = self.component(ref)
            if item.type == "ground":
                return item.value
        first = sorted(members)[0]
        ref, pin = first.split(".", 1)
        return f"Net-({ref}-Pad{pin})"

    def net_of(self, endpoint: str) -> str:
        for members in self.grouped_nets():
            if endpoint in members:
                return self.net_name(members)
        ref, pin = endpoint.split(".", 1)
        return f"unconnected-({ref}-Pad{pin})"


def from_dict(data: object) -> Circuit:
    if not isinstance(data, dict):
        raise CircuitError("电路必须是一个 JSON 对象")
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
    if part_type == "ground":
        # 地符号的 Value 就是 KiCad 里的网络名，统一取参考名里的字母部分。
        letters = ref.rstrip("0123456789").upper()
        value = letters if letters in {"GND", "AGND", "DGND"} else "GND"
    elif not value:
        value = part_type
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
    if text.upper() in {"GND", "AGND", "DGND"}:
        return f"{text.upper()}.1"
    if "." not in text:
        raise CircuitError(f"端点要写成 参考名.引脚，收到的是 {text!r}")
    ref, _pin = text.rsplit(".", 1)
    if ref not in by_ref and ref.upper() not in {"GND", "AGND", "DGND"}:
        raise CircuitError(f"连接使用了不存在的元件 {ref}")
    if ref.upper() in {"GND", "AGND", "DGND"} and ref not in by_ref:
        return f"{ref.upper()}.1"
    return text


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
    if pin in part.pins:
        number = pin
    elif pin.upper() in part.aliases:
        number = part.aliases[pin.upper()]
    elif pin in part.aliases:
        number = part.aliases[pin]
    else:
        raise CircuitError(f"{ref} 没有引脚 {pin}")
    return f"{ref}.{number}"


def _net_token(name: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in name.strip())
    return cleaned or "NET"
