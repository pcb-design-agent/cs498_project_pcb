"""用批处理方式运行 ngspice，并取回测量值。

官方 batch 模式把打印写到标准输出。这里不链接 ngspice 的动态库。

谁可以调用它：
    app/tools/ngspice_tools.py。

它可以调用谁：
    app/tools/process.py。

禁止：
    不自己写网表，不修改原理图来让仿真变容易。
    不判断测量值是否落在合格区间里。它只解析 ngspice 实际打印出来的数。
    不在仿真不收敛时悄悄换分析条件再跑。
"""

from __future__ import annotations

import re
from pathlib import Path

from app.tools.process import ProcessOutput, run_command

# 这些字样出现时，进程可能已经结束，但工作点并没有算出来。
_FAILURES = (
    "singular matrix",
    "timestep too small",
    "doanalyses",
    "analysis failed",
    "fatal error",
    "no such vector",
    "unknown subckt",
    "unable to find",
    "error on line",
    "simulation interrupted",
    "there aren't any circuits",
)
_ASSIGNMENT = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_.()\-]*)\s*=\s*"
    r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$"
)
_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


def run_batch(deck: Path, *, ngspice: str, timeout: float, log_path: Path) -> ProcessOutput:
    """运行已经写好的 deck。deck 必须引用 kicad-cli 导出的那份网表。"""
    if not ngspice:
        raise FileNotFoundError("找不到程序 ngspice")
    if not deck.is_file():
        raise FileNotFoundError(f"仿真输入不存在: {deck}")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    output = run_command([ngspice, "-b", str(deck)], timeout=timeout, cwd=deck.parent)
    if output.timed_out:
        log_path.write_text(output.stdout + "\n" + output.stderr, encoding="utf-8")
        return output
    log_path.write_text(_log_text(output), encoding="utf-8")
    return output


def parse_measurements(text: str) -> dict[str, float]:
    """从 ngspice 日志里取出变量名到数值的映射。名字按小写保存。"""
    measurements: dict[str, float] = {}
    lines = [line.strip() for line in text.splitlines()]
    for line in lines:
        match = _ASSIGNMENT.match(line)
        if match:
            measurements[match.group(1).lower()] = float(match.group(2))
    for index, line in enumerate(lines):
        headers = line.split()
        if len(headers) < 2 or not any("(" in header for header in headers):
            continue
        if headers[0].lower() != "index":
            continue
        for follower in lines[index + 1 : index + 5]:
            if follower and set(follower) <= set("- "):
                continue
            parts = follower.split()
            if len(parts) != len(headers) or not _NUMBER.match(parts[0]):
                continue
            for name, raw in zip(headers, parts):
                if name.lower() == "index" or not _NUMBER.match(raw):
                    continue
                measurements[name.lower()] = float(raw)
            break
    return measurements


def analysis_converged(text: str, exit_code: int | None) -> bool:
    """进程正常跑完不等于工作点存在。这里只看日志，不改分析条件。"""
    lowered = text.lower()
    if any(token in lowered for token in _FAILURES):
        return False
    return exit_code == 0


def _log_text(output: ProcessOutput) -> str:
    parts = [output.stdout, output.stderr]
    return "\n".join(part for part in parts if part).strip() + "\n"
