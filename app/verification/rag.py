"""用本地设计资料检索结果来检查当前原理图。

检索只在随仓库保存的规则文档里进行，不访问网络，也不调用模型。
命中的文档会原样返回；可执行的检查只跑这些文档点名的规则。
没有被检索到的规则不会拿来判这张图。

谁可以调用它：
    app/tools/executor.py。

禁止：
    不修改原理图，不运行 KiCad 或 ngspice。
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

_KNOWLEDGE = Path(__file__).resolve().parent / "knowledge" / "design_rules.json"
_TOKEN = re.compile(r"[a-z0-9.+_-]+|[\u4e00-\u9fff]{2,}")

TOOL = {
    "name": "verify_design",
    "description": (
        "Retrieve PCB design notes for this schematic and check only the rules those notes "
        "name. Call it after write_schematic, passing the user's original requirement as query. "
        "This does not run SPICE and does not modify the design."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "project": {"type": "string"},
            "query": {"type": "string"},
        },
        "required": ["project", "query"],
        "additionalProperties": False,
    },
}


def verify_design(state: dict, query: str) -> dict:
    """对照检索到的资料检查 agent_state 里的原理图。"""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query 里要放用户原来的电路要求")
    components = state.get("components")
    connections = state.get("connections")
    if not isinstance(components, list) or not isinstance(connections, dict) or not components:
        raise ValueError("当前工程还没有原理图，先调用 write_schematic。")
    kinds = {_kind(component) for component in components}
    passages = retrieve(query, components, connections, kinds)
    findings = []
    for passage in passages:
        for rule in passage["rules"]:
            if rule not in _RULES:
                raise ValueError(f"资料 {passage['id']} 引用了未实现的规则 {rule}")
            findings.append(_RULES[rule](components, connections, passage["id"]))
    checked = [item for item in findings if item["passed"] is not None]
    if not checked:
        return {
            "coverage": "none",
            "query": query.strip(),
            "passages": passages,
            "findings": [],
            "note": "知识库没有检索到能对这张原理图执行的规则。不要把这次调用当成电气验证。",
        }
    failed = [item for item in checked if item["passed"] is False]
    summary = (
        "检索到的规则都符合当前原理图。"
        if not failed
        else "检索到的规则没有通过：" + "；".join(item["detail"] for item in failed) + "。"
    )
    return {
        "passed": not failed,
        "coverage": "checked",
        "query": query.strip(),
        "passages": passages,
        "findings": checked,
        "verdict": {
            "status": "pass" if not failed else "design_invalid",
            "summary": summary,
        },
    }


def retrieve(query: str, components: list[dict], connections: dict, kinds: set[str]) -> list[dict]:
    """按用户要求和原理图内容取出最多 6 条资料。带规则的文档优先。"""
    haystack = "\n".join(
        [
            query,
            " ".join(kinds),
            " ".join(str(component.get("ref", "")) for component in components),
            " ".join(str(component.get("symbol", "")) for component in components),
            " ".join(str(component.get("value", "")) for component in components),
            " ".join(str(net) for net in connections),
        ]
    ).lower()
    ranked = []
    for chunk in _chunks():
        score = 0
        for keyword in chunk["keywords"]:
            if keyword.lower() in haystack:
                score += 3 if len(keyword) >= 2 else 1
        present = set(chunk.get("when_present") or [])
        if present and present <= kinds:
            score += 2
        if score <= 0:
            continue
        ranked.append((score, chunk))
    ranked.sort(key=lambda item: (-item[0], 0 if item[1].get("rules") else 1, item[1]["id"]))
    return [_public_passage(chunk, score) for score, chunk in ranked[:6]]


def _public_passage(chunk: dict, score: int) -> dict:
    return {
        "id": chunk["id"],
        "title": chunk["title"],
        "score": score,
        "text": chunk["text"],
        "rules": list(chunk.get("rules") or []),
    }


@lru_cache(maxsize=1)
def _chunks() -> tuple[dict, ...]:
    data = json.loads(_KNOWLEDGE.read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError("设计资料库是空的")
    return tuple(data)


def _kind(component: dict) -> str:
    symbol_name = str(component.get("symbol", "")).rsplit(":", 1)[-1].upper()
    prefix = re.match(r"[A-Za-z]+", str(component.get("ref", "")))
    prefix = prefix.group(0).upper() if prefix else ""
    if prefix == "LED" or "LED" in symbol_name:
        return "LED"
    if prefix in {"R", "C", "L", "D", "Q", "J", "U"}:
        return prefix
    if symbol_name in {"R", "C", "L", "D"}:
        return symbol_name
    if symbol_name.startswith("CONN"):
        return "J"
    if symbol_name.startswith("Q"):
        return "Q"
    return prefix or symbol_name or "?"


def _pin_nets(ref: str, connections: dict) -> dict[str, str]:
    nets = {}
    prefix = ref + "."
    for net, members in connections.items():
        if not isinstance(members, list):
            continue
        for member in members:
            if isinstance(member, str) and member.startswith(prefix):
                nets[member.split(".", 1)[1]] = str(net)
    return nets


def _finding(rule: str, source: str, passed: bool, detail: str) -> dict:
    return {"rule": rule, "source": source, "passed": passed, "detail": detail}


def _led_has_series_resistor(components, connections, source):
    leds = [component for component in components if _kind(component) == "LED"]
    resistors = [component for component in components if _kind(component) == "R"]
    if not leds:
        return _finding("led_has_series_resistor", source, False, "资料要求检查 LED，但原理图里没有 LED。")
    problems = []
    for led in leds:
        nets = set(_pin_nets(led["ref"], connections).values())
        if len(nets) < 2:
            problems.append(f"{led['ref']} 的引脚没有落在两个不同网络上")
            continue
        series = False
        for resistor in resistors:
            resistor_nets = set(_pin_nets(resistor["ref"], connections).values())
            if len(nets & resistor_nets) == 1 and len(resistor_nets) >= 2:
                series = True
                break
        if not series:
            problems.append(f"{led['ref']} 没有和电阻串联")
    if problems:
        return _finding("led_has_series_resistor", source, False, "；".join(problems))
    return _finding("led_has_series_resistor", source, True, "每只 LED 都串有电阻。")


def _two_pin_not_shorted(components, connections, source):
    parts = [component for component in components if _kind(component) in {"R", "C", "L", "D", "LED"}]
    if not parts:
        return _finding("two_pin_not_shorted", source, None, "原理图里没有两脚无源元件。")
    problems = []
    for component in parts:
        nets = list(_pin_nets(component["ref"], connections).values())
        if len(nets) >= 2 and len(set(nets)) == 1:
            problems.append(f"{component['ref']} 的引脚都在网络 {nets[0]} 上")
    if problems:
        return _finding("two_pin_not_shorted", source, False, "；".join(problems))
    return _finding("two_pin_not_shorted", source, True, "两脚元件没有把自己的引脚接到同一个网络。")


def _connector_not_shorted(components, connections, source):
    connectors = [component for component in components if _kind(component) == "J"]
    if not connectors:
        return _finding("connector_not_shorted", source, None, "原理图里没有连接器。")
    problems = []
    for component in connectors:
        nets = list(_pin_nets(component["ref"], connections).values())
        if len(nets) >= 2 and len(set(nets)) == 1:
            problems.append(f"{component['ref']} 的引脚都在网络 {nets[0]} 上，电源被短路")
    if problems:
        return _finding("connector_not_shorted", source, False, "；".join(problems))
    return _finding("connector_not_shorted", source, True, "连接器的引脚不在同一个网络上。")


def _voltage_divider(components, connections, source):
    resistors = [component for component in components if _kind(component) == "R"]
    if len(resistors) < 2:
        return _finding("voltage_divider", source, False, "分压至少要两只电阻，当前没有。")
    for index, first in enumerate(resistors):
        first_nets = set(_pin_nets(first["ref"], connections).values())
        for second in resistors[index + 1 :]:
            second_nets = set(_pin_nets(second["ref"], connections).values())
            shared = first_nets & second_nets
            if len(shared) == 1 and len(first_nets) >= 2 and len(second_nets) >= 2:
                outer = (first_nets | second_nets) - shared
                if len(outer) >= 2:
                    node = next(iter(shared))
                    return _finding(
                        "voltage_divider",
                        source,
                        True,
                        f"{first['ref']} 和 {second['ref']} 的中间节点是 {node}。",
                    )
    return _finding("voltage_divider", source, False, "没有找到两只电阻串联后的中间节点。")


def _rc_lowpass(components, connections, source):
    resistors = [component for component in components if _kind(component) == "R"]
    capacitors = [component for component in components if _kind(component) == "C"]
    if not resistors or not capacitors:
        return _finding("rc_lowpass", source, False, "RC 低通需要一只电阻和一只接到地的电容。")
    for capacitor in capacitors:
        cap_nets = _pin_nets(capacitor["ref"], connections)
        grounded = [net for net in cap_nets.values() if _is_ground(net)]
        other = [net for net in cap_nets.values() if net not in grounded]
        if not grounded or not other:
            continue
        for resistor in resistors:
            if other[0] in _pin_nets(resistor["ref"], connections).values():
                return _finding(
                    "rc_lowpass",
                    source,
                    True,
                    f"{resistor['ref']} 与 {capacitor['ref']} 组成低通，电容接到 {grounded[0]}。",
                )
    return _finding("rc_lowpass", source, False, "没有看到电阻后面的节点用电容接到地。")


def _passive_has_numeric_value(components, connections, source):
    del connections
    parts = [component for component in components if _kind(component) in {"R", "C", "L"}]
    if not parts:
        return _finding("passive_has_numeric_value", source, None, "原理图里没有电阻、电容或电感。")
    problems = []
    for component in parts:
        if _passive_value(str(component.get("value", ""))) is None:
            problems.append(f"{component['ref']} 的值 {component.get('value')!r} 不是仿真数值")
    if problems:
        return _finding("passive_has_numeric_value", source, False, "；".join(problems))
    return _finding("passive_has_numeric_value", source, True, "电阻、电容和电感都写了数值。")


def _ic_has_decoupling(components, connections, source):
    chips = [component for component in components if _kind(component) == "U"]
    capacitors = [component for component in components if _kind(component) == "C"]
    if not chips:
        return _finding("ic_has_decoupling", source, None, "原理图里没有集成电路。")
    problems = []
    for chip in chips:
        chip_nets = set(_pin_nets(chip["ref"], connections).values())
        powered = {net for net in chip_nets if not _is_ground(net)}
        found = False
        for capacitor in capacitors:
            cap_nets = list(_pin_nets(capacitor["ref"], connections).values())
            if any(_is_ground(net) for net in cap_nets) and any(net in powered for net in cap_nets):
                found = True
                break
        if not found:
            problems.append(f"{chip['ref']} 的电源网络上没有接到地的电容")
    if problems:
        return _finding("ic_has_decoupling", source, False, "；".join(problems))
    return _finding("ic_has_decoupling", source, True, "集成电路电源网络上有去耦电容。")


def _is_ground(net: str) -> bool:
    name = net.lower()
    return name in {"0", "gnd", "vss", "agnd", "dgnd"} or name.endswith("gnd") or "ground" in name


def _passive_value(value: str) -> str | None:
    token = value.strip().replace("Ω", "").replace("µ", "u").replace("μ", "u")
    token = token.split()[0].lower() if token else ""
    token = re.sub(r"ohms?$", "", token)
    token = re.sub(r"(?<=[a-z])f$", "", token)
    if re.fullmatch(r"\d+(\.\d+)?[a-z]*", token):
        return token
    return None


_RULES = {
    "led_has_series_resistor": _led_has_series_resistor,
    "two_pin_not_shorted": _two_pin_not_shorted,
    "connector_not_shorted": _connector_not_shorted,
    "voltage_divider": _voltage_divider,
    "rc_lowpass": _rc_lowpass,
    "passive_has_numeric_value": _passive_has_numeric_value,
    "ic_has_decoupling": _ic_has_decoupling,
}


class DesignVerifier:
    """给执行器调用的 RAG 验证工具。只读工程状态。"""

    def __init__(self, workspace: Path) -> None:
        self.workspace = Path(workspace).resolve()

    def call(self, arguments: dict) -> dict:
        try:
            project = arguments.get("project")
            if not isinstance(project, str):
                raise ValueError("project 必须是字符串")
            path = Path(project).expanduser()
            path = (path if path.is_absolute() else self.workspace / path).resolve()
            if not path.is_relative_to(self.workspace):
                raise ValueError("Project must be inside the configured workspace")
            state_path = path / "agent_state.json"
            if not state_path.is_file():
                raise ValueError("工程状态不存在，先调用 create_project。")
            state = json.loads(state_path.read_text(encoding="utf-8"))
            result = verify_design(state, arguments.get("query", ""))
            result["project"] = str(path)
            result["schematic_revision"] = state.get("schematic_revision")
            return {"ok": True, "result": result}
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc).strip() or type(exc).__name__,
                "error_type": type(exc).__name__,
            }
