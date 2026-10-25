"""执行器写给调用方的事件。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Event:
    type: str
    message: str
    step: str = ""
    artifact_paths: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "step": self.step,
            "message": self.message,
            "artifact_paths": list(self.artifact_paths),
        }
