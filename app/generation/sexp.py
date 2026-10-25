"""KiCad s 表达式里会用到的小工具。"""

from __future__ import annotations

import uuid


def uid() -> str:
    return str(uuid.uuid4())


def quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def num(value: float) -> str:
    rounded = round(value, 4)
    text = f"{rounded:.4f}".rstrip("0").rstrip(".")
    if text in {"", "-0"}:
        return "0"
    return text
