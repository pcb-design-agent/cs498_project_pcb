# 当前架构

命令行与插件窗口共用 `app/agent/runner.py`。执行器负责请求模型、执行工具、保存观察结果并决定何时结束；插件只显示事件。

## 一次任务的调用流程

```mermaid
sequenceDiagram
  actor User as 用户
  participant Entry as CLI / 插件窗口
  participant Runner as 执行器
  participant LLM as Claude Messages API
  participant Bridge as KiCadToolBridge
  participant Tools as KiCad 9 工具进程
  participant Store as runs/运行目录

  User->>Entry: 输入需求
  Entry->>Runner: DesignTask
  Runner->>Store: 建立独立运行目录
  loop 在模型轮数和工具调用次数上限内
    Runner->>LLM: 需求、工具定义、完整消息历史
    LLM-->>Runner: 文本及 tool_use
    Runner->>Store: 记录模型响应
    loop 顺序执行本轮工具调用
      Runner->>Bridge: 工具名和参数
      Bridge->>Tools: JSON 标准输入
      Tools-->>Bridge: 实际结果或错误
      Bridge-->>Runner: 结构化反馈
      Runner->>Store: 记录工具反馈
      Runner-->>Entry: 步骤事件及真实产物路径
    end
    Runner->>LLM: tool_result
  end
  Runner->>Store: 保存最终结果
  Runner-->>Entry: 摘要及已生成文件路径
```

工具定义通过请求的 `tools` 字段发送给模型。每个 `tool_use` 对应一个 `tool_result`，保留原来的调用 ID。执行器会保存完整 assistant 内容，再把本轮所有工具结果作为紧接其后的 user 消息返回；工具错误也会返回模型，以便调整参数或修正设计。

模型不能直接运行任意 Python；执行器只接受注册的工具名。对同一工程的修改按顺序执行。模型轮数和工具调用总数均有上限，达到限制时停止并保留已有文件和日志。

运行目录保存 `task.json`、`model.json`、`conversation.json`、`tool_calls.json`、`events.jsonl` 和 `result.json`。最终结果包含任务状态、摘要、实际存在的原理图和 PCB、工程与检查记录以及调用计数；已过期的 PCB 不作为有效产物显示。

`completed` 表示模型正常结束，`design_invalid` 表示最新观察到的检查仍有违规或 PCB 已过期，`tool_error` 表示工具执行错误尚未解决。API、协议和上限错误记录为 `failed` 并向入口抛出 `ModelError` 或 `AgentError`。仅有 `completed` 不代表已完成电气或实物验证；ERC/DRC 违规通过工具的正常反馈（`passed: false`）交给模型修复。

## 文件、版本与工程状态

本地工具在 `runs/<run_id>/projects/` 下工作。新工程必须先通过 `create_project` 建立，以生成 `agent_state.json`；后续原理图、PCB、检查和导出都使用同一工程路径。

`PCBTools` 当前只支持 **KiCad 9.x**。主程序使用 `KiCadToolBridge` 启动独立工具进程：配置 `KICAD_PYTHON` 时使用指定解释器，否则使用主程序的解释器。工具继承 `KICAD_CLI`、`KICAD9_SYMBOL_DIR`、`KICAD9_FOOTPRINT_DIR` 和 `FREEROUTING_JAR` 等环境变量。运行 PCB 操作的解释器必须能导入对应版本的 `pcbnew`。

旧的 `app/generation/` 按 KiCad 10 格式写文件，其 `Circuit` 数据结构与新工具需要的符号、封装及网络字典不同。新执行器不混用这两条生成路径，也不把旧文件当作已有工具工程。

## 插件与正在打开的板

```mermaid
flowchart TD
  Panel["plugin/panel.py<br/>窗口与按钮"] --> Worker["plugin/worker.py<br/>后台线程与事件队列"]
  CLI["app/cli.py"] --> Runner["app/agent/runner.py"]
  Worker --> Runner
  Runner --> LLM["app/llm/client.py<br/>模型请求"]
  Runner --> Executor["工具调度与 KiCadToolBridge"]
  Executor --> Tools["pcb_agent_tools.py<br/>KiCad 9 文件工具"]
  Tools --> Files["runs/运行目录/projects"]
  Runner --> Store["app/storage<br/>消息、结果与事件"]
  Runner --> IPC["app/kicad_ipc<br/>读取正在打开的板"]
  IPC --> Editor["KiCad PCB 编辑器"]
```

生成工具操作磁盘工程，不自动同步到编辑器里当前打开的 PCB。插件的“读取当前 PCB”使用 IPC，依赖 KiCad 启动插件时提供的连接信息；它与新工具生成流程独立。

窗口通过后台线程接收逐步事件，工具执行不会占用界面线程。任务结束时，CLI 和插件展示执行器提供的摘要、错误和真实文件路径，不把仅完成参数计算的任务描述为已经生成 PCB。

## 已实现与待接入

已实现：模型自主选择工具；工具执行和错误反馈循环；工程创建、原理图、PCB、ERC/DRC、排布、走线、铜区和导出的工具接口；独立运行记录；调用限制；CLI 与插件共用执行器；IPC 读取当前板。

待集成验证：真实模型 API、目标机器上的 KiCad 9 环境、Freerouting 及插件完整交互。工具自身的实现范围与错误报告仍是判断能力的依据。

已接入：画完原理图后，模型可以调用 `verify_design` 做检索式规则检查，再调用 `export_spice_netlist` 和 `run_ngspice`。仿真使用 kicad-cli 从当前原理图导出的网表，也就是后面 `build_pcb` 采用的连接关系；它不计算铜皮。测量值是否合格由 `app/verification/requirements.py` 判定，ngspice 适配层只解析日志。

尚未接入：对当前打开板的模型自主修改，以及与用户同时编辑时的冲突处理。

旧路径上的 `propose_circuit` 仍会按 `app/generation/symbols.py` 里的元件表生成 JSON schema，并可以带着上一轮的问题再问一次。`app/verification/circuit_check.py` 可以在写文件前对照用户原话检查结构化电路。当前工具循环不调用旧的 `propose_circuit` 那一步；原理图画完后的检查走 `verify_design` 和 ngspice 工具。
