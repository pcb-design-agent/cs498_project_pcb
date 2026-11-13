"""程序认识的元件画法。

这些是符号和封装的几何，不是某一次用户要生成的电路。
模型只能从这些类型里选。原理图和 PCB 使用同一套引脚编号。

引脚编号和焊盘位置对照的是 KiCad 10 自带库里的同名符号和封装：
    Device:D、Device:LED            1 = K，2 = A
    Transistor_BJT:BC547 (Q_NPN_CBE) 1 = C，2 = B，3 = E
    Regulator_Linear:L7805          1 = IN，2 = GND，3 = OUT
    Device:Buzzer                   1 = +，2 = -
    Switch:SW_Push、Connector_Generic:Conn_01x02  1、2
符号图形是这里自己画的，封装只写了焊盘和一个外框，没有照搬库里的丝印。
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class PinGeom:
    number: str
    x: float
    y: float
    angle: float
    etype: str = "passive"
    # 引脚的功能名，例如 K、B、IN。空字符串表示这个引脚只有编号。
    name: str = ""
    length: float = 1.27


@dataclass(frozen=True)
class PadGeom:
    number: str
    x: float
    y: float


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
    show_pin_names: bool = False
    # 编号容易记反的元件（二极管哪头是 1、三极管哪脚是 1），模型必须写引脚名。
    named_pins_only: bool = False
    # 引脚朝向各不相同的元件不旋转，按符号库里的方向摆。
    upright: bool = False
    # 不旋转的元件和电源符号的文字位置，相对元件原点，原理图坐标（y 向下）。
    ref_at: tuple[float, float] = (0.0, -3.81)
    value_at: tuple[float, float] = (0.0, 3.81)
    text_justify: str = ""
    # 引脚顺序随型号变化的元件，只接受引脚表已经核对过的型号。
    value_pattern: str = ""
    value_hint: str = ""
    pads: tuple[PadGeom, ...] = ()
    pad_size: tuple[float, float] = (1.025, 1.4)
    # 0 表示贴片焊盘，大于 0 表示通孔焊盘的钻孔直径。
    drill: float = 0.0
    # 封装外框：左、上、右、下，相对封装原点。
    outline: tuple[float, float, float, float] = (-1.6, -0.9, 1.6, 0.9)

    def accepts_value(self, value: str) -> bool:
        if not self.value_pattern:
            return True
        return re.fullmatch(self.value_pattern, value.strip(), re.IGNORECASE) is not None

    def model_pin_names(self) -> list[str]:
        """模型在端点里可以写的引脚名。"""
        if self.named_pins_only:
            return [pin.name for pin in self.pins.values()]
        return list(self.pins)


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


def _circle(radius: float, x: float = 0, y: float = 0) -> str:
    return f"(circle (center {x} {y}) (radius {radius}) {_stroke()})"


def _arc(start: tuple[float, float], mid: tuple[float, float], end: tuple[float, float]) -> str:
    return (
        f"(arc (start {start[0]} {start[1]}) (mid {mid[0]} {mid[1]}) "
        f"(end {end[0]} {end[1]}) {_stroke()})"
    )


def _two_pin(
    numbers: tuple[str, str],
    etype: str = "passive",
    names: tuple[str, str] = ("", ""),
) -> dict[str, PinGeom]:
    # 符号库坐标 y 向上：第一个引脚在上方，第二个在下方。
    # 原理图里旋转 90 度后第一个引脚在左、第二个在右；旋转 270 度相反。
    return {
        numbers[0]: PinGeom(numbers[0], 0, 3.81, 270, etype, names[0]),
        numbers[1]: PinGeom(numbers[1], 0, -3.81, 90, etype, names[1]),
    }


def _pads(*positions: tuple[str, float, float]) -> tuple[PadGeom, ...]:
    return tuple(PadGeom(number, x, y) for number, x, y in positions)


def _chip_pads(half_pitch: float) -> tuple[PadGeom, ...]:
    return _pads(("1", -half_pitch, 0.0), ("2", half_pitch, 0.0))


_DIODE_DRAWING = (
    _poly([(-1.27, 1.27), (1.27, 1.27), (0, -1.016), (-1.27, 1.27)]),
    _poly([(-1.27, -1.4), (1.27, -1.4)]),
)
# 二极管符号里阳极画在上方，所以先写 2 (A) 再写 1 (K)。
_DIODE_PINS = _two_pin(("2", "1"), names=("A", "K"))
_DIODE_ALIASES = {"A": "2", "K": "1", "ANODE": "2", "CATHODE": "1", "+": "2", "-": "1"}

PARTS: dict[str, PartGeom] = {
    "resistor": PartGeom(
        "resistor",
        "cs498:R",
        "Resistor_SMD:R_0805_2012Metric",
        _two_pin(("1", "2")),
        {},
        (_rect(-1.016, -2.54, 1.016, 2.54),),
        pads=_chip_pads(0.9125),
        pad_size=(1.025, 1.4),
    ),
    "capacitor": PartGeom(
        "capacitor",
        "cs498:C",
        "Capacitor_SMD:C_0805_2012Metric",
        _two_pin(("1", "2")),
        {},
        (
            _poly([(-2.032, 0.762), (2.032, 0.762)]),
            _poly([(-2.032, -0.762), (2.032, -0.762)]),
        ),
        pads=_chip_pads(0.95),
        pad_size=(1.0, 1.45),
    ),
    "inductor": PartGeom(
        "inductor",
        "cs498:L",
        "Inductor_SMD:L_0805_2012Metric",
        _two_pin(("1", "2")),
        {},
        (
            _poly([(-1.5, 1.6), (1.5, 1.6), (1.5, 0.4), (-1.5, 0.4)]),
            _poly([(-1.5, -0.4), (1.5, -0.4), (1.5, -1.6), (-1.5, -1.6)]),
        ),
        pads=_chip_pads(1.0625),
        pad_size=(0.875, 1.2),
    ),
    "diode": PartGeom(
        "diode",
        "cs498:D",
        "Diode_SMD:D_SOD-123",
        _DIODE_PINS,
        _DIODE_ALIASES,
        _DIODE_DRAWING,
        named_pins_only=True,
        pads=_chip_pads(1.65),
        pad_size=(0.9, 1.2),
        outline=(-2.35, -1.15, 2.35, 1.15),
    ),
    "led": PartGeom(
        "led",
        "cs498:LED",
        "LED_SMD:LED_0805_2012Metric",
        _DIODE_PINS,
        _DIODE_ALIASES,
        _DIODE_DRAWING
        + (
            _poly([(1.4, 0.6), (2.4, 1.3)]),
            _poly([(2.0, 1.3), (2.4, 1.3), (2.1, 0.8)]),
            _poly([(1.4, -0.2), (2.4, 0.5)]),
            _poly([(2.0, 0.5), (2.4, 0.5), (2.1, 0.0)]),
        ),
        named_pins_only=True,
        pads=_chip_pads(0.9375),
        pad_size=(0.975, 1.4),
    ),
    # 两针连接器按直插件的画法排在一行里：1 脚和 2 脚各在一端，编号显示在图上。
    "connector": PartGeom(
        "connector",
        "cs498:Conn_01x02",
        "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical",
        _two_pin(("1", "2")),
        {"PIN1": "1", "PIN2": "2", "PIN_1": "1", "PIN_2": "2"},
        (
            _rect(-1.905, -2.54, 1.905, 2.54),
            _circle(0.508, 0, 1.27),
            _circle(0.508, 0, -1.27),
        ),
        hide_pin_numbers=False,
        pads=_pads(("1", 0.0, 0.0), ("2", 0.0, 2.54)),
        pad_size=(1.7, 1.7),
        drill=1.0,
        outline=(-1.4, -1.4, 1.4, 3.95),
    ),
    "push_button": PartGeom(
        "push_button",
        "cs498:SW_Push",
        "Button_Switch_THT:SW_PUSH_6mm",
        _two_pin(("1", "2")),
        {},
        (
            _circle(0.508, 0, 2.032),
            _circle(0.508, 0, -2.032),
            _poly([(1.27, 2.54), (1.27, -2.54)]),
            _poly([(1.27, 0), (3.048, 0)]),
        ),
        # 6 mm 轻触开关有四个脚，同一侧的两个脚在内部相连，所以每个编号有两个焊盘。
        pads=_pads(("1", 0.0, 0.0), ("1", 6.5, 0.0), ("2", 0.0, 4.5), ("2", 6.5, 4.5)),
        pad_size=(2.0, 2.0),
        drill=1.1,
        outline=(-1.1, -1.1, 7.6, 5.6),
    ),
    "buzzer": PartGeom(
        "buzzer",
        "cs498:Buzzer",
        "Buzzer_Beeper:Buzzer_12x9.5RM7.6",
        _two_pin(("1", "2"), names=("+", "-")),
        {"+": "1", "-": "2", "P": "1", "N": "2", "POS": "1", "NEG": "2"},
        (
            _rect(-2.032, -2.54, 2.032, 2.54),
            _arc((-1.016, 1.778), (0.762, 0), (-1.016, -1.778)),
            _poly([(-1.016, 1.778), (-1.016, -1.778)]),
            # 正极标记，画在 1 脚旁边。
            _poly([(0.9, 3.4), (1.7, 3.4)]),
            _poly([(1.3, 3.0), (1.3, 3.8)]),
        ),
        pads=_pads(("1", 0.0, 0.0), ("2", 7.6, 0.0)),
        pad_size=(2.0, 2.0),
        drill=1.0,
        outline=(-2.3, -6.1, 9.9, 6.1),
    ),
    # 引脚顺序 C-B-E 只对下面列出的 TO-92 型号成立。2N3904、2N2222 是 E-B-C，不能套用。
    "npn_transistor": PartGeom(
        "npn_transistor",
        "cs498:Q_NPN_CBE",
        "Package_TO_SOT_THT:TO-92_Inline",
        {
            "1": PinGeom("1", 2.54, 5.08, 270, "passive", "C", 2.54),
            "2": PinGeom("2", -5.08, 0, 0, "input", "B", 5.715),
            "3": PinGeom("3", 2.54, -5.08, 90, "passive", "E", 2.54),
        },
        {"C": "1", "B": "2", "E": "3", "COLLECTOR": "1", "BASE": "2", "EMITTER": "3"},
        (
            _circle(2.8194, 1.27, 0),
            _poly([(0.635, 1.905), (0.635, -1.905)]),
            _poly([(0.635, 0.635), (2.54, 2.54)]),
            _poly([(0.635, -0.635), (2.54, -2.54)]),
            _poly([(1.27, -1.778), (1.778, -1.27), (2.286, -2.286), (1.27, -1.778)]),
        ),
        named_pins_only=True,
        upright=True,
        ref_at=(5.08, -1.27),
        value_at=(5.08, 1.27),
        text_justify="left",
        value_pattern=r"(BC54[6-9]|BC550|BC33[78])[A-C]?(-\d+)?",
        value_hint="BC546、BC547、BC548、BC549、BC550、BC337、BC338",
        pads=_pads(("1", 0.0, 0.0), ("2", 1.27, 0.0), ("3", 2.54, 0.0)),
        pad_size=(1.05, 1.5),
        drill=0.75,
        outline=(-1.5, -2.8, 4.05, 1.8),
    ),
    # 引脚顺序 IN-GND-OUT 只对 TO-220 的 78xx 成立。78Lxx、LM317、AMS1117 的顺序不同。
    "voltage_regulator": PartGeom(
        "voltage_regulator",
        "cs498:Reg_78xx",
        "Package_TO_SOT_THT:TO-220-3_Vertical",
        {
            "1": PinGeom("1", -7.62, 0, 0, "power_in", "IN", 2.54),
            "2": PinGeom("2", 0, -5.08, 90, "power_in", "GND", 2.54),
            "3": PinGeom("3", 7.62, 0, 180, "power_out", "OUT", 2.54),
        },
        {
            "IN": "1",
            "VIN": "1",
            "VI": "1",
            "INPUT": "1",
            "GND": "2",
            "GROUND": "2",
            "COM": "2",
            "OUT": "3",
            "VOUT": "3",
            "VO": "3",
            "OUTPUT": "3",
        },
        (_rect(-5.08, -2.54, 5.08, 2.54),),
        hide_pin_numbers=False,
        show_pin_names=True,
        named_pins_only=True,
        upright=True,
        ref_at=(0.0, -6.35),
        value_at=(0.0, -3.81),
        value_pattern=r"(L|LM|MC|UA|KA|NJM)?78\d\d[A-Z]{0,3}",
        value_hint="TO-220 封装的 78xx，例如 L7805、LM7812",
        pads=_pads(("1", 0.0, 0.0), ("2", 2.54, 0.0), ("3", 5.08, 0.0)),
        pad_size=(1.905, 2.0),
        drill=1.1,
        outline=(-2.5, -3.2, 7.6, 1.3),
    ),
    # 电压源驱动网络，引脚类型用 power_out，这样 ERC 不会报地网络没有被驱动。
    "voltage_source": PartGeom(
        "voltage_source",
        "cs498:V",
        "",
        _two_pin(("+", "-"), "power_out"),
        {"1": "+", "2": "-", "P": "+", "N": "-"},
        (_circle(2.54),),
        hide_pin_numbers=False,
        on_board=False,
    ),
    "ground": PartGeom(
        "ground",
        "cs498:GND",
        "",
        {"1": PinGeom("1", 0, 0, 270, "power_in")},
        {},
        (
            _poly([(0, 0), (0, -1.27)]),
            _poly([(-1.905, -1.27), (1.905, -1.27)]),
            _poly([(-1.27, -1.778), (1.27, -1.778)]),
            _poly([(-0.635, -2.286), (0.635, -2.286)]),
        ),
        on_board=False,
        power=True,
        ref_at=(0.0, -2.54),
        value_at=(0.0, 4.445),
    ),
    # 电源轨符号，例如 VCC、+5V。Value 就是网络名。
    "power": PartGeom(
        "power",
        "cs498:PWR",
        "",
        {"1": PinGeom("1", 0, 0, 90, "power_in")},
        {},
        (
            _poly([(0, 0), (0, 2.54)]),
            _poly([(-0.762, 1.27), (0, 2.54)]),
            _poly([(0, 2.54), (0.762, 1.27)]),
        ),
        on_board=False,
        power=True,
        ref_at=(0.0, 2.54),
        value_at=(0.0, -3.81),
    ),
}

# 告诉 ERC「这个网络由图外供电」的标记，和 KiCad 的 power:PWR_FLAG 作用相同。
# 它不是模型可以选的元件类型，由原理图写入程序在需要的电源网络上自动加。
POWER_FLAG = PartGeom(
    "power_flag",
    "cs498:PWR_FLAG",
    "",
    {"1": PinGeom("1", 0, 0, 90, "power_out")},
    {},
    (_poly([(0, 0), (0, 1.27), (-1.016, 1.905), (0, 2.54), (1.016, 1.905), (0, 1.27)]),),
    on_board=False,
    power=True,
    ref_at=(0.0, 2.54),
    value_at=(0.0, -3.81),
)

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
    "conn": "connector",
    "header": "connector",
    "npn": "npn_transistor",
    "button": "push_button",
    "pushbutton": "push_button",
    "regulator": "voltage_regulator",
    "power_symbol": "power",
    "power_rail": "power",
}


def canonical_type(name: str) -> str:
    key = name.strip().lower().replace("-", "_").replace(" ", "_")
    if key in PARTS:
        return key
    return TYPE_ALIASES.get(key, "")
