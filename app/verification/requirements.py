"""根据真实的工具结果和任务指标，写下这一轮的判定。

四种 status 的含义要分开，执行器据此决定下一步：

    pass：检查和仿真都完成，指标也满足。
    design_invalid：工具跑完了，但原理图、网表或 PCB 报告里有设计错误，或仿真不收敛。
    metric_miss：仿真正常结束，但测量值不在任务给出的范围内。
    tool_error：程序没装、超时、IPC 连不上、模型通信失败。

谁可以调用它：
    app/agent/runner.py。

它可以调用谁：
    app/schemas/task.py，只读合格指标。
    app/schemas/results.py，读取 ToolResult，写入 RunResult。

禁止：
    不运行 KiCad、ngspice 或模型。
    不修改电路来让判定变成通过。
    不把 tool_error 送给模型当作「请重画电路」的理由。
    指标的数字来自任务和仿真输出文件，不在这里写死某个电路的期望电压。

以后要交出的真实结果：
    一份 RunResult。summary 要能直接显示在插件窗口里。
"""
