"""插件窗口和执行器之间的线程。

生成一次可能要调用模型、KiCad 和 ngspice，会持续一段时间。
若在窗口线程里直接跑，窗口会失去响应。
本文件在后台线程里调用执行器，并用队列把事件送回窗口。

谁可以调用它：
    plugin/panel.py。

它可以调用谁：
    app/agent/runner.py。

禁止：
    不创建按钮、文本框或其他界面控件。
    不调用模型、IPC、kicad-cli、ngspice。这些只有执行器可以调用。
    不保存运行结果。保存由 app/storage/workspace.py 负责。

以后要交出的真实结果：
    窗口放入一条用户需求，就能在队列里按顺序拿到这次运行的事件。
    用户要求停止时，不再开始下一阶段；已经写到 KiCad 里的修改保留。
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

from app.agent.runner import describe_open_board, generate
from app.config import load_config
from app.schemas.events import Event
from app.schemas.task import DesignTask


class AssistantWorker:
    """在后台线程里跑一轮生成或读取，事件按发生顺序进入队列。"""

    def __init__(self) -> None:
        self._events: queue.Queue[Event | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._terminal_seen = False

    def drain(self) -> list[Event | None]:
        items: list[Event | None] = []
        while True:
            try:
                items.append(self._events.get_nowait())
            except queue.Empty:
                return items

    def start_generation(self, prompt: str) -> bool:
        return self._start(lambda: self._generate(prompt))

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
            self._events.put(None)

    def _on_event(self, event: Event) -> None:
        if event.type == "run_finished":
            self._terminal_seen = True
        self._events.put(event)

    def _generate(self, prompt: str) -> None:
        config = load_config()
        run_id = datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
        generate(DesignTask(run_id, prompt), config, on_event=self._on_event)

    def _read_board(self) -> None:
        self._events.put(Event("step_finished", describe_open_board(), "read_board"))
