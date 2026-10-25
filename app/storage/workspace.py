"""一次运行在磁盘上的目录。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from app.schemas.events import Event
from app.schemas.task import DesignTask


@dataclass
class RunDirectory:
    run_id: str
    path: Path

    def write_json(self, name: str, data: object) -> Path:
        target = self.path / name
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return target

    def append_event(self, event: Event) -> None:
        with (self.path / "events.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event.to_dict(), ensure_ascii=False) + "\n")


def create_run(task: DesignTask) -> RunDirectory:
    root = Path(__file__).resolve().parents[2] / "runs" / task.run_id
    root.mkdir(parents=True, exist_ok=False)
    run = RunDirectory(task.run_id, root)
    run.write_json("task.json", task.to_dict())
    return run
