"""调用 kicad-cli，从本轮原理图导出 ngspice 要用的网表。

这是 KiCad 的第二扇门。IPC 负责打开的板，本文件负责已保存的文件。
仿真前必须经过这里：ngspice 不自己编网表。

谁可以调用它：
    app/tools/ngspice_tools.py。

它可以调用谁：
    app/tools/process.py。

禁止：
    不连接 IPC，不修改打开的编辑器。
    不调用模型，不读取 ngspice 的结果。
    不改原理图，也不另找一份旧原理图。
"""

from __future__ import annotations

from pathlib import Path

from app.tools.process import ProcessOutput, run_command


def export_spice_netlist(
    schematic: Path,
    output: Path,
    *,
    kicad_cli: str,
    timeout: float,
) -> ProcessOutput:
    """把 schematic 导出成 spice 网表。输出文件由 kicad-cli 写入 output。"""
    if not kicad_cli:
        raise FileNotFoundError("找不到程序 kicad-cli")
    if not schematic.is_file():
        raise FileNotFoundError(f"原理图不存在: {schematic}")
    output.parent.mkdir(parents=True, exist_ok=True)
    return run_command(
        [
            kicad_cli,
            "sch",
            "export",
            "netlist",
            "--format",
            "spice",
            "-o",
            str(output),
            str(schematic),
        ],
        timeout=timeout,
        cwd=schematic.parent,
    )
