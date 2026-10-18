"""和正在运行的 KiCad PCB 编辑器通信。

使用官方 IPC API 和 kicad-python。不使用将在 KiCad 11 移除的 pcbnew SWIG 绑定。
KiCad 9 和 10 只允许 PCB 编辑器使用这套 API，并且 KiCad 图形界面必须开着。
"""
