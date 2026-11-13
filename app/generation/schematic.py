"""把结构化电路写成 KiCad 10 能打开的原理图。

画法：
    元件排成一行。两脚元件横着放，引脚朝左右；三极管和稳压器不旋转，
    它们有朝上或朝下的引脚。相邻元件正对的引脚用一条直线连。
    其他网络从元件上方或下方的干线走，每个引脚用一条竖线接到干线。
    引脚背对干线时，先横着绕到元件旁边的空列，再竖着走。
    地网络走最下面的干线，电源轨走最上面的干线，符号直接挂在干线上。
    每个引脚、每个绕行都占用自己的一列，所以不同网络的导线只会交叉，不会重合。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.generation.sexp import num, quote, uid
from app.generation.symbols import PARTS, POWER_FLAG, PartGeom
from app.schemas.circuit import Circuit

_SCH_VERSION = 20260101
_ROW_Y = 50.8
_FIRST_X = 38.1
_SPACING = 25.4
_TRUNK_GAP = 7.62
# 绕行用的空列离元件中心的距离。比任何引脚都靠外，又不到相邻元件的一半间距。
_ESCAPE = 10.16
# PWR_FLAG 统一放在所有元件左边的这一列。
_FLAG_X = _FIRST_X - 20.32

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
    # 自动加上的 PWR_FLAG 的位置。
    flags: list[Point]


def write_schematic(circuit: Circuit, path: Path) -> None:
    sheet_uuid = uid()
    drawing = _layout(circuit)
    paper = _fit_page(drawing)
    lines = [
        "(kicad_sch",
        f"\t(version {_SCH_VERSION})",
        '\t(generator "cs498_pcb_agent")',
        '\t(generator_version "10.0")',
        f"\t(uuid {quote(sheet_uuid)})",
        f"\t(paper {quote(paper)})",
        "\t(lib_symbols",
    ]
    seen: set[str] = set()
    for component in circuit.components:
        part = PARTS[component.type]
        if part.lib_id not in seen:
            seen.add(part.lib_id)
            lines.append(_lib_symbol(part))
    if drawing.flags:
        lines.append(_lib_symbol(POWER_FLAG))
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
        lines.append(
            _instance(
                PARTS[component.type],
                component.ref,
                component.value,
                drawing.placements[component.ref],
                sheet_uuid,
            )
        )
    for index, point in enumerate(drawing.flags, start=1):
        placement = _Placement(point[0], point[1], 0)
        lines.append(_instance(POWER_FLAG, f"FLG{index}", "PWR_FLAG", placement, sheet_uuid))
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
    flags: list[Point] = []

    # 先画普通网络，再画电源轨，最后画地：电源轨落在最上面，地落在最下面。
    plain: list[tuple[set[str], str]] = []
    rails: list[tuple[set[str], str]] = []
    grounds: list[tuple[set[str], str]] = []
    for members in nets:
        kinds = {circuit.component(_ref_of(item)).type for item in members}
        if "ground" in kinds:
            grounds.append((members, "below"))
        elif "power" in kinds:
            rails.append((members, "above"))
        else:
            plain.append((members, ""))

    # 网络里只有电源输入引脚、没有电源输出引脚时，ERC 会报「电源引脚没有被驱动」。
    # 电从连接器或电源符号进来的电路都是这样，画图的人会在这里放一个 PWR_FLAG。
    driven = {circuit.net_name(members) for members in nets if _has_pin_type(circuit, members, "power_out")}
    flagged: set[str] = set()
    above = 0
    below = 0
    for members, side in plain + rails + grounds:
        name = circuit.net_name(members)
        needs_flag = (
            _has_pin_type(circuit, members, "power_in") and name not in driven and name not in flagged
        )
        if not side:
            pins = _pin_points(circuit, members, placements)
            if len(pins) < 2:
                continue
            if not needs_flag and _facing_pair(circuit, members, placements):
                segments.append(_sorted(pins[0], pins[1]))
                midpoint = (round((pins[0][0] + pins[1][0]) / 2, 4), pins[0][1])
                _name_net(circuit, members, labels, midpoint, 0)
                continue
            facings = _facings(circuit, members)
            side = "below" if "down" in facings and "up" not in facings else "above"
        if side == "above":
            above += 1
            trunk_y = _ROW_Y - _TRUNK_GAP * above - 2.54
        else:
            below += 1
            trunk_y = _ROW_Y + _TRUNK_GAP * below + 2.54
        symbols = [
            _ref_of(item) for item in sorted(members) if PARTS[circuit.component(_ref_of(item)).type].power
        ]
        xs, anchor = _route(circuit, members, placements, side, trunk_y, segments, junctions)
        if not xs:
            for index, ref in enumerate(symbols):
                placements[ref] = _Placement(_FIRST_X + index * _SPACING, trunk_y, 0)
            continue
        _name_net(circuit, members, labels, anchor, 90 if side == "above" else 270)
        for index, ref in enumerate(symbols):
            gx = xs[index % len(xs)]
            placements[ref] = _Placement(gx, trunk_y, 0)
            junctions.append((gx, trunk_y))
        if needs_flag:
            flagged.add(name)
            segments.append(((_FLAG_X, trunk_y), (xs[0], trunk_y)))
            junctions.append((xs[0], trunk_y))
            flags.append((_FLAG_X, trunk_y))
    # 没有接线的电源符号也要有位置，否则写不出文件。
    for index, component in enumerate(circuit.components):
        placements.setdefault(component.ref, _Placement(_FIRST_X + index * _SPACING, _ROW_Y + 45.72, 0))
    junctions = _needed_junctions(segments, junctions, circuit, placements)
    return _Drawing(placements, segments, junctions, labels, flags)


_PAPERS = (("A4", 297.0, 210.0), ("A3", 420.0, 297.0), ("A2", 594.0, 420.0), ("A1", 841.0, 594.0), ("A0", 1189.0, 841.0))
_TOP_MARGIN = 20.32
_PAGE_MARGIN = 20.32


def _fit_page(drawing: _Drawing) -> str:
    """干线多了会顶出纸的上边，元件多了会排出右边。把图整体下移，再挑一张放得下的纸。"""
    xs = [placement.x for placement in drawing.placements.values()]
    ys = [placement.y for placement in drawing.placements.values()]
    for start, end in drawing.segments:
        xs.extend((start[0], end[0]))
        ys.extend((start[1], end[1]))
    if not ys:
        return "A4"
    shift = 0.0
    while min(ys) + shift < _TOP_MARGIN:
        shift += 2.54
    if shift:

        def moved(point: Point) -> Point:
            return (point[0], round(point[1] + shift, 4))

        for placement in drawing.placements.values():
            placement.y = round(placement.y + shift, 4)
        drawing.segments[:] = [(moved(start), moved(end)) for start, end in drawing.segments]
        drawing.junctions[:] = [moved(point) for point in drawing.junctions]
        drawing.flags[:] = [moved(point) for point in drawing.flags]
        for name, (point, angle) in list(drawing.labels.items()):
            drawing.labels[name] = (moved(point), angle)
    width = max(xs) + _PAGE_MARGIN
    height = max(ys) + shift + _PAGE_MARGIN
    for name, paper_width, paper_height in _PAPERS:
        if width <= paper_width and height <= paper_height:
            return name
    return _PAPERS[-1][0]


def _ref_of(endpoint: str) -> str:
    return endpoint.split(".", 1)[0]


def _has_pin_type(circuit: Circuit, members: set[str], etype: str) -> bool:
    for item in members:
        ref, number = item.split(".", 1)
        if PARTS[circuit.component(ref).type].pins[number].etype == etype:
            return True
    return False


def _facing(part: PartGeom, number: str) -> str:
    """引脚的接线端朝哪边。横放的两脚元件朝左右，往上往下都能走。"""
    if not part.upright:
        return "side"
    angle = part.pins[number].angle
    if angle == 270:
        return "up"
    if angle == 90:
        return "down"
    return "side"


def _facings(circuit: Circuit, members: set[str]) -> set[str]:
    found = set()
    for item in members:
        ref, number = item.split(".", 1)
        part = PARTS[circuit.component(ref).type]
        if not part.power:
            found.add(_facing(part, number))
    return found


def _side_pin(part: PartGeom, angle: int) -> str | None:
    """不旋转的元件上，朝左 (angle 0) 或朝右 (angle 180) 的那个引脚。"""
    for pin in part.pins.values():
        if pin.angle == angle:
            return pin.number
    return None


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
    """按串联顺序排一行。进入的引脚放左边，离开的引脚放右边。

    一条链走到头以后，从还没摆的元件里再起一条链，直到全部摆完。
    """
    parts = [item for item in circuit.components if not PARTS[item.type].power]
    order: list[tuple[str, int]] = []
    placed: set[str] = set()
    while len(placed) < len(parts):
        remaining = [item for item in parts if item.ref not in placed]
        start = _chain_start(remaining, first=not placed)
        part = PARTS[start.type]
        pins = list(part.pins)
        if part.upright:
            rotation, exit_pin = 0, _side_pin(part, 180)
        elif start.type in _SOURCES:
            # 电源和输入连接器放在最左边，第一个引脚朝右接进电路。
            rotation, exit_pin = 270, pins[0]
        else:
            rotation, exit_pin = 90, pins[1]
        current = start.ref
        order.append((current, rotation))
        placed.add(current)
        while exit_pin is not None:
            partner = _next_in_chain(circuit, nets, f"{current}.{exit_pin}", placed)
            if partner is None:
                break
            ref, enter_pin = partner
            part = PARTS[circuit.component(ref).type]
            pins = list(part.pins)
            if part.upright:
                rotation, exit_pin = 0, _side_pin(part, 180)
            elif enter_pin == pins[0]:
                rotation, exit_pin = 90, pins[1]
            else:
                rotation, exit_pin = 270, pins[0]
            order.append((ref, rotation))
            placed.add(ref)
            current = ref
    return {
        ref: _Placement(_FIRST_X + index * _SPACING, _ROW_Y, rotation)
        for index, (ref, rotation) in enumerate(order)
    }


_SOURCES = ("voltage_source", "connector")


def _chain_start(remaining: list, first: bool):
    if first:
        for kind in _SOURCES:
            for item in remaining:
                if item.type == kind:
                    return item
    # 三极管和稳压器只能从左边的引脚接进一条链，所以尽量让两脚元件起头。
    for item in remaining:
        if not PARTS[item.type].upright:
            return item
    return remaining[0]


def _next_in_chain(circuit: Circuit, nets: list[set[str]], endpoint: str, placed: set[str]) -> tuple[str, str] | None:
    for members in nets:
        if endpoint not in members:
            continue
        # 串联链到地或电源轨就结束，不从这些网络绕到下一个元件。
        if any(PARTS[circuit.component(_ref_of(item)).type].power for item in members):
            return None
        for item in sorted(members):
            ref, pin = item.split(".", 1)
            if ref in placed:
                continue
            part = PARTS[circuit.component(ref).type]
            if part.upright:
                if pin != _side_pin(part, 0):
                    continue
            elif len(part.pins) != 2:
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


def _route(
    circuit: Circuit,
    members: set[str],
    placements: dict[str, _Placement],
    side: str,
    trunk_y: float,
    segments: list[Segment],
    junctions: list[Point],
) -> tuple[list[float], Point | None]:
    """把一个网络的引脚都接到干线上。返回干线上的接入列，以及可以放标签的一个导线端点。"""
    toward = "up" if side == "above" else "down"
    columns: list[float] = []
    anchor: Point | None = None
    for item in sorted(members):
        ref, number = item.split(".", 1)
        component = circuit.component(ref)
        part = PARTS[component.type]
        if part.power or ref not in placements:
            continue
        point = _world_pin(component.type, number, placements[ref])
        if anchor is None:
            anchor = point
        column = point[0]
        facing = _facing(part, number)
        if facing not in ("side", toward):
            # 引脚背对干线。朝上的引脚从元件右边的空列绕下去，朝下的从左边的空列绕上来。
            column = round(placements[ref].x + (_ESCAPE if facing == "up" else -_ESCAPE), 4)
            segments.append(_sorted(point, (column, point[1])))
        segments.append(_sorted((column, point[1]), (column, trunk_y)))
        columns.append(column)
    xs = sorted(set(columns))
    for left, right in zip(xs, xs[1:]):
        segments.append(((left, trunk_y), (right, trunk_y)))
    for x in xs[1:-1]:
        junctions.append((x, trunk_y))
    return xs, anchor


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
        if PARTS[component.type].power or ref not in placements:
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
    # 稳压器把引脚名写在方框里面。别的元件形状已经说明了引脚，名字只留在网表里。
    pin_names = "(pin_names (offset 0.254))" if part.show_pin_names else "(pin_names (offset 0) (hide yes))"
    return f"""\t\t(symbol {quote(part.lib_id)}{power}
\t\t\t(pin_numbers (hide {hide}))
\t\t\t{pin_names}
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
    length = 0 if power else pin.length
    hidden = "\n\t\t\t\t\t(hide yes)" if power else ""
    return f"""\t\t\t\t(pin {pin.etype} line
\t\t\t\t\t(at {num(pin.x)} {num(pin.y)} {num(pin.angle)})
\t\t\t\t\t(length {num(length)}){hidden}
\t\t\t\t\t(name {quote(pin.name)} (effects (font (size 1.27 1.27))))
\t\t\t\t\t(number {quote(pin.number)} (effects (font (size 1.27 1.27))))
\t\t\t\t)"""


def _instance(part: PartGeom, ref: str, value_text: str, placement: _Placement, sheet_uuid: str) -> str:
    symbol_uuid = uid()
    pins = "\n".join(
        f"\t\t(pin {quote(pin.number)} (uuid {quote(uid())}))" for pin in part.pins.values()
    )
    shown_ref = "#" + ref if part.power else ref
    flag = "no" if not part.on_board else "yes"
    if part.power or part.upright:
        # 不旋转的符号，文字放在各自元件指定的位置，避开朝上朝下的引脚。
        ref_x, ref_y = placement.x + part.ref_at[0], placement.y + part.ref_at[1]
        value_x, value_y = placement.x + part.value_at[0], placement.y + part.value_at[1]
        reference = _field("Reference", shown_ref, ref_x, ref_y, 0, hide=part.power, justify=part.text_justify)
        value = _field("Value", value_text, value_x, value_y, 0, justify=part.text_justify)
    else:
        # 字段角度是相对符号而言的。符号转了 90 或 270 度时，字段也要写 90 才能横着显示。
        text_angle = 90 if placement.rotation in (90, 270) else 0
        reference = _field("Reference", shown_ref, placement.x, placement.y - 3.81, text_angle)
        value = _field("Value", value_text, placement.x, placement.y + 3.81, text_angle)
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


def _field(
    name: str,
    value: str,
    x: float,
    y: float,
    angle: float,
    hide: bool = False,
    justify: str = "",
) -> str:
    hidden = "\n\t\t\t(hide yes)" if hide else ""
    justified = f" (justify {justify})" if justify else ""
    return f"""\t\t(property {quote(name)} {quote(value)}
\t\t\t(at {num(x)} {num(y)} {num(angle)}){hidden}
\t\t\t(show_name no)
\t\t\t(do_not_autoplace no)
\t\t\t(effects (font (size 1.27 1.27)){justified})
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
