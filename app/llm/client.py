"""调用模型，并把回复检查成结构化电路。

谁可以调用它：
    app/agent/runner.py。

它可以调用谁：
    app/config.py，读取模型名称和密钥所在的环境变量。
    app/llm/prompts/ 里的说明。
    app/schemas/circuit.py，检查模型输出的字段。
    app/schemas/task.py，读取需求和合格指标。
    app/storage/workspace.py，保存模型原文和 token 用量。

禁止：
    不循环修理。循环在执行器里。
    不写 KiCad 文件，不连接 IPC，不运行 ngspice。
    不把未通过 schema 的文本当成一份电路继续往下传。
    不在源码里写入密钥。

以后要交出的真实结果：
    一份通过 circuit schema 的电路；或者一次明确的模型通信失败。
    通信失败算工具没跑起来，不算电路设计错误。
"""
