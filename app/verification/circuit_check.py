"""写 KiCad 文件之前，对照用户原话检查模型交回的电路。

这里只做不需要任何外部工具就能确定的检查：
    用户点名的元件（J1、Q1、D1 through D4）是否都在；
    参考名的字母和元件类型是否对得上（J1 不能是电压源）；
    有没有悬空的引脚；
    有没有两端接在同一个网络上的元件；
    有没有把电源轨和地直接接在一起。

通过这里不等于设计正确。ERC、网表和仿真仍然要由后面的工具来跑。

谁可以调用它：
    app/agent/runner.py。

禁止：
    不调用模型，不运行 KiCad 或 ngspice。
    不修改电路。发现的问题原样交回执行器，由执行器决定要不要再问模型。
"""

from __future__ import annotations

import re

from app.generation.symbols import PARTS
from app.schemas.circuit import Circuit

# 参考名的字母前缀对应的元件类型。只列程序画得出来的那些。
PREFIX_TYPES: dict[str, tuple[str, ...]] = {
    "R": ("resistor",),
    "C": ("capacitor",),
    "L": ("inductor",),
    "D": ("diode", "led"),
    "LED": ("led",),
    "Q": ("npn_transistor",),
    "U": ("voltage_regulator",),
    "J": ("connector",),
    "SW": ("push_button",),
    "BZ": ("buzzer",),
    "V": ("voltage_source",),
}

_PREFIXES = "|".join(sorted(PREFIX_TYPES, key=len, reverse=True))
# 前后不能紧挨着字母、数字或型号里常见的符号，这样 BC547、L7805、1N4007 不会被当成参考名。
_REF = re.compile(rf"(?<![A-Za-z0-9_+\-.])({_PREFIXES})([1-9]\d{{0,2}})(?![A-Za-z0-9_])")
_RANGE = re.compile(
    rf"(?<![A-Za-z0-9_+\-.])({_PREFIXES})([1-9]\d{{0,2}})"
    r"\s*(?:-|–|—|~|to|through|thru|至|到)\s*"
    rf"({_PREFIXES})([1-9]\d{{0,2}})(?![A-Za-z0-9_])"
)


def named_refs(prompt: str) -> list[str]:
    """用户原话里点名的参考名，按出现顺序。D1 through D4 会展开成四个。"""
    found: dict[str, None] = {}
    spans: list[tuple[int, list[str]]] = []
    for match in _RANGE.finditer(prompt):
        prefix, first, other, last = match.group(1), int(match.group(2)), match.group(3), int(match.group(4))
        if prefix == other and first < last <= first + 50:
            spans.append((match.start(), [f"{prefix}{number}" for number in range(first, last + 1)]))
    for match in _REF.finditer(prompt):
        spans.append((match.start(), [match.group(1) + match.group(2)]))
    for _position, refs in sorted(spans, key=lambda item: item[0]):
        for ref in refs:
            found.setdefault(ref, None)
    return list(found)


def check_circuit(prompt: str, circuit: Circuit) -> list[str]:
    """返回发现的问题，每条一句话。空列表表示这些检查都通过。"""
    problems: list[str] = []
    by_ref = {item.ref: item for item in circuit.components}

    missing = [ref for ref in named_refs(prompt) if ref not in by_ref]
    if missing:
        problems.append(
            "需求里点名的元件没有出现在电路里: " + "、".join(missing) + "。每个都要用需求里的参考名画出来，不能省略，也不能换成别的元件"
        )

    for item in circuit.components:
        expected = PREFIX_TYPES.get(item.ref.rstrip("0123456789"))
        if expected and item.type not in expected:
            problems.append(
                f"{item.ref} 被写成了 {item.type}。以 {item.ref.rstrip('0123456789')} 开头的参考名应当是 "
                + " 或 ".join(expected)
            )

    nets = circuit.grouped_nets()
    connected = {endpoint for members in nets for endpoint in members}
    for item in circuit.components:
        part = PARTS[item.type]
        floating = [number for number in part.pins if f"{item.ref}.{number}" not in connected]
        if floating:
            names = "、".join(part.pins[number].name or number for number in floating)
            problems.append(f"{item.ref} 的引脚 {names} 没有接线")

    for members in nets:
        pins_by_ref: dict[str, int] = {}
        for endpoint in members:
            ref = endpoint.split(".", 1)[0]
            pins_by_ref[ref] = pins_by_ref.get(ref, 0) + 1
        for ref, count in sorted(pins_by_ref.items()):
            total = len(PARTS[by_ref[ref].type].pins)
            if total > 1 and count == total:
                problems.append(f"{ref} 的所有引脚接在同一个网络上，它被短路了")
        rails = sorted(
            {
                by_ref[endpoint.split(".", 1)[0]].value
                for endpoint in members
                if PARTS[by_ref[endpoint.split(".", 1)[0]].type].power
            }
        )
        if len(rails) > 1:
            problems.append("这些电源和地被直接接在了一起: " + "、".join(rails))
    return problems
