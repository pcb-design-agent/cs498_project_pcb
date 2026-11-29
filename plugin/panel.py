"""Plugin window launched from KiCad (chat sidebar, dark theme, per-project chat history).

This is the window the user keeps next to the PCB editor. It only contains the
chat, the steps, and the Generate button. The board is not drawn here: the user
views and edits the board in KiCad's PCB editor.
A collapsible sidebar on the left lists this project's chats; click one to open it.
Each chat has its own history, its own worker, and its own busy state, so chats do
not affect each other and can generate at the same time.

Chat history:
    Chats are saved per KiCad project (see history_store.py). When the window
    opens it finds the project of the board open in KiCad, reopens the tabs that
    were open last time, and shows their earlier messages. Sending a message in a
    restored tab continues that conversation: the worker reopens the same run
    folder, so the agent remembers what it did and keeps working on the same
    design.

Who calls it:
    KiCad. The toolbar button launches this file. KiCad also sets
    KICAD_API_SOCKET and KICAD_API_TOKEN.
    When this file is launched, Python's module search path only contains the
    plugin directory, so the repository root is added to the path right below
    in order to import app.

What it may call:
    plugin/worker.py, to hand over the user's input, to take events from the
    queue for display, and to find the open project's folder.
    plugin/history_store.py, to save and load chats.
    app/schemas/events.py, only to recognize event types.

Forbidden:
    Do not import the model, KiCad IPC, kicad-cli, or ngspice.
    Do not draw the PCB in this window.
    Do not decide on its own what happens after generation.

Actual result:
    A window where the user can type text, press Generate, and see executor
    events one by one. The window stays responsive while the executor works,
    because the real loop runs in the worker's thread.
    "+ New chat" (or Ctrl+T) starts a chat, the hamburger button (or Ctrl+B) folds the
    sidebar, and the x on a row deletes that chat. A chat that is generating cannot
    be deleted.

Look and feel:
    All colors live in PALETTE below. Change a hex value there to re-theme the window.
    The font comes from FONT_FACES / FONT_SIZE below (first installed face wins).
    The sidebar rows are built by hand (ChatRow) because native list controls
    cannot follow the dark theme.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

_PLUGIN_DIR = Path(__file__).resolve().parent
_ROOT = _PLUGIN_DIR.parent
for _path in (str(_PLUGIN_DIR), str(_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import wx
from wx.lib.buttons import GenButton

from app.schemas.events import Event
from history_store import HistoryStore
from worker import AssistantWorker, find_project_dir

_TITLE_MAX = 30
SIDEBAR_WIDTH = 210

# One place for every color in the window (dark theme).
PALETTE = {
    "titlebar": "#0F2A4D",      # window title bar (Windows 11 only)
    "titlebar_text": "#FFFFFF", # title bar text
    "background": "#1B1E24",    # window, active tab, page background
    "tabbar": "#13151A",        # tab strip and inactive tabs
    "surface": "#242831",       # chat area and input box
    "text": "#E6E8EC",          # main text
    "input_text": "#FFFFFF",    # text you type in the input box
    "muted": "#8A93A3",         # inactive tab text, close buttons, notes
    "accent": "#3B82F6",        # primary button
    "accent_text": "#FFFFFF",   # text on the primary button
    "secondary": "#323843",     # secondary buttons
    "scroll_thumb": "#4A5260",  # scrollbar handle
    "scroll_thumb_hot": "#6B7588",  # scrollbar handle while hovered/dragged
    "user_label": "#7AB0FF",    # "You" label in the chat
    "assistant_label": "#6EDBA9",  # "Assistant" label in the chat
}


def _color(name: str) -> wx.Colour:
    return wx.Colour(PALETTE[name])


# Fonts: the first face in this list that is installed on the machine is used.
# Reorder or replace names to change the look; the last fallback is the system default.
FONT_FACES = ["Segoe UI Variable Text", "Segoe UI", "Helvetica Neue", "Inter", "Ubuntu", "Noto Sans", "DejaVu Sans"]
FONT_SIZE = 10

_chosen_face: list[str] = []


def _font(bold: bool = False, size: int = FONT_SIZE) -> wx.Font:
    if not _chosen_face:
        installed = set(wx.FontEnumerator().GetFacenames())
        _chosen_face.append(next((face for face in FONT_FACES if face in installed), ""))
    info = wx.FontInfo(size)
    if _chosen_face[0]:
        info.FaceName(_chosen_face[0])
    if bold:
        info.Bold()
    return wx.Font(info)


def _color_title_bar(frame: wx.Frame) -> None:
    """Color the native title bar. Works on Windows 11; on other systems the title bar keeps the system look."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        def colorref(name: str) -> ctypes.c_int:
            c = _color(name)
            return ctypes.c_int(c.Red() | (c.Green() << 8) | (c.Blue() << 16))   # 0x00BBGGRR

        hwnd = frame.GetHandle()
        set_attr = ctypes.windll.dwmapi.DwmSetWindowAttribute
        dark = ctypes.c_int(1)
        set_attr(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))              # dark window buttons
        caption, text = colorref("titlebar"), colorref("titlebar_text")
        set_attr(hwnd, 35, ctypes.byref(caption), ctypes.sizeof(caption))        # DWMWA_CAPTION_COLOR
        set_attr(hwnd, 36, ctypes.byref(text), ctypes.sizeof(text))              # DWMWA_TEXT_COLOR
    except Exception:
        pass   # older Windows: keep the default title bar


def _restyle(button: GenButton, primary: bool) -> None:
    button.SetBackgroundColour(_color("accent" if primary else "secondary"))
    button.SetForegroundColour(_color("accent_text" if primary else "text"))
    button.Refresh()


def _flat_button(parent: wx.Window, label: str, primary: bool = False) -> GenButton:
    """A flat button that keeps its colors on every platform (native buttons ignore them on macOS)."""
    button = GenButton(parent, label=label)
    button.SetBezelWidth(0)
    button.SetUseFocusIndicator(False)
    button.SetFont(_font())
    button.SetMinSize((-1, 34))
    _restyle(button, primary)
    return button


# The chat uses a thin dark scrollbar drawn by us (the native one cannot be recolored or thickened).
# Windows only; set to False to go back to the native scrollbar.
CUSTOM_SCROLLBAR = sys.platform == "win32"
SCROLLBAR_WIDTH = 12
_EM_GETFIRSTVISIBLELINE = 0x00CE


def _wheel_scroll(control: wx.TextCtrl, event: wx.MouseEvent) -> None:
    """Mouse-wheel scrolling for a text box whose native scrollbar is hidden (it ignores the wheel)."""
    notches = event.GetWheelRotation() // max(1, event.GetWheelDelta())
    if notches:
        control.ScrollLines(-notches * 3)


class DarkScrollBar(wx.Panel):
    """A slim dark vertical scrollbar that follows a multiline wx.TextCtrl (measured in text lines)."""

    def __init__(self, parent: wx.Window, target: wx.TextCtrl) -> None:
        super().__init__(parent, size=(SCROLLBAR_WIDTH, -1))
        self.SetMinSize((SCROLLBAR_WIDTH, -1))
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self._target = target
        self._metrics = (0, 1, 1)       # first visible line, total lines, lines that fit
        self._drag_offset: int | None = None
        self._hot = False
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_SIZE, lambda e: (self.Refresh(), e.Skip()))
        self.Bind(wx.EVT_LEFT_DOWN, self._on_down)
        self.Bind(wx.EVT_LEFT_UP, self._on_up)
        self.Bind(wx.EVT_MOTION, self._on_motion)
        self.Bind(wx.EVT_MOUSE_CAPTURE_LOST, lambda _e: self._end_drag())
        self.Bind(wx.EVT_MOUSEWHEEL, lambda e: _wheel_scroll(self._target, e))
        self.Bind(wx.EVT_ENTER_WINDOW, lambda _e: self._set_hot(True))
        self.Bind(wx.EVT_LEAVE_WINDOW, lambda _e: self._set_hot(self._drag_offset is not None))

    def sync(self) -> None:
        """Re-read the text control's scroll position; redraw only if something changed."""
        import ctypes

        target = self._target
        total = max(1, target.GetNumberOfLines())
        visible = max(1, target.GetClientSize().height // max(1, target.GetCharHeight()))
        first = ctypes.windll.user32.SendMessageW(target.GetHandle(), _EM_GETFIRSTVISIBLELINE, 0, 0)
        metrics = (int(first), total, visible)
        if metrics != self._metrics:
            self._metrics = metrics
            self.Refresh()

    def _thumb(self) -> tuple[int, int] | None:
        first, total, visible = self._metrics
        height = self.GetClientSize().height
        if total <= visible or height <= 0:
            return None
        size = max(30, int(height * visible / total))
        travel = max(1, height - size)
        top = int(travel * min(first, total - visible) / (total - visible))
        return top, size

    def _on_paint(self, _event: wx.PaintEvent) -> None:
        dc = wx.AutoBufferedPaintDC(self)
        dc.SetBackground(wx.Brush(_color("background")))
        dc.Clear()
        thumb = self._thumb()
        if thumb is None:
            return
        top, size = thumb
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.SetBrush(wx.Brush(_color("scroll_thumb_hot" if self._hot else "scroll_thumb")))
        width = self.GetClientSize().width
        dc.DrawRoundedRectangle(2, top, width - 4, size, (width - 4) / 2)

    def _scroll_to_line(self, line: int) -> None:
        first, total, visible = self._metrics
        line = max(0, min(line, max(0, total - visible)))
        if line != first:
            self._target.ScrollLines(line - first)
            self.sync()

    def _on_down(self, event: wx.MouseEvent) -> None:
        thumb = self._thumb()
        if thumb is None:
            return
        top, size = thumb
        y = event.GetY()
        if top <= y <= top + size:
            self._drag_offset = y - top
            self._set_hot(True)
            self.CaptureMouse()
        else:   # click on the track: page up / down
            first, _total, visible = self._metrics
            self._scroll_to_line(first + (visible if y > top else -visible))

    def _on_motion(self, event: wx.MouseEvent) -> None:
        thumb = self._thumb()
        if self._drag_offset is None or thumb is None or not event.LeftIsDown():
            return
        _top, size = thumb
        _first, total, visible = self._metrics
        travel = max(1, self.GetClientSize().height - size)
        ratio = max(0.0, min(1.0, (event.GetY() - self._drag_offset) / travel))
        self._scroll_to_line(round(ratio * (total - visible)))

    def _on_up(self, _event: wx.MouseEvent) -> None:
        self._end_drag()

    def _end_drag(self) -> None:
        if self._drag_offset is not None:
            self._drag_offset = None
            if self.HasCapture():
                self.ReleaseMouse()
            self._set_hot(False)

    def _set_hot(self, hot: bool) -> None:
        if hot != self._hot:
            self._hot = hot
            self.Refresh()


def _when(timestamp: float) -> str:
    return time.strftime("%b %d, %H:%M", time.localtime(timestamp))


class ChatRow(wx.Panel):
    """One sidebar row: chat title, date, and a delete button."""

    def __init__(self, parent: wx.Window, title: str, updated: float, on_select, on_delete, on_wheel) -> None:
        super().__init__(parent)
        self._title_text = title
        self._busy = False
        self._title = wx.StaticText(self, label=title, style=wx.ST_ELLIPSIZE_END)
        self._date = wx.StaticText(self, label=_when(updated))
        self._close = wx.StaticText(self, label="×")
        self._title.SetFont(_font())
        self._date.SetFont(_font(size=FONT_SIZE - 2))
        self._close.SetFont(_font(bold=True))
        self._title.SetMinSize((10, -1))
        self._title.SetToolTip(title)

        text = wx.BoxSizer(wx.VERTICAL)
        text.Add(self._title, 0, wx.EXPAND)
        text.Add(self._date, 0, wx.EXPAND | wx.TOP, 2)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(text, 1, wx.EXPAND | wx.ALL, 8)
        row.Add(self._close, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        self.SetSizer(row)

        for widget in (self, self._title, self._date):
            widget.Bind(wx.EVT_LEFT_DOWN, lambda _e: on_select())
            widget.Bind(wx.EVT_MIDDLE_DOWN, lambda _e: on_delete())
        self._close.Bind(wx.EVT_LEFT_DOWN, lambda _e: on_delete())
        for widget in (self, self._title, self._date, self._close):
            widget.Bind(wx.EVT_MOUSEWHEEL, on_wheel)
        self.set_active(False)

    def set_title(self, title: str) -> None:
        self._title_text = title
        self._show_title()
        self._title.SetToolTip(title)

    def set_date(self, timestamp: float) -> None:
        self._date.SetLabel(_when(timestamp))

    def set_busy(self, busy: bool) -> None:
        if busy != self._busy:
            self._busy = busy
            self._show_title()

    def _show_title(self) -> None:
        self._title.SetLabel(self._title_text + ("  …" if self._busy else ""))

    def set_active(self, active: bool) -> None:
        bg = _color("surface" if active else "tabbar")
        for widget in (self, self._title, self._date, self._close):
            widget.SetBackgroundColour(bg)
        self._title.SetForegroundColour(_color("text" if active else "muted"))
        self._date.SetForegroundColour(_color("muted"))
        self._close.SetForegroundColour(_color("muted"))
        self.Refresh()


class ChatTab(wx.Panel):
    """One tab = one independent conversation + one independent worker.

    store/conversation are given when the tab is restored from history or created
    after the history was found. A tab created before that (the first one, while
    the project is still being looked up) gets them later through attach().
    """

    def __init__(
        self,
        parent: wx.Window,
        on_first_prompt,
        store: HistoryStore | None = None,
        conversation: dict | None = None,
    ) -> None:
        super().__init__(parent)
        self.SetBackgroundColour(_color("background"))
        self.history = store
        self.conv_id: str | None = conversation["id"] if conversation else None
        # A restored chat gets its old run id, so the agent continues in the same run folder.
        self.worker = AssistantWorker(run_id=conversation.get("run_id") if conversation else None)
        self.busy = False
        self.transcript: list[tuple[str, str]] = []   # everything shown as chat messages, in order
        self.titled = bool(conversation and conversation.get("title"))
        self._on_first_prompt = on_first_prompt

        self._body_font = _font()
        self._label_font = _font(bold=True)

        layout = wx.BoxSizer(wx.VERTICAL)

        style = wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2 | wx.BORDER_NONE
        if CUSTOM_SCROLLBAR:
            style |= wx.TE_NO_VSCROLL
        self.chat_history = wx.TextCtrl(self, style=style)
        self._style_text(self.chat_history)
        self.scrollbar: DarkScrollBar | None = None
        chat_row = wx.BoxSizer(wx.HORIZONTAL)
        chat_row.Add(self.chat_history, 1, wx.EXPAND)
        if CUSTOM_SCROLLBAR:
            self.chat_history.Bind(wx.EVT_MOUSEWHEEL, lambda e: _wheel_scroll(self.chat_history, e))
            self.scrollbar = DarkScrollBar(self, self.chat_history)
            chat_row.Add(self.scrollbar, 0, wx.EXPAND | wx.LEFT, 4)
        layout.Add(chat_row, 1, wx.EXPAND | wx.ALL, 10)

        prompt_style = wx.TE_MULTILINE | wx.TE_RICH2 | wx.BORDER_NONE
        if CUSTOM_SCROLLBAR:
            prompt_style |= wx.TE_NO_VSCROLL
        self.prompt_input = wx.TextCtrl(self, style=prompt_style, size=(-1, 90))
        self._style_text(self.prompt_input, "input_text")
        self.prompt_scrollbar: DarkScrollBar | None = None
        prompt_row = wx.BoxSizer(wx.HORIZONTAL)
        prompt_row.Add(self.prompt_input, 1, wx.EXPAND)
        if CUSTOM_SCROLLBAR:
            self.prompt_input.Bind(wx.EVT_MOUSEWHEEL, lambda e: _wheel_scroll(self.prompt_input, e))
            self.prompt_scrollbar = DarkScrollBar(self, self.prompt_input)
            prompt_row.Add(self.prompt_scrollbar, 0, wx.EXPAND | wx.LEFT, 4)
        layout.Add(prompt_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        buttons = wx.BoxSizer(wx.HORIZONTAL)
        self.read_button = _flat_button(self, "Read current PCB")
        self.read_button.Bind(wx.EVT_BUTTON, self._on_read)
        buttons.Add(self.read_button, 1, wx.EXPAND | wx.RIGHT, 8)

        self.generate_button = _flat_button(self, "Generate", primary=True)
        self.generate_button.Bind(wx.EVT_BUTTON, self._on_generate)
        buttons.Add(self.generate_button, 1, wx.EXPAND)
        layout.Add(buttons, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        self.SetSizer(layout)

        if conversation and conversation.get("transcript"):
            for entry in conversation["transcript"]:
                self._append(entry.get("sender", "Assistant"), entry.get("text", ""), persist=False)
            self.note("Earlier conversation restored. Your next message continues it.")

    def _style_text(self, control: wx.TextCtrl, text_color: str = "text") -> None:
        control.SetBackgroundColour(_color("surface"))
        control.SetForegroundColour(_color(text_color))
        control.SetFont(self._body_font)
        control.SetDefaultStyle(wx.TextAttr(_color(text_color), _color("surface"), self._body_font))

    # ---- history -------------------------------------------------------

    def attach(self, store: HistoryStore, conversation: dict) -> None:
        """Connect a tab that was used before the history was found: save what it already shows."""
        self.history, self.conv_id = store, conversation["id"]
        for sender, text in self.transcript:
            store.append_transcript(self.conv_id, sender, text)
        self._sync_run_id()

    def _sync_run_id(self) -> None:
        """Keep the saved run id equal to the worker's (it is cleared if a first run failed early)."""
        if self.history is not None and self.conv_id:
            self.history.set_run_id(self.conv_id, self.worker.run_id)

    # ---- actions -------------------------------------------------------

    def _on_generate(self, _event: wx.CommandEvent) -> None:
        prompt = self.prompt_input.GetValue().strip()
        if not prompt or self.busy:
            return
        if not self.worker.start_generation(prompt):
            return
        self._append("You", prompt)
        self.prompt_input.Clear()
        self._set_busy(True)
        self._sync_run_id()
        if not self.titled:
            self.titled = True
            self._on_first_prompt(self, prompt)

    def _on_read(self, _event: wx.CommandEvent) -> None:
        if self.busy or not self.worker.start_read():
            return
        self._set_busy(True)

    def poll(self) -> None:
        """Called by the window's timer: take events from this tab's worker queue and show them."""
        if self.scrollbar is not None and self.IsShownOnScreen():
            self.scrollbar.sync()
            self.prompt_scrollbar.sync()
        for item in self.worker.drain():
            if item is None:
                self._set_busy(False)
                self._sync_run_id()
                continue
            text = _format_event(item)
            if text:
                self._append("Assistant", text)

    # ---- display -------------------------------------------------------

    def _append(self, sender: str, message: str, persist: bool = True) -> None:
        label_color = _color("user_label" if sender == "You" else "assistant_label")
        surface = _color("surface")
        self.chat_history.SetDefaultStyle(wx.TextAttr(label_color, surface, self._label_font))
        self.chat_history.AppendText(f"{sender}\n")
        self.chat_history.SetDefaultStyle(wx.TextAttr(_color("text"), surface, self._body_font))
        self.chat_history.AppendText(f"{message}\n\n")
        self.transcript.append((sender, message))
        if persist and self.history is not None and self.conv_id:
            self.history.append_transcript(self.conv_id, sender, message)

    def refresh_view(self) -> None:
        """Scroll the chat so the latest messages fill the bottom of the view.

        ShowPosition(last) is not usable here: it can park the caret's (empty) last line at the
        TOP of the view, which leaves the chat looking blank. So on Windows the scroll position is
        set explicitly in lines: first to the very top, then down to (total - visible).
        """
        self.Layout()
        chat = self.chat_history
        if sys.platform == "win32":
            total = max(1, chat.GetNumberOfLines())
            visible = max(1, chat.GetClientSize().height // max(1, chat.GetCharHeight()))
            chat.ScrollLines(-total)                 # to the top
            chat.ScrollLines(max(0, total - visible))   # then so the last lines sit at the bottom
        else:
            chat.ShowPosition(chat.GetLastPosition())
        chat.Refresh()
        chat.Update()

    def note(self, message: str) -> None:
        """A muted line that is shown but not saved as part of the conversation."""
        self.chat_history.SetDefaultStyle(wx.TextAttr(_color("muted"), _color("surface"), self._body_font))
        self.chat_history.AppendText(f"{message}\n\n")

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.generate_button.Enable(not busy)
        self.read_button.Enable(not busy)
        self.generate_button.SetLabel("Generating…" if busy else "Generate")
        _restyle(self.generate_button, primary=not busy)


class _Entry:
    """One chat in the sidebar. The ChatTab (page) is only built when the chat is first opened."""

    def __init__(self, conversation: dict | None) -> None:
        self.conv = conversation
        self.row: ChatRow | None = None
        self.tab: ChatTab | None = None
        self.title = (conversation or {}).get("title") or ""


class AssistantWindow(wx.Frame):
    def __init__(self) -> None:
        super().__init__(None, title="PCB Assistant", size=(700, 650))
        self.SetBackgroundColour(_color("background"))
        _color_title_bar(self)
        self._entries: list[_Entry] = []         # sidebar order, newest first
        self._current: _Entry | None = None
        self._store: HistoryStore | None = None   # set once the open project is found
        self._closed = False
        self._lookup_result: tuple[Path | None, str] | None = None   # set by the lookup thread

        self.root = wx.Panel(self)
        self.root.SetBackgroundColour(_color("background"))
        root_layout = wx.BoxSizer(wx.HORIZONTAL)

        # Sidebar: new-chat button + list of chats.
        self.sidebar = wx.Panel(self.root)
        self.sidebar.SetBackgroundColour(_color("tabbar"))
        self.sidebar.SetMinSize((SIDEBAR_WIDTH, -1))
        side_layout = wx.BoxSizer(wx.VERTICAL)
        new_button = _flat_button(self.sidebar, "+ New chat")
        new_button.Bind(wx.EVT_BUTTON, lambda _e: self._new_chat())
        side_layout.Add(new_button, 0, wx.EXPAND | wx.ALL, 8)
        # The list scrolls with the mouse wheel; its own scrollbar is hidden to keep the dark look.
        self.list = wx.ScrolledWindow(self.sidebar)
        self.list.SetBackgroundColour(_color("tabbar"))
        self.list.SetScrollRate(0, 10)
        self.list.ShowScrollbars(wx.SHOW_SB_NEVER, wx.SHOW_SB_NEVER)
        self.list.Bind(wx.EVT_MOUSEWHEEL, self._on_list_wheel)
        self.list_sizer = wx.BoxSizer(wx.VERTICAL)
        self.list.SetSizer(self.list_sizer)
        side_layout.Add(self.list, 1, wx.EXPAND)
        # Status lines: which project's history is loaded (or why it is off), and where it is saved.
        self.status = wx.StaticText(self.sidebar, label="")
        self.status_path = wx.StaticText(self.sidebar, label="", style=wx.ST_ELLIPSIZE_MIDDLE)
        for label in (self.status, self.status_path):
            label.SetFont(_font(size=FONT_SIZE - 2))
            label.SetForegroundColour(_color("muted"))
            label.SetBackgroundColour(_color("tabbar"))
        self.status_path.SetMinSize((10, -1))
        side_layout.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 8)
        side_layout.Add(self.status_path, 0, wx.EXPAND | wx.ALL, 8)
        self._set_status("History: looking for the open KiCad project...")
        self.sidebar.SetSizer(side_layout)
        root_layout.Add(self.sidebar, 0, wx.EXPAND)

        # Content: a slim header (fold button + chat title) above the chat pages.
        content = wx.Panel(self.root)
        content.SetBackgroundColour(_color("background"))
        content_layout = wx.BoxSizer(wx.VERTICAL)
        header = wx.Panel(content)
        header.SetBackgroundColour(_color("tabbar"))
        header_layout = wx.BoxSizer(wx.HORIZONTAL)
        self.fold_button = wx.StaticText(header, label="☰")
        self.fold_button.SetFont(_font(size=FONT_SIZE + 3))
        self.fold_button.SetForegroundColour(_color("text"))
        self.fold_button.SetBackgroundColour(_color("tabbar"))
        self.fold_button.SetToolTip("Show or hide chats (Ctrl+B)")
        self.fold_button.Bind(wx.EVT_LEFT_DOWN, lambda _e: self._toggle_sidebar())
        self.header_title = wx.StaticText(header, label="", style=wx.ST_ELLIPSIZE_END)
        self.header_title.SetFont(_font(bold=True))
        self.header_title.SetForegroundColour(_color("muted"))
        self.header_title.SetBackgroundColour(_color("tabbar"))
        self.header_title.SetMinSize((10, -1))
        header_layout.Add(self.fold_button, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 10)
        header_layout.Add(self.header_title, 1, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 10)
        header.SetSizer(header_layout)
        content_layout.Add(header, 0, wx.EXPAND)
        self.pages = wx.Panel(content)
        self.pages.SetBackgroundColour(_color("background"))
        self.pages_sizer = wx.BoxSizer(wx.VERTICAL)
        self.pages.SetSizer(self.pages_sizer)
        content_layout.Add(self.pages, 1, wx.EXPAND)
        content.SetSizer(content_layout)
        root_layout.Add(content, 1, wx.EXPAND)

        self.root.SetSizer(root_layout)

        new_id, fold_id = wx.NewIdRef(), wx.NewIdRef()
        self.Bind(wx.EVT_MENU, lambda _e: self._new_chat(), id=new_id)
        self.Bind(wx.EVT_MENU, lambda _e: self._toggle_sidebar(), id=fold_id)
        self.SetAcceleratorTable(wx.AcceleratorTable([
            wx.AcceleratorEntry(wx.ACCEL_CTRL, ord("T"), new_id),
            wx.AcceleratorEntry(wx.ACCEL_CTRL, ord("B"), fold_id),
        ]))

        self._new_chat()   # a first chat is usable right away, before the project is found

        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_timer, self.timer)
        self.timer.Start(100)
        self.Bind(wx.EVT_CLOSE, self._on_close)

        # Looking up the open project talks to KiCad, so do it off the window thread.
        threading.Thread(target=self._find_project, daemon=True).start()

    # ---- finding the project and restoring its chats -------------------

    def _set_status(self, text: str, path: str = "") -> None:
        self.status.SetLabel(text)
        self.status.Wrap(SIDEBAR_WIDTH - 16)
        self.status_path.SetLabel(path)
        self.status_path.SetToolTip(path)
        self.sidebar.Layout()

    def _find_project(self) -> None:
        folder, error = None, ""
        try:
            folder = find_project_dir()
        except Exception as exc:  # KiCad not reachable, board not saved, ...
            error = str(exc).strip() or exc.__class__.__name__
        # Hand the result to the window's timer instead of wx.CallAfter: CallAfter from a worker thread
        # may sit unprocessed until some input event wakes the window up (restored chats then only
        # showed after typing). The timer fires every 100 ms no matter what.
        self._lookup_result = (folder, error)

    def _attach_history(self, folder: Path | None, error: str) -> None:
        if self._closed:
            return
        store = None
        if folder is not None:
            try:
                store = HistoryStore(folder)
            except OSError as exc:
                error = str(exc).strip() or exc.__class__.__name__
        if store is None:
            self._set_status(f"History is off: {error or 'no KiCad project found'}")
            if self._entries and self._entries[0].tab is not None:
                self._entries[0].tab.note(
                    f"Chat history is off for this session: {error or 'no KiCad project found'}")
            return
        self._store = store
        self._set_status(f"History: {folder.name}", str(store.path))

        # Chats the user has not touched yet make room for the saved ones.
        for entry in list(self._entries):
            tab = entry.tab
            if entry.conv is None and tab is not None and not tab.transcript and not tab.busy:
                self._remove_entry(entry)
        # Chats the user already started typing in become saved chats.
        for entry in self._entries:
            if entry.conv is None and entry.tab is not None:
                entry.conv = store.new_conversation(entry.title)
                entry.tab.attach(store, entry.conv)

        saved_selection = store.selected_id()
        restored = [c for c in store.conversations() if c["transcript"]]
        for conv in restored:
            self._add_entry(conv, top=False)

        if self._current is not None:
            target = self._current   # don't pull focus away from a chat the user is already using
        else:
            target = next((e for e in self._entries if e.conv and e.conv["id"] == saved_selection), None)
            target = target or (self._entries[0] if self._entries else None)
        if target is None:
            self._new_chat()
        else:
            self._select(target)

    def _persist(self) -> None:
        if self._store is not None:
            ids = [e.conv["id"] for e in self._entries if e.conv]
            current = self._current.conv["id"] if self._current and self._current.conv else None
            self._store.set_open(ids, current)

    # ---- chats ---------------------------------------------------------

    def _add_entry(self, conversation: dict | None, top: bool) -> _Entry:
        entry = _Entry(conversation)
        entry.row = ChatRow(
            self.list,
            entry.title or "New chat",
            (conversation or {}).get("updated") or time.time(),
            on_select=lambda: self._select(entry),
            on_delete=lambda: self._delete(entry),
            on_wheel=self._on_list_wheel,
        )
        if top:
            self._entries.insert(0, entry)
            self.list_sizer.Insert(0, entry.row, 0, wx.EXPAND)
        else:
            self._entries.append(entry)
            self.list_sizer.Add(entry.row, 0, wx.EXPAND)
        self._relayout()
        return entry

    def _new_chat(self) -> None:
        """Start a chat. If the open chat is still empty, just stay on it instead of piling up blanks."""
        cur = self._current
        if cur is not None and cur.tab is not None and not cur.tab.transcript and not cur.tab.busy:
            self._select(cur)
            return
        conversation = self._store.new_conversation() if self._store is not None else None
        self._select(self._add_entry(conversation, top=True))

    def _select(self, entry: _Entry) -> None:
        if entry.tab is None:
            entry.tab = ChatTab(self.pages, self._rename_chat, store=self._store, conversation=entry.conv)
            self.pages_sizer.Add(entry.tab, 1, wx.EXPAND)
        self._current = entry
        for other in self._entries:
            active = other is entry
            if other.tab is not None:
                other.tab.Show(active)
            other.row.set_active(active)
        self.header_title.SetLabel(entry.title or "New chat")
        self._relayout()
        self._persist()
        wx.CallAfter(self._refresh_current)
        wx.CallLater(250, self._refresh_current)   # once more after the window has fully settled

    def _refresh_current(self) -> None:
        """Run once the window has finished laying out, so restored text actually paints."""
        if self._closed:
            return
        self._relayout()
        self.list.Refresh()
        cur = self._current
        if cur is not None and cur.tab is not None:
            cur.tab.refresh_view()

    def _remove_entry(self, entry: _Entry) -> int:
        """Take a chat out of the window (no checks). Returns the position it had."""
        index = self._entries.index(entry)
        self._entries.pop(index)
        self.list_sizer.Detach(entry.row)
        entry.row.Destroy()
        if entry.tab is not None:
            self.pages_sizer.Detach(entry.tab)
            entry.tab.Destroy()
        if self._current is entry:
            self._current = None
        return index

    def _delete(self, entry: _Entry) -> None:
        if entry.tab is not None and entry.tab.busy:
            # The worker is still running and there is no cancel mechanism, so don't allow deleting yet.
            wx.MessageBox("This chat is generating; it can be deleted once it finishes.", "PCB Assistant")
            return
        answer = wx.MessageBox(
            "Are you sure you want to delete this session? This cannot be undone.",
            "Delete session",
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
        )
        if answer != wx.YES:
            return
        was_current = entry is self._current
        conv_id = entry.conv["id"] if entry.conv else None
        index = self._remove_entry(entry)
        if self._store is not None and conv_id:
            self._store.delete(conv_id)
        if not self._entries:
            self._new_chat()
        elif was_current:
            self._select(self._entries[min(index, len(self._entries) - 1)])
        else:
            self._relayout()
            self._persist()

    def _rename_chat(self, tab: ChatTab, prompt: str) -> None:
        """After the first message, use the start of the prompt as the chat title."""
        entry = next((e for e in self._entries if e.tab is tab), None)
        if entry is None:
            return
        title = " ".join(prompt.split())
        if len(title) > _TITLE_MAX:
            title = title[:_TITLE_MAX] + "…"
        entry.title = title
        entry.row.set_title(title)
        entry.row.set_date(time.time())
        if entry is self._current:
            self.header_title.SetLabel(title)
        if self._store is not None and entry.conv:
            self._store.set_title(entry.conv["id"], title)
        self._relayout()

    # ---- layout --------------------------------------------------------

    def _toggle_sidebar(self) -> None:
        self.sidebar.Show(not self.sidebar.IsShown())
        self.root.Layout()

    def _on_list_wheel(self, event: wx.MouseEvent) -> None:
        notches = event.GetWheelRotation() // max(1, event.GetWheelDelta())
        _x, y = self.list.GetViewStart()
        self.list.Scroll(-1, max(0, y - notches * 4))

    def _relayout(self) -> None:
        self.list.FitInside()
        self.list.Layout()
        self.pages.Layout()
        self.root.Layout()

    # ---- window --------------------------------------------------------

    def _on_timer(self, _event: wx.TimerEvent) -> None:
        if self._lookup_result is not None:
            folder, error = self._lookup_result
            self._lookup_result = None
            self._attach_history(folder, error)
        for entry in self._entries:
            if entry.tab is not None:
                entry.tab.poll()
                entry.row.set_busy(entry.tab.busy)

    def _on_close(self, _event: wx.CloseEvent) -> None:
        self._closed = True
        self.timer.Stop()
        if self._store is not None:
            for conv in list(self._store.conversations()):
                if not conv["transcript"]:
                    self._store.delete(conv["id"])   # empty chats are not worth keeping
        self.Destroy()


def _format_event(event: Event) -> str | None:
    if event.type == "user_message":
        return None
    lines = [event.message]
    lines.extend(event.artifact_paths)
    return "\n".join(lines)


def _enable_sharp_text() -> None:
    """Tell Windows this program handles high-DPI screens itself.

    Without this, Windows renders the window at 96 DPI and stretches it, which makes all text look blurry.
    Must run before the first window is created.
    """
    if sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # per-monitor DPI aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()   # older Windows
        except Exception:
            pass   # already set by the host; nothing to do


def main() -> None:
    _enable_sharp_text()
    app = wx.App(False)
    window = AssistantWindow()
    window.Show()
    app.MainLoop()


if __name__ == "__main__":
    main()
