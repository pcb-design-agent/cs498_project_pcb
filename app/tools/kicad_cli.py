"""调用 kicad-cli，对磁盘上的工程做检查并导出网表。

这是 KiCad 的第二扇门。IPC 负责打开的板，本文件负责已保存的文件。
KiCad 9 和 10 不能从 IPC 导出网表，所以仿真前必须经过这里。

谁可以调用它：
    app/agent/runner.py。

它可以调用谁：
    app/tools/process.py。
    app/config.py，取得 kicad-cli 的路径。

禁止：
    不连接 IPC，不修改打开的编辑器。
    不调用模型，不读取 ngspice 的结果。
    不把 ERC 或 DRC 的违规解释成「电压不合格」。它只负责把工具的原始报告变成 ToolResult。
    导出用的原理图必须是这一轮 generation 刚写的那一份，不另找一个旧文件。

以后要交出的真实结果：
    ERC 报告、DRC 报告、由该原理图导出的网表路径。
    每一项都是一份 ToolResult。命令失败时 status 为 tool_error。
    命令成功但报告里有违规时，status 仍可以是 ok，违规内容留在报告路径里，
    由验证模块判成 design_invalid。
"""
