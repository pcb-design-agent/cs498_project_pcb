"""把同一份结构化电路变成 PCB 侧的两种产出。

两种产出必须对应同一份电路：

    给 IPC 的修改说明：要放置或移动哪些封装、坐标是什么。
    磁盘上的 .kicad_pcb：供保存、检查和课程提交。

谁可以调用它：
    app/agent/runner.py。
    执行器拿到修改说明后，再交给 app/kicad_ipc/board_edit.py。
    本文件不直接改打开的板，这样生成逻辑可以在不启动 KiCad 界面的检查里单独核对文件。

它可以调用谁：
    app/schemas/circuit.py，只读。
    写入位置由 app/storage/workspace.py 提供。

禁止：
    不 import kicad-python，不连接 IPC。
    不调用模型，不运行 DRC 或 ngspice。
    不在这里判断布局是否满足制造规则。那是 kicad-cli 的 DRC 报告和验证模块的事。

以后要交出的真实结果：
    .kicad_pcb 的路径，加上一份尚未执行的板修改说明。
    只有封装、已经摆放、已经布线，是三种不同完成度。
    调用方必须说明这一轮要求哪一种，本文件不把空板当成布线完成。
"""
