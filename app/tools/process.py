"""启动一个子进程，并收集它的真实输出。

kicad-cli 和 ngspice 都通过这里运行，避免两处各写一套超时和编码处理。

谁可以调用它：
    app/tools/kicad_cli.py
    app/tools/ngspice.py

它可以调用谁：
    操作系统的进程接口。

禁止：
    不知道 KiCad 或 ngspice 的命令行格式。命令由调用方拼好。
    不判断设计是否合格。
    不在超时后自动再跑一次。
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProcessOutput:
    argv: tuple[str, ...]
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool


def run_command(argv: list[str], *, timeout: float, cwd: Path | None = None) -> ProcessOutput:
    """运行已经拼好的命令。找不到程序或超时都不会自动重试。"""
    if not argv or not isinstance(argv[0], str) or not argv[0]:
        raise ValueError("命令必须包含要启动的程序名")
    if timeout <= 0:
        raise ValueError("timeout 必须是正数")
    program = argv[0]
    try:
        completed = subprocess.run(
            [str(part) for part in argv],
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return ProcessOutput(
            tuple(str(part) for part in argv),
            None,
            _as_text(exc.stdout),
            _as_text(exc.stderr),
            True,
        )
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"找不到程序 {program}") from exc
    except OSError as exc:
        raise OSError(f"无法启动程序 {program}: {exc}") from exc
    return ProcessOutput(
        tuple(str(part) for part in argv),
        completed.returncode,
        completed.stdout or "",
        completed.stderr or "",
        False,
    )


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)
