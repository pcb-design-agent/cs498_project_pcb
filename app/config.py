"""读取模型名称和密钥。

密钥来自环境变量 ANTHROPIC_API_KEY，或仓库外面的 api_key.txt。
源码和仓库里不保存密钥。
"""

from __future__ import annotations

import math
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(RuntimeError):
    """配置缺失。程序还没有调用模型。"""


@dataclass
class Config:
    api_key: str = field(repr=False)
    model: str = "claude-sonnet-5-5"
    anthropic_version: str = "2026-10-21"
    max_tokens: int = 16000
    timeout_seconds: float = 180
    max_tool_rounds: int = 24
    max_tool_calls: int = 80
    kicad_python: str | None = None
    kicad_cli: str | None = None
    ngspice: str | None = None
    ngspice_timeout: float = 60

    def __repr__(self) -> str:
        return f"Config(model={self.model!r})"


def load_config() -> Config:
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        path = Path(os.environ.get("API_KEY_FILE", str(_default_key_file())))
        if not path.is_file():
            raise ConfigError(f"找不到密钥文件: {path}")
        key = path.read_text(encoding="utf-8-sig").strip()
    if not key:
        raise ConfigError("密钥是空的")
    return Config(
        api_key=key,
        model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5").strip()
        or "claude-sonnet-5-5",
        max_tool_rounds=_positive_int("PCB_MAX_TOOL_ROUNDS", 24),
        max_tool_calls=_positive_int("PCB_MAX_TOOL_CALLS", 80),
        kicad_python=os.environ.get("KICAD_PYTHON", "").strip() or None,
        kicad_cli=os.environ.get("KICAD_CLI", "").strip() or shutil.which("kicad-cli"),
        ngspice=os.environ.get("NGSPICE", "").strip() or shutil.which("ngspice"),
        ngspice_timeout=_positive_float("NGSPICE_TIMEOUT", 60),
    )


def _positive_float(name: str, default: float) -> float:
    raw = os.environ.get(name, str(default)).strip()
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是正数。") from exc
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name} 必须是正数。")
    return value


def _positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是正整数。") from exc
    if value < 1:
        raise ConfigError(f"{name} 必须是正整数。")
    return value


def _default_key_file() -> Path:
    return Path(__file__).resolve().parents[2] / "api_key.txt"
