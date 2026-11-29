"""Read and modify the PCB that is currently open.

The board itself lives in the memory of the KiCad editor. The user may not have
saved yet, so the editor is the source of truth for the current state, not the
.kicad_pcb file on disk.

Who calls it:
    app/agent/runner.py.

What it may call:
    app/kicad_ipc/connection.py.

Forbidden:
    Do not call the model, write schematics, or run ngspice or kicad-cli.
    Do not plan "where components should go" in this file. Positions come from
    the change descriptions given by generation/pcb.py.
    Do not overwrite objects the user just changed. Before writing, re-read the
    target and check these:
        the target still exists;
        its position is still the one seen when planning;
        the object is not locked;
        the coordinates and units are valid;
        the editor is not busy.
    If any check fails, hand the conflict back to the executor and do not write.
    After a timeout, first query whether this change already appeared on the
    board before deciding whether to retry, so the same footprint is not placed twice.

Actual results to deliver later:
    Reading: the stable identifier, reference, position and lock state of each footprint.
    Writing: one change committed to KiCad's undo stack, or a failure result that
    explains the conflict.
    Several changes are merged into one undo step, so the user can undo the
    assistant's step on its own.
"""

from __future__ import annotations

from pathlib import Path

from app.kicad_ipc.connection import KiCadConnectionError, open_client


def summarize_open_board() -> str:
    """Read the board that is open and return the footprint count. Positions and lock state are not handed out from here yet."""
    kicad = open_client()
    try:
        footprints = kicad.get_board().get_footprints()
    except KiCadConnectionError:
        raise
    except Exception as exc:
        raise KiCadConnectionError(f"Cannot read the board that is currently open: {exc}") from exc
    return f"Connected to KiCad; the current board has {len(footprints)} footprints."


def open_project_dir() -> Path:
    """Folder of the KiCad project that owns the board open in the editor.

    Used to keep one chat history per project. Raises KiCadConnectionError if
    KiCad is not reachable or the board has not been saved into a project yet.
    """
    kicad = open_client()
    try:
        raw = kicad.get_board().get_project().path
    except KiCadConnectionError:
        raise
    except Exception as exc:
        raise KiCadConnectionError(f"Cannot read the open board's project: {exc}") from exc
    if not raw:
        raise KiCadConnectionError("The open board is not saved in a project yet; save it in KiCad first.")
    path = Path(raw).expanduser()
    # The API may give the project folder or the .kicad_pro file; accept both.
    folder = path if path.is_dir() else path.parent
    if not folder.is_dir():
        raise KiCadConnectionError(f"Project folder not found: {folder}")
    return folder.resolve()
