"""把结构化电路写成 KiCad 10 能打开的原理图。

画法：
    元件按串联顺序排成一行，引脚朝左右。相邻元件正对的引脚用一条直线连。
    其他网络从元件上方或下方的干线走，每个引脚用一条竖线接到干线。
    地网络走最下面的干线，地符号直接挂在干线上。
    导线不会穿过任何元件的身体。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.generation.sexp import num, quote, uid
from app.generation.symbols import PARTS, PartGeom
from app.schemas.circuit import Circuit

_SCH_VERSION = 20260101
_ROW_Y = 50.8
_FIRST_X = 38.1
_SPACING = 25.4
_TRUNK_GAP = 7.62

Point = tuple[float, float]
Segment = tuple[Point, Point]


@dataclass
class _Placement:
    x: float
    y: float
    rotation: int


@dataclass
class _Drawing:
    placements: dict[str, _Placement]
    segments: list[Segment]
    junctions: list[Point]
    # 输出名 -> (锚点, 文字方向)。锚点必须落在该网络的导线上。
    labels: dict[str, tuple[Point, int]]


def write_schematic(circuit: Circuit, path: Path) -> None:
    sheet_uuid = uid()
    drawing = _layout(circuit)
    lines = [
        "(kicad_sch",
        f"\t(version {_SCH_VERSION})",
        '\t(generator "cs498_pcb_agent")',
        '\t(generator_version "10.0")',
        f"\t(uuid {quote(sheet_uuid)})",
        '\t(paper "A4")',
        "\t(lib_symbols",
    ]
    seen: set[str] = set()
    for component in circuit.components:
        part = PARTS[component.type]
        if part.lib_id not in seen:
            seen.add(part.lib_id)
            lines.append(_lib_symbol(part))
    lines.append("\t)")
    for point in drawing.junctions:
        lines.append(
            "\t(junction\n"
            f"\t\t(at {num(point[0])} {num(point[1])})\n"
            "\t\t(diameter 0)\n"
            "\t\t(color 0 0 0 0)\n"
            f"\t\t(uuid {quote(uid())})\n"
            "\t)"
        )
    for start, end in drawing.segments:
        lines.append(
            "\t(wire\n"
            "\t\t(pts\n"
            f"\t\t\t(xy {num(start[0])} {num(start[1])}) (xy {num(end[0])} {num(end[1])})\n"
            "\t\t)\n"
            "\t\t(stroke (width 0) (type default))\n"
            f"\t\t(uuid {quote(uid())})\n"
            "\t)"
        )
    lines.extend(_labels(drawing.labels))
    for component in circuit.components:
        lines.append(_instance(circuit, component.ref, drawing.placements[component.ref], sheet_uuid))
    lines.extend(
        [
            "\t(sheet_instances",
            '\t\t(path "/"',
            '\t\t\t(page "1")',
            "\t\t)",
            "\t)",
            "\t(embedded_fonts no)",
            ")",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------------- 摆放


def _layout(circuit: Circuit) -> _Drawing:
    nets = circuit.grouped_nets()
    placements = _place_row(circuit, nets)
    segments: list[Segment] = []
    junctions: list[Point] = []
    labels: dict[str, tuple[Point, int]] = {}
    above = 0
    below = 0
    ground_nets = []
    for members in nets:
        if any(circuit.component(item.split(".", 1)[0]).type == "ground" for item in members):
            ground_nets.append(members)
            continue
        pins = _pin_points(circuit, members, placements)
        if len(pins) < 2:
            continue
        if _facing_pair(circuit, members, placements):
            segments.append(_sorted(pins[0], pins[1]))
            midpoint = (round((pins[0][0] + pins[1][0]) / 2, 4), pins[0][1])
            _name_net(circuit, members, labels, midpoint, 0)
            continue
        above += 1
        trunk_y = _ROW_Y - _TRUNK_GAP * above - 2.54
        _trunk(pins, trunk_y, segments, junctions)
        _name_net(circuit, members, labels, pins[0], 90)
    for members in ground_nets:
        pins = _pin_points(circuit, members, placements)
        grounds = [item.split(".", 1)[0] for item in members if circuit.component(item.split(".", 1)[0]).type == "ground"]
        trunk_y = _ROW_Y + _TRUNK_GAP * (below + 1) + 2.54
        below += 1
        if not pins:
            for index, ref in enumerate(grounds):
                placements[ref] = _Placement(_FIRST_X + index * _SPACING, trunk_y, 0)
            continue
        xs = sorted({point[0] for point in pins})
        _trunk(pins, trunk_y, segments, junctions)
        _name_net(circuit, members, labels, pins[0], 270)
        for index, ref in enumerate(grounds):
            gx = xs[index % len(xs)]
            placements[ref] = _Placement(gx, trunk_y, 0)
            junctions.append((gx, trunk_y))
    junctions = _needed_junctions(segments, junctions, circuit, placements)
    return _Drawing(placements, segments, junctions, labels)


def _name_net(
    circuit: Circuit,
    members: set[str],
    labels: dict[str, tuple[Point, int]],
    anchor: Point,
    angle: int,
) -> None:
    for name, endpoint in circuit.outputs.items():
        if endpoint in members:
            labels[name] = (anchor, angle)


def _place_row(circuit: Circuit, nets: list[set[str]]) -> dict[str, _Placement]:
    """按串联顺序排一行。进入的引脚放左边，离开的引脚放右边。"""
    parts = [item for item in circuit.components if item.type != "ground"]
    order: list[tuple[str, int]] = []
    placed: set[str] = set()
    start = next((item for item in parts if item.type == "voltage_source"), parts[0] if parts else None)
    if start is None:
        return {}
    current = start.ref
    first_pins = list(PARTS[start.type].pins)
    exit_pin = first_pins[0]
    order.append((current, 270))
    placed.add(current)
    while True:
        partner = _next_in_chain(circuit, nets, f"{current}.{exit_pin}", placed)
        if partner is None:
            break
        ref, enter_pin = partner
        pins = list(PARTS[circuit.component(ref).type].pins)
        rotation = 90 if enter_pin == pins[0] else 270
        order.append((ref, rotation))
        placed.add(ref)
        current = ref
        exit_pin = pins[1] if enter_pin == pins[0] else pins[0]
    for item in parts:
        if item.ref not in placed:
            order.append((item.ref, 90))
    return {
        ref: _Placement(_FIRST_X + index * _SPACING, _ROW_Y, rotation)
        for index, (ref, rotation) in enumerate(order)
    }


def _next_in_chain(circuit: Circuit, nets: list[set[str]], endpoint: str, placed: set[str]) -> tuple[str, str] | None:
    for members in nets:
        if endpoint not in members:
            continue
        # 串联链到地就结束，不从地网络绕到下一个元件。
        if any(circuit.component(item.split(".", 1)[0]).type == "ground" for item in members):
            return None
        for item in sorted(members):
            ref, pin = item.split(".", 1)
            if ref in placed:
                continue
            component = circuit.component(ref)
            if component.type == "ground" or len(PARTS[component.type].pins) != 2:
                continue
            return ref, pin
    return None


def _facing_pair(circuit: Circuit, members: set[str], placements: dict[str, _Placement]) -> bool:
    """两个引脚在同一行、彼此正对、中间没有别的元件时，可以直接连一条线。"""
    items = sorted(members)
    if len(items) != 2:
        return False
    points = []
    centers = []
    for item in items:
        ref, number = item.split(".", 1)
        if ref not in placements:
            return False
        points.append(_world_pin(circuit.component(ref).type, number, placements[ref]))
        centers.append(placements[ref].x)
    (ax, ay), (bx, by) = points
    if ay != by or ay != _ROW_Y:
        return False
    if centers[0] > centers[1]:
        (ax, ay), (bx, by) = (bx, by), (ax, ay)
        centers.reverse()
    if not (ax > centers[0] and bx < centers[1]):
        return False
    for placement in placements.values():
        if centers[0] < placement.x < centers[1]:
            return False
    return True


def _trunk(pins: list[Point], trunk_y: float, segments: list[Segment], junctions: list[Point]) -> None:
    xs = sorted({point[0] for point in pins})
    for point in pins:
        segments.append(_sorted(point, (point[0], trunk_y)))
    for left, right in zip(xs, xs[1:]):
        segments.append(_sorted((left, trunk_y), (right, trunk_y)))
    for x in xs[1:-1]:
        junctions.append((x, trunk_y))


def _needed_junctions(
    segments: list[Segment],
    candidates: list[Point],
    circuit: Circuit,
    placements: dict[str, _Placement],
) -> list[Point]:
    count: dict[Point, int] = {}
    for start, end in segments:
        count[start] = count.get(start, 0) + 1
        count[end] = count.get(end, 0) + 1
    for component in circuit.components:
        for number in PARTS[component.type].pins:
            point = _world_pin(component.type, number, placements[component.ref])
            count[point] = count.get(point, 0) + 1
    return sorted({point for point in candidates if count.get(point, 0) >= 3})


def _pin_points(circuit: Circuit, members: set[str], placements: dict[str, _Placement]) -> list[Point]:
    points = []
    for item in sorted(members):
        ref, number = item.split(".", 1)
        component = circuit.component(ref)
        if component.type == "ground" or ref not in placements:
            continue
        points.append(_world_pin(component.type, number, placements[ref]))
    return list(dict.fromkeys(points))


def _world_pin(part_type: str, number: str, placement: _Placement) -> Point:
    pin = PARTS[part_type].pins[number]
    x, y = _rotate(pin.x, pin.y, placement.rotation)
    return (round(placement.x + x, 4), round(placement.y + y, 4))


def _rotate(x: float, y: float, degrees: int) -> tuple[float, float]:
    # 符号库 y 向上，原理图 y 向下；KiCad 的旋转角按逆时针计。
    dx, dy = x, -y
    for _ in range((degrees // 90) % 4):
        dx, dy = dy, -dx
    return dx, dy


def _sorted(a: Point, b: Point) -> Segment:
    return (a, b) if a <= b else (b, a)


# ---------------------------------------------------------------- 文本输出


def _lib_symbol(part: PartGeom) -> str:
    hide = "yes" if part.hide_pin_numbers else "no"
    short = part.lib_id.split(":")[-1]
    power = "\n\t\t\t(power)" if part.power else ""
    properties = "\n".join(
        [
            _lib_property("Reference", "#" + short if part.power else short, 0, 2.54, 0, part.power),
            _lib_property("Value", short, 0, -3.81, 0, False),
            _lib_property("Footprint", part.footprint, 0, 0, 0, True),
            _lib_property("Datasheet", "", 0, 0, 0, True),
            _lib_property("Description", part.type_name, 0, 0, 0, True),
        ]
    )
    pins = "\n".join(_lib_pin(pin, part.power) for pin in part.pins.values())
    drawings = "\n".join("\t\t\t\t" + item for item in part.drawings)
    return f"""\t\t(symbol {quote(part.lib_id)}{power}
\t\t\t(pin_numbers (hide {hide}))
\t\t\t(pin_names (offset 0))
\t\t\t(exclude_from_sim no)
\t\t\t(in_bom {"no" if not part.on_board else "yes"})
\t\t\t(on_board {"no" if not part.on_board else "yes"})
\t\t\t(in_pos_files yes)
\t\t\t(duplicate_pin_numbers_are_jumpers no)
{properties}
\t\t\t(symbol "{short}_0_1"
{drawings}
\t\t\t)
\t\t\t(symbol "{short}_1_1"
{pins}
\t\t\t)
\t\t\t(embedded_fonts no)
\t\t)"""


def _lib_property(name: str, value: str, x: float, y: float, angle: float, hide: bool) -> str:
    hidden = "\n\t\t\t\t(hide yes)" if hide else ""
    return f"""\t\t\t(property {quote(name)} {quote(value)}
\t\t\t\t(at {num(x)} {num(y)} {num(angle)})
\t\t\t\t(show_name no)
\t\t\t\t(do_not_autoplace no){hidden}
\t\t\t\t(effects (font (size 1.27 1.27)))
\t\t\t)"""


def _lib_pin(pin, power: bool) -> str:
    length = 0 if power else 1.27
    hidden = "\n\t\t\t\t\t(hide yes)" if power else ""
    return f"""\t\t\t\t(pin {pin.etype} line
\t\t\t\t\t(at {num(pin.x)} {num(pin.y)} {num(pin.angle)})
\t\t\t\t\t(length {num(length)}){hidden}
\t\t\t\t\t(name "" (effects (font (size 1.27 1.27))))
\t\t\t\t\t(number {quote(pin.number)} (effects (font (size 1.27 1.27))))
\t\t\t\t)"""


def _instance(circuit: Circuit, ref: str, placement: _Placement, sheet_uuid: str) -> str:
    component = circuit.component(ref)
    part = PARTS[component.type]
    symbol_uuid = uid()
    pins = "\n".join(
        f"\t\t(pin {quote(pin.number)} (uuid {quote(uid())}))" for pin in part.pins.values()
    )
    shown_ref = "#" + ref if part.power else ref
    flag = "no" if not part.on_board else "yes"
    # 字段角度是相对符号而言的。符号转了 90 或 270 度时，字段也要写 90 才能横着显示。
    text_angle = 90 if placement.rotation in (90, 270) else 0
    if part.power:
        reference = _field("Reference", shown_ref, placement.x, placement.y - 2.54, text_angle, hide=True)
        value = _field("Value", component.value, placement.x, placement.y + 4.445, text_angle)
    else:
        reference = _field("Reference", shown_ref, placement.x, placement.y - 3.81, text_angle)
        value = _field("Value", component.value, placement.x, placement.y + 3.81, text_angle)
    return f"""\t(symbol
\t\t(lib_id {quote(part.lib_id)})
\t\t(at {num(placement.x)} {num(placement.y)} {placement.rotation})
\t\t(unit 1)
\t\t(body_style 1)
\t\t(exclude_from_sim no)
\t\t(in_bom {flag})
\t\t(on_board {flag})
\t\t(in_pos_files yes)
\t\t(dnp no)
\t\t(uuid {quote(symbol_uuid)})
{reference}
{value}
{_field("Footprint", part.footprint, placement.x, placement.y, 0, hide=True)}
{_field("Datasheet", "", placement.x, placement.y, 0, hide=True)}
{_field("Description", "", placement.x, placement.y, 0, hide=True)}
{pins}
\t\t(instances
\t\t\t(project "design"
\t\t\t\t(path {quote("/" + sheet_uuid)}
\t\t\t\t\t(reference {quote(shown_ref)})
\t\t\t\t\t(unit 1)
\t\t\t\t)
\t\t\t)
\t\t)
\t)"""


def _field(name: str, value: str, x: float, y: float, angle: float, hide: bool = False) -> str:
    hidden = "\n\t\t\t(hide yes)" if hide else ""
    return f"""\t\t(property {quote(name)} {quote(value)}
\t\t\t(at {num(x)} {num(y)} {num(angle)}){hidden}
\t\t\t(show_name no)
\t\t\t(do_not_autoplace no)
\t\t\t(effects (font (size 1.27 1.27)))
\t\t)"""


def _labels(labels: dict[str, tuple[Point, int]]) -> list[str]:
    # 用全局标签，这样 KiCad 里的网络名就是输出名本身，和 PCB 里写的一致。
    lines = []
    for name, (point, angle) in labels.items():
        justify = "right" if angle == 180 else "left"
        lines.append(
            f"\t(global_label {quote(name)}\n"
            "\t\t(shape passive)\n"
            f"\t\t(at {num(point[0])} {num(point[1])} {angle})\n"
            f"\t\t(effects (font (size 1.27 1.27)) (justify {justify}))\n"
            f"\t\t(uuid {quote(uid())})\n"
            f'\t\t(property "Intersheetrefs" "${{INTERSHEET_REFS}}"\n'
            f"\t\t\t(at {num(point[0])} {num(point[1])} 0)\n"
            "\t\t\t(hide yes)\n"
            "\t\t\t(effects (font (size 1.27 1.27)))\n"
            "\t\t)\n"
            "\t)"
        )
    return lines
