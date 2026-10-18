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
