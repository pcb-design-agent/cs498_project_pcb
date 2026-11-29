"""A run's folder on disk."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from app.schemas.events import Event
from app.schemas.task import DesignTask


def runs_root() -> Path:
    return Path(__file__).resolve().parents[2] / "runs"


@dataclass
class RunDirectory:
    run_id: str
    path: Path

    def write_json(self, name: str, data: object) -> Path:
        target = self.path / name
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return target

    def read_json(self, name: str) -> object:
        return json.loads((self.path / name).read_text(encoding="utf-8"))

    def append_event(self, event: Event) -> None:
        with (self.path / "events.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event.to_dict(), ensure_ascii=False) + "\n")


def create_run(task: DesignTask) -> RunDirectory:
    root = runs_root() / task.run_id
    root.mkdir(parents=True, exist_ok=False)
    run = RunDirectory(task.run_id, root)
    run.write_json("task.json", task.to_dict())
    return run


def open_run(run_id: str) -> RunDirectory | None:
    """Reopen an existing run folder, or return None if it is gone or the id is not a plain folder name."""
    if not run_id or run_id in (".", "..") or Path(run_id).name != run_id:
        return None
    path = runs_root() / run_id
    return RunDirectory(run_id, path) if path.is_dir() else None
