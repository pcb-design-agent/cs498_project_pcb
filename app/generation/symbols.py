"""程序认识的元件画法。

这些是符号和封装的几何，不是某一次用户要生成的电路。
模型只能从这些类型里选。原理图和 PCB 使用同一套引脚编号。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PinGeom:
    number: str
    x: float
    y: float
    angle: float
    pad_x: float
    pad_y: float
    etype: str = "passive"


@dataclass(frozen=True)
class PartGeom:
    type_name: str
    lib_id: str
    footprint: str
    pins: dict[str, PinGeom]
    aliases: dict[str, str]
    drawings: tuple[str, ...]
    hide_pin_numbers: bool = True
    # 电源和地只出现在原理图里，PCB 上没有对应封装。
    on_board: bool = True
    # KiCad 的电源符号：网络名取自 Value，参考名以 # 开头。
    power: bool = False


def _stroke() -> str:
    return "(stroke (width 0.254) (type default)) (fill (type none))"


def _rect(x1: float, y1: float, x2: float, y2: float) -> str:
    return (
        "(rectangle "
        f"(start {x1} {y1}) (end {x2} {y2}) "
        f"{_stroke()})"
    )


def _poly(points: list[tuple[float, float]]) -> str:
    pts = " ".join(f"(xy {x} {y})" for x, y in points)
    return f"(polyline (pts {pts}) {_stroke()})"


def _circle(radius: float) -> str:
    return f"(circle (center 0 0) (radius {radius}) {_stroke()})"


def _text(text: str, x: float, y: float) -> str:
    return (
        f'(text "{text}" (at {x} {y} 0) '
        "(effects (font (size 1.27 1.27))))"
    )


def _two_pin(
    numbers: tuple[str, str],
    pad: tuple[tuple[float, float], tuple[float, float]],
    etype: str = "passive",
) -> dict[str, PinGeom]:
    # 符号库坐标 y 向上：第一个引脚在上方，第二个在下方。
    # 原理图里旋转 90 度后第一个引脚在左、第二个在右；旋转 270 度相反。
    return {
        numbers[0]: PinGeom(numbers[0], 0, 3.81, 270, pad[0][0], pad[0][1], etype),
        numbers[1]: PinGeom(numbers[1], 0, -3.81, 90, pad[1][0], pad[1][1], etype),
    }


_PASSIVE_PADS = ((-0.9125, 0.0), (0.9125, 0.0))

PARTS: dict[str, PartGeom] = {
    "resistor": PartGeom(
        "resistor",
        "cs498:R",
        "Resistor_SMD:R_0805_2012Metric",
        _two_pin(("1", "2"), _PASSIVE_PADS),
        {},
        (_rect(-1.016, -2.54, 1.016, 2.54),),
    ),
    "capacitor": PartGeom(
        "capacitor",
        "cs498:C",
        "Capacitor_SMD:C_0805_2012Metric",
        _two_pin(("1", "2"), _PASSIVE_PADS),
        {},
        (
            _poly([(-2.032, 0.762), (2.032, 0.762)]),
            _poly([(-2.032, -0.762), (2.032, -0.762)]),
        ),
    ),
    "inductor": PartGeom(
        "inductor",
        "cs498:L",
        "Inductor_SMD:L_0805_2012Metric",
        _two_pin(("1", "2"), _PASSIVE_PADS),
        {},
        (
            _poly([(-1.5, 1.6), (1.5, 1.6), (1.5, 0.4), (-1.5, 0.4)]),
            _poly([(-1.5, -0.4), (1.5, -0.4), (1.5, -1.6), (-1.5, -1.6)]),
        ),
    ),
    "diode": PartGeom(
        "diode",
        "cs498:D",
        "Diode_SMD:D_SOD-123",
        _two_pin(("1", "2"), _PASSIVE_PADS),
        {"A": "1", "K": "2", "+": "1", "-": "2"},
        (
            _poly([(-1.27, 1.27), (1.27, 1.27), (0, -1.016), (-1.27, 1.27)]),
            _poly([(-1.27, -1.4), (1.27, -1.4)]),
        ),
    ),
    "led": PartGeom(
        "led",
        "cs498:LED",
        "LED_SMD:LED_0805_2012Metric",
        _two_pin(("1", "2"), _PASSIVE_PADS),
        {"A": "1", "K": "2", "+": "1", "-": "2"},
        (
            _poly([(-1.27, 1.27), (1.27, 1.27), (0, -1.016), (-1.27, 1.27)]),
            _poly([(-1.27, -1.4), (1.27, -1.4)]),
            _poly([(1.4, 0.6), (2.4, 1.3)]),
            _poly([(2.0, 1.3), (2.4, 1.3), (2.1, 0.8)]),
            _poly([(1.4, -0.2), (2.4, 0.5)]),
            _poly([(2.0, 0.5), (2.4, 0.5), (2.1, 0.0)]),
        ),
    ),
    # 电压源驱动网络，引脚类型用 power_out，这样 ERC 不会报地网络没有被驱动。
    "voltage_source": PartGeom(
        "voltage_source",
        "cs498:V",
        "",
        _two_pin(("+", "-"), _PASSIVE_PADS, "power_out"),
        {"1": "+", "2": "-", "P": "+", "N": "-"},
        (_circle(2.54),),
        hide_pin_numbers=False,
        on_board=False,
    ),
    "ground": PartGeom(
        "ground",
        "cs498:GND",
        "",
        {"1": PinGeom("1", 0, 0, 270, 0, 0, "power_in")},
        {},
        (
            _poly([(0, 0), (0, -1.27)]),
            _poly([(-1.905, -1.27), (1.905, -1.27)]),
            _poly([(-1.27, -1.778), (1.27, -1.778)]),
            _poly([(-0.635, -2.286), (0.635, -2.286)]),
        ),
        on_board=False,
        power=True,
    ),
}

TYPE_ALIASES = {
    "r": "resistor",
    "res": "resistor",
    "c": "capacitor",
    "cap": "capacitor",
    "l": "inductor",
    "d": "diode",
    "v": "voltage_source",
    "vsource": "voltage_source",
    "voltage": "voltage_source",
    "source": "voltage_source",
    "gnd": "ground",
}


def canonical_type(name: str) -> str:
    key = name.strip().lower().replace("-", "_").replace(" ", "_")
    if key in PARTS:
        return key
    return TYPE_ALIASES.get(key, "")
