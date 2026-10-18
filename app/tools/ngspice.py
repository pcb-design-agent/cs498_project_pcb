"""用批处理方式运行 ngspice，并取回测量值。

官方支持 batch 模式，把结果写到文件。第一版不链接 ngspice 的动态库。

谁可以调用它：
    app/agent/runner.py。

它可以调用谁：
    app/tools/process.py。
    app/config.py，取得 ngspice 的路径和超时。

禁止：
    不自己写网表，不修改原理图来让仿真变容易。
    输入网表必须是本轮 kicad-cli 从本轮原理图导出的那一份。
    不判断测量值是否落在合格区间里。它只解析 ngspice 实际打印或写到文件里的数。
    不在仿真不收敛时悄悄换分析条件再跑。分析条件属于任务的一部分，要改必须被记录。

以后要交出的真实结果：
    一份 ToolResult。
    进程失败或超时：tool_error，并保留日志路径。
    进程正常结束：ok，artifact 里是日志、波形和解析出的测量值。
    正常结束但电压不在范围内，仍是 ok；metric_miss 由验证模块来写。
"""
