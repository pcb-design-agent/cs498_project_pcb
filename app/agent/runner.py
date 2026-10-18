"""一轮生成的调度者。全仓库只有这个文件决定下一步调用谁。

固定顺序是：

    1. 通过 IPC 读取当前打开的板。
    2. 请模型给出一份结构化电路。修理轮次还要附上上一轮的真实判定。
    3. 把电路翻译成对这块板的修改，写入前再读一次相关对象。
       对象变了、被锁了，或编辑器正忙，就停止这一步，用新状态重新规划。
       不自动合并用户和助手对同一对象的修改。
    4. 通过 IPC 把修改写到打开的板上，并作为一步可撤销的提交。
    5. 把同一份电路写成原理图文件和 PCB 文件。
    6. 用 kicad-cli 做检查并导出网表。
    7. 用 ngspice 仿真这份网表。
    8. 请验证模块给出判定。
    9. 通过则停止。未通过且仍有修改次数，则回到第 2 步。

模型只提供电路内容。它不选择要不要检查、要不要仿真。

谁可以调用它：
    plugin/worker.py。
    app/cli.py。

它可以调用谁：
    app/llm/client.py
    app/generation/schematic.py
    app/generation/pcb.py
    app/kicad_ipc/board_edit.py
    app/tools/kicad_cli.py
    app/tools/ngspice.py
    app/verification/requirements.py
    app/storage/workspace.py
    app/config.py

禁止：
    不画界面，不读队列控件。
    不自己拼子进程命令。子进程只经过 tools/。
    不自己比较电压是否达标。比较只发生在 verification/。
    不在写入失败后盲目重试。先让 IPC 模块确认修改有没有已经生效。

以后要交出的真实结果：
    一次 RunResult，以及按发生顺序排列的事件。
    事件写入 runs/<run_id>/，同时交给调用方显示。
"""
