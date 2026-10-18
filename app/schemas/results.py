"""工具的观察结果，以及整次运行的判定。

ToolResult 由外部工具的适配模块写入，一个工具调用对应一份。
字段以后包括：
    tool_name
    status：ok，或 tool_error。
        进程没启动、超时、退出码非零，都是 tool_error。
        适配模块不判断电压是否达标。
    exit_code
    message
    artifact_paths：日志、网表、波形等真实输出文件的路径。

RunResult 由 app/verification/requirements.py 写入，一轮结束对应一份。
字段以后包括：
    status：pass、design_invalid、metric_miss、tool_error。
    summary：给人看的一句原因。
    tool_results：这一轮收集到的 ToolResult。
    iteration：第几轮。

谁可以读取：
    执行器用 status 决定停止、报告环境问题，还是再叫模型。
    存储模块把它们写入 runs/。
    插件只显示执行器转成事件之后的文字，不直接解释 RunResult。
"""
