"""插件窗口能够显示的事件。

执行器是唯一写入者。窗口只按 type 显示，不从事件反推下一步该调用哪个工具。

类型以后包括：
    user_message：用户刚提交的原话。
    step_started：某个阶段开始。阶段名用 read_board、propose、apply_board、
        write_files、check、simulate、judge。
    step_finished：该阶段结束，附一句人和日志都能看懂的结果。
    assistant_message：这一轮结束时给用户的简短说明。
    run_finished：整次运行停止，附最终 status。

字段以后包括：
    type
    step
    message
    artifact_paths

禁止：
    不把模型的内部推理放进事件。
    不在事件里重复塞一整块 PCB 的绘图数据。板的显示由 KiCad 负责。
"""
