"""把同一份结构化电路写成 KiCad 10 能打开的 PCB。

这一步只摆放封装并写上网名。铜皮走线还没有生成。
"""

from __future__ import annotations

from pathlib import Path

from app.generation.sexp import num, quote, uid
from app.generation.symbols import PARTS
from app.schemas.circuit import Circuit

_PCB_VERSION = 20260206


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
    # 电压源和地只存在于原理图里，板上没有它们的封装。
    on_board = [item for item in circuit.components if PARTS[item.type].on_board]
    xs: list[float] = [20.0]
    for index, component in enumerate(on_board):
        x = 20 + index * 10
        y = 20
        xs.append(x)
        lines.append(_footprint(circuit, component.ref, x, y))
    left = min(xs) - 12
    right = max(xs) + 12
    lines.extend(_edge(left, 8, right, 32))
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
    pads = []
    for pin in part.pins.values():
        net = circuit.net_of(f"{ref}.{pin.number}")
        pads.append(
            "\t\t(pad "
            f"{quote(pin.number)} smd rect\n"
            f"\t\t\t(at {num(pin.pad_x)} {num(pin.pad_y)})\n"
            "\t\t\t(size 1.025 1.4)\n"
            '\t\t\t(layers "F.Cu" "F.Mask" "F.Paste")\n'
            f"\t\t\t(net {quote(net)})\n"
            f"\t\t\t(pintype {quote(pin.etype)})\n"
            f"\t\t\t(uuid {quote(uid())})\n"
            "\t\t)"
        )
    pin_list = " ".join(quote(pin.number) for pin in part.pins.values())
    return f"""\t(footprint {quote(part.footprint)}
\t\t(layer "F.Cu")
\t\t(uuid {quote(uid())})
\t\t(at {num(x)} {num(y)})
\t\t(descr {quote(component.value)})
{_property("Reference", ref, 0, -2.2, "F.SilkS")}
{_property("Value", component.value, 0, 2.2, "F.Fab")}
\t\t(units
\t\t\t(unit
\t\t\t\t(name "A")
\t\t\t\t(pins {pin_list})
\t\t\t)
\t\t)
\t\t(attr smd)
\t\t(duplicate_pad_numbers_are_jumpers no)
\t\t(fp_rect
\t\t\t(start -1.6 -0.9)
\t\t\t(end 1.6 0.9)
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
