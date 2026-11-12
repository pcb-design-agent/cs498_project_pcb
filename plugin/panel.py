"""KiCad 启动的插件窗口。

这是用户放在 PCB 编辑器旁边的那个窗口，里面只有对话、步骤和生成按钮。
板不画在这里。用户看板、改板，都在 KiCad PCB 编辑器里。

谁可以调用它：
    KiCad。工具栏按钮会启动本文件。KiCad 同时设置
    KICAD_API_SOCKET 和 KICAD_API_TOKEN。
    本文件被启动时，Python 的模块搜索路径里只有插件目录。
    以后这里的第一件具体工作，是把仓库根目录加进搜索路径，才能 import app。

它可以调用谁：
    plugin/worker.py，把用户输入交出去，并从队列取出事件显示。
    app/schemas/events.py，只用来识别事件的类型。

禁止：
    不 import 模型、KiCad IPC、kicad-cli、ngspice。
    不在这个窗口里绘制 PCB。
    不自己决定生成之后的下一步。

以后要交出的真实结果：
    一个可输入文字、可按下生成、可逐条显示执行器事件的窗口。
    窗口在执行器工作期间仍能响应，因为真正的循环跑在 worker 的线程里。
"""

from __future__ import annotations

import sys
from pathlib import Path

_PLUGIN_DIR = Path(__file__).resolve().parent
_ROOT = _PLUGIN_DIR.parent
for _path in (str(_PLUGIN_DIR), str(_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import wx

from app.schemas.events import Event
from worker import AssistantWorker


class AssistantWindow(wx.Frame):
    def __init__(self) -> None:
        super().__init__(None, title="PCB 助手", size=(450, 650))
        self.worker = AssistantWorker()
        self._busy = False

        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        title = wx.StaticText(panel, label="PCB 助手")
        layout.Add(title, 0, wx.ALL, 10)

        self.chat_history = wx.TextCtrl(panel, style=wx.TE_MULTILINE | wx.TE_READONLY)
        layout.Add(self.chat_history, 1, wx.EXPAND | wx.ALL, 10)

        self.prompt_input = wx.TextCtrl(panel, style=wx.TE_MULTILINE, size=(-1, 100))
        layout.Add(self.prompt_input, 0, wx.EXPAND | wx.ALL, 10)

        self.read_button = wx.Button(panel, label="读取当前 PCB")
        layout.Add(self.read_button, 0, wx.EXPAND | wx.ALL, 10)
        self.read_button.Bind(wx.EVT_BUTTON, self._on_read)

        self.generate_button = wx.Button(panel, label="生成")
        layout.Add(self.generate_button, 0, wx.EXPAND | wx.ALL, 10)
        self.generate_button.Bind(wx.EVT_BUTTON, self._on_generate)

        panel.SetSizer(layout)
        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_timer, self.timer)
        self.timer.Start(100)
        self.Bind(wx.EVT_CLOSE, self._on_close)

    def _on_generate(self, _event: wx.CommandEvent) -> None:
        prompt = self.prompt_input.GetValue().strip()
        if not prompt or self._busy:
            return
        if not self.worker.start_generation(prompt):
            return
        self._append("你", prompt)
        self.prompt_input.Clear()
        self._set_busy(True)

    def _on_read(self, _event: wx.CommandEvent) -> None:
        if self._busy or not self.worker.start_read():
            return
        self._set_busy(True)

    def _on_timer(self, _event: wx.TimerEvent) -> None:
        for item in self.worker.drain():
            if item is None:
                self._set_busy(False)
                continue
            text = _format_event(item)
            if text:
                self._append("助手", text)

    def _on_close(self, _event: wx.CloseEvent) -> None:
        self.timer.Stop()
        self.Destroy()

    def _append(self, sender: str, message: str) -> None:
        self.chat_history.AppendText(f"{sender}: {message}\n\n")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.generate_button.Enable(not busy)
        self.read_button.Enable(not busy)


def _format_event(event: Event) -> str | None:
    if event.type == "user_message":
        return None
    lines = [event.message]
    lines.extend(event.artifact_paths)
    return "\n".join(lines)


def main() -> None:
    app = wx.App(False)
    window = AssistantWindow()
    window.Show()
    app.MainLoop()


if __name__ == "__main__":
    main()
