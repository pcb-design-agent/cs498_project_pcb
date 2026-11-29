"""Thread between the plugin window and the agent.

One generation can call the model, KiCad and ngspice and take a while.
Running it directly in the window thread would freeze the window.
This file calls the agent in a background thread and sends events back to the
window through a queue.

One AssistantWorker belongs to one chat (one tab). It remembers that chat's
run_id: the first generation creates a run folder, and every later generation
in the same chat reopens it, so the agent remembers the earlier conversation and
keeps working on the same design.

Who calls it:
    plugin/panel.py.

What it may call:
    app/agent/runner.py, and app/storage/workspace.py only to check that a run
    folder still exists.

Forbidden:
    Do not create buttons, text boxes or any other UI controls.
    Do not call the model, IPC, kicad-cli or ngspice. Only the agent may call those.
    Do not save run results. Saving is done by app/storage/workspace.py.

Actual result to deliver later:
    When the window hands in a user request, the events of that run come out of
    the queue in order.
    When the user asks to stop, the next phase is not started; changes already
    written into KiCad are kept.
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import queue
import threading
import uuid
from datetime import datetime

from app.agent.runner import describe_open_board, generate, open_project_dir
from app.config import load_config
from app.schemas.events import Event
from app.schemas.task import DesignTask
from app.storage.workspace import open_run


def _new_run_id() -> str:
    return datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]


def find_project_dir() -> Path:
    """Folder of the KiCad project that owns the board open in the editor (raises if there is none)."""
    return open_project_dir()


class AssistantWorker:
    """Runs one generation or read in a background thread; events go into the queue in the order they happen."""

    def __init__(self, run_id: str | None = None) -> None:
        self._events: queue.Queue[Event | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._terminal_seen = False
        # The run folder of this chat. None until the first generation starts.
        self.run_id: str | None = run_id

    def drain(self) -> list[Event | None]:
        items: list[Event | None] = []
        while True:
            try:
                items.append(self._events.get_nowait())
            except queue.Empty:
                return items

    def start_generation(self, prompt: str) -> bool:
        previous = self.run_id
        resume = previous is not None
        run_id = previous or _new_run_id()
        # Set before the thread starts: if the run fails instantly, the thread may clear it again.
        self.run_id = run_id
        if not self._start(lambda: self._generate(prompt, run_id, resume)):
            self.run_id = previous
            return False
        return True

    def start_read(self) -> bool:
        return self._start(self._read_board)

    def _start(self, target) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return False
        self._thread = threading.Thread(target=self._guard, args=(target,), daemon=True)
        self._thread.start()
        return True

    def _guard(self, target) -> None:
        self._terminal_seen = False
        try:
            target()
        except Exception as exc:
            message = str(exc).strip() or exc.__class__.__name__
            if not self._terminal_seen:
                self._on_event(Event("run_finished", message))
        finally:
            if self.run_id is not None and open_run(self.run_id) is None:
                # The run failed before its folder was created, so there is nothing to continue from.
                self.run_id = None
            self._events.put(None)

    def _on_event(self, event: Event) -> None:
        if event.type == "run_finished":
            self._terminal_seen = True
        self._events.put(event)

    def _generate(self, prompt: str, run_id: str, resume: bool) -> None:
        config = load_config()
        generate(DesignTask(run_id, prompt), config, on_event=self._on_event, resume=resume)

    def _read_board(self) -> None:
        self._events.put(Event("step_finished", describe_open_board(), "read_board"))
