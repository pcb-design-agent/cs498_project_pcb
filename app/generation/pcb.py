"""把同一份结构化电路写成 KiCad 10 能打开的 PCB。

这一步只摆放封装并写上网名。铜皮走线还没有生成。
"""

from __future__ import annotations

from pathlib import Path

from app.generation.sexp import num, quote, uid
from app.generation.symbols import PARTS
from app.schemas.circuit import Circuit

_PCB_VERSION = 20260206
_ROW_X = 20.0
_ROW_Y = 20.0
_GAP = 6.8


def write_pcb(circuit: Circuit, path: Path) -> None:
    lines = [
        "(kicad_pcb",
        f"\t(version {_PCB_VERSION})",
        '\t(generator "cs498_pcb_agent")',
        '\t(generator_version "10.0")',
        "\t(general",
        "\t\t(thickness 1.6)",
        "\t\t(legacy_teardrops no)",
        "\t)",
        '\t(paper "A4")',
        _layers(),
    ]
    # 电压源、地和电源符号只存在于原理图里，板上没有它们的封装。
    on_board = [item for item in circuit.components if PARTS[item.type].on_board]
    # 封装从左到右排成一行，外框之间留 _GAP。0805 的间距因此正好是 10 mm。
    cursor = _ROW_X - 1.6
    top, bottom = -0.9, 0.9
    for component in on_board:
        left_edge, part_top, right_edge, part_bottom = PARTS[component.type].outline
        x = cursor - left_edge
        lines.append(_footprint(circuit, component.ref, x, _ROW_Y))
        cursor = x + right_edge + _GAP
        top = min(top, part_top)
        bottom = max(bottom, part_bottom)
    left = _ROW_X - 12
    right = max(cursor - _GAP, _ROW_X + 1.6) + 10.4
    lines.extend(_edge(left, _ROW_Y + top - 11.1, right, _ROW_Y + bottom + 11.1))
    lines.append("\t(embedded_fonts no)")
    lines.append(")")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def _layers() -> str:
    rows = [
        (0, "F.Cu", "signal", "top_layer"),
        (2, "B.Cu", "signal", "bottom_layer"),
        (9, "F.Adhes", "user", "F.Adhesive"),
        (11, "B.Adhes", "user", "B.Adhesive"),
        (13, "F.Paste", "user", None),
        (15, "B.Paste", "user", None),
        (5, "F.SilkS", "user", "F.Silkscreen"),
        (7, "B.SilkS", "user", "B.Silkscreen"),
        (1, "F.Mask", "user", None),
        (3, "B.Mask", "user", None),
        (17, "Dwgs.User", "user", "User.Drawings"),
        (19, "Cmts.User", "user", "User.Comments"),
        (21, "Eco1.User", "user", "User.Eco1"),
        (23, "Eco2.User", "user", "User.Eco2"),
        (25, "Edge.Cuts", "user", None),
        (27, "Margin", "user", None),
        (31, "F.CrtYd", "user", "F.Courtyard"),
        (29, "B.CrtYd", "user", "B.Courtyard"),
        (35, "F.Fab", "user", None),
        (33, "B.Fab", "user", None),
    ]
    body = []
    for number, name, kind, alias in rows:
        if alias:
            body.append(f'\t\t({number} {quote(name)} {kind} {quote(alias)})')
        else:
            body.append(f'\t\t({number} {quote(name)} {kind})')
    return "\t(layers\n" + "\n".join(body) + "\n\t)"


def _footprint(circuit: Circuit, ref: str, x: float, y: float) -> str:
    component = circuit.component(ref)
    part = PARTS[component.type]
    through_hole = part.drill > 0
    pads = []
    seen: set[str] = set()
    for pad in part.pads:
        pin = part.pins[pad.number]
        net = circuit.net_of(f"{ref}.{pad.number}")
        if through_hole:
            # 通孔封装的 1 脚用方焊盘，和 KiCad 自带封装的习惯一致。
            shape = "rect" if pad.number == "1" and pad.number not in seen else "oval"
            kind = f"thru_hole {shape}"
            drill = f"\t\t\t(drill {num(part.drill)})\n"
            layers = '\t\t\t(layers "*.Cu" "*.Mask")\n'
        else:
            kind = "smd rect"
            drill = ""
            layers = '\t\t\t(layers "F.Cu" "F.Mask" "F.Paste")\n'
        seen.add(pad.number)
        # KiCad 10 把引脚功能写成「名字_编号」，例如 E_3、IN_1。
        function = f"\t\t\t(pinfunction {quote(pin.name + '_' + pin.number)})\n" if pin.name else ""
        pads.append(
            "\t\t(pad "
            f"{quote(pad.number)} {kind}\n"
            f"\t\t\t(at {num(pad.x)} {num(pad.y)})\n"
            f"\t\t\t(size {num(part.pad_size[0])} {num(part.pad_size[1])})\n"
            f"{drill}"
            f"{layers}"
            f"\t\t\t(net {quote(net)})\n"
            f"{function}"
            f"\t\t\t(pintype {quote(pin.etype)})\n"
            f"\t\t\t(uuid {quote(uid())})\n"
            "\t\t)"
        )
    pin_list = " ".join(quote(pin.number) for pin in part.pins.values())
    left, top, right, bottom = part.outline
    middle = (left + right) / 2
    return f"""\t(footprint {quote(part.footprint)}
\t\t(layer "F.Cu")
\t\t(uuid {quote(uid())})
\t\t(at {num(x)} {num(y)})
\t\t(descr {quote(component.value)})
{_property("Reference", ref, middle, top - 1.3, "F.SilkS")}
{_property("Value", component.value, middle, bottom + 1.3, "F.Fab")}
\t\t(units
\t\t\t(unit
\t\t\t\t(name "A")
\t\t\t\t(pins {pin_list})
\t\t\t)
\t\t)
\t\t(attr {"through_hole" if through_hole else "smd"})
\t\t(duplicate_pad_numbers_are_jumpers no)
\t\t(fp_rect
\t\t\t(start {num(left)} {num(top)})
\t\t\t(end {num(right)} {num(bottom)})
\t\t\t(stroke (width 0.12) (type solid))
\t\t\t(fill no)
\t\t\t(layer "F.SilkS")
\t\t\t(uuid {quote(uid())})
\t\t)
{chr(10).join(pads)}
\t\t(embedded_fonts no)
\t)"""


def _property(name: str, value: str, x: float, y: float, layer: str) -> str:
    return f"""\t\t(property {quote(name)} {quote(value)}
\t\t\t(at {num(x)} {num(y)} 0)
\t\t\t(layer {quote(layer)})
\t\t\t(uuid {quote(uid())})
\t\t\t(effects (font (size 1 1) (thickness 0.15)))
\t\t)"""


def _edge(left: float, top: float, right: float, bottom: float) -> list[str]:
    corners = [
        (left, top, right, top),
        (right, top, right, bottom),
        (right, bottom, left, bottom),
        (left, bottom, left, top),
    ]
    lines = []
    for x1, y1, x2, y2 in corners:
        lines.append(
            "\t(gr_line\n"
            f"\t\t(start {num(x1)} {num(y1)})\n"
            f"\t\t(end {num(x2)} {num(y2)})\n"
            "\t\t(stroke (width 0.1) (type solid))\n"
            '\t\t(layer "Edge.Cuts")\n'
            f"\t\t(uuid {quote(uid())})\n"
            "\t)"
        )
    return lines
