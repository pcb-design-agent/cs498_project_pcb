"""一次任务：用户要什么。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class DesignTask:
    run_id: str
    prompt: str

    def to_dict(self) -> dict:
        return {"run_id": self.run_id, "prompt": self.prompt}
