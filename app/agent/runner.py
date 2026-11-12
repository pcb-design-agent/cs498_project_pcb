"""目前实现的调度：模型给出电路，程序写成 KiCad 文件。

检查、仿真和实时改板还没有接上，这里不会假装它们已经跑过。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.config import Config
from app.generation.pcb import write_pcb
from app.generation.schematic import write_schematic
from app.llm.client import propose_circuit
from app.schemas.events import Event
from app.schemas.task import DesignTask
from app.storage.workspace import create_run


@dataclass
class GenerateResult:
    run_dir: Path
    schematic: Path
    pcb: Path
    summary: str
    events: list[Event]


def generate(
    task: DesignTask,
    config: Config,
    on_event: Callable[[Event], None] | None = None,
) -> GenerateResult:
    run = create_run(task)
    events: list[Event] = []

    def record(event: Event) -> None:
        events.append(event)
        run.append_event(event)
        if on_event is not None:
            on_event(event)

    record(Event("user_message", task.prompt))
    record(Event("step_started", "正在根据需求生成电路", "propose"))
    circuit, model_record = propose_circuit(task, config)
    run.write_json("circuit.json", circuit.to_dict())
    run.write_json("model.json", model_record)
    refs = ", ".join(item.ref for item in circuit.components)
    record(Event("step_finished", f"已得到电路：{refs}", "propose"))

    record(Event("step_started", "正在写入 KiCad 文件", "write_files"))
    schematic = run.path / "design.kicad_sch"
    pcb = run.path / "design.kicad_pcb"
    write_schematic(circuit, schematic)
    write_pcb(circuit, pcb)
    summary = "原理图已按连接画好。PCB 已摆放封装并写上网络名，还没有铜皮走线。"
    record(
        Event(
            "step_finished",
            summary,
            "write_files",
            [str(schematic), str(pcb)],
        )
    )
    record(Event("run_finished", summary))
    run.write_json(
        "result.json",
        {
            "status": "generated",
            "schematic": str(schematic),
            "pcb": str(pcb),
            "pcb_completion": "placed",
            "summary": summary,
        },
    )
    return GenerateResult(run.path, schematic, pcb, summary, events)


def describe_open_board() -> str:
    """读取 KiCad 里正在打开的板，返回窗口可以直接显示的一句话。"""
    from app.kicad_ipc.board_edit import summarize_open_board

    return summarize_open_board()
