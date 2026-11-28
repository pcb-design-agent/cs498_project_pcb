# PCB 助手

通过 Claude 自主选择并调用本地工具，创建 KiCad 工程、生成原理图和 PCB、检查 ERC/DRC，并导出设计文件。命令行和 KiCad 插件窗口使用同一个执行器。

模型只提交工具名和参数；程序执行工具后，把真实结果或错误返回模型，继续下一轮。每次任务有独立的运行目录，并限制模型轮数和工具调用次数。

## 环境与配置

- 主程序需要 Python 3.10 或以上；模型 HTTP 调用使用 Python 标准库。
- 当前 `pcb_agent_tools.py` **只接受 KiCad 9.x**，需要对应的 `kicad-cli`、符号库和封装库。执行 PCB 操作的 Python 还必须能 `import pcbnew`。
- 插件窗口可以使用另一套 Python / KiCad 环境；通过 `KICAD_PYTHON` 指向 KiCad 9 的 Python，工具在独立子进程执行。
- 自动布线另需 Freerouting JAR 及兼容的 Java；不配置时仍可使用手动走线工具。

先配置环境变量，路径换成自己的实际安装位置：

```sh
export ANTHROPIC_API_KEY='你的 API 密钥'
export ANTHROPIC_MODEL='你的账户可用的 Claude 模型 ID'
export KICAD_PYTHON='/实际路径/能导入pcbnew的Python'
export KICAD_CLI='/实际路径/KiCad9/kicad-cli'
export NGSPICE='/实际路径/ngspice'
export KICAD9_SYMBOL_DIR='/实际路径/KiCad9/symbols'
export KICAD9_FOOTPRINT_DIR='/实际路径/KiCad9/footprints'
# 可选：自动布线
export FREEROUTING_JAR='/实际路径/freerouting.jar'
```

也可以通过 `API_KEY_FILE` 指定仓库外的密钥文件。不要把密钥提交到 Git。未配置 `KICAD_PYTHON` 时，工具使用启动主程序的 Python；KiCad 路径和库目录可使用工具内置的自动发现。

`PCB_MAX_TOOL_ROUNDS`（默认 24）限制模型请求轮数；`PCB_MAX_TOOL_CALLS`（默认 80）限制一次任务的工具调用总数。二者必须是正整数。

## 命令行运行

在仓库根目录执行：

```sh
python -m app.cli "创建一个 5V 输入、LED 和限流电阻的工程，完成原理图、PCB 和 ERC/DRC 检查"
```

模型会根据需求调用 KiCad 工具，以及原理图画完之后的 RAG 验证和 ngspice 仿真。仅计算参数或查询元件的任务不一定生成原理图或 PCB，命令行只显示实际存在的文件路径。检查或仿真发现设计问题时，报告会返回模型用于修正；达到调用限制或环境配置错误时，会保留已有日志和文件并报告失败。

仿真需要本机可执行的 `kicad-cli` 和 `ngspice`。可以用 `KICAD_CLI`、`NGSPICE` 指定程序，用 `NGSPICE_TIMEOUT` 指定仿真超时（秒，默认 60）。仿真检查的是生成 PCB 所用的原理图网表，不代替 DRC，也不计算走线电阻。

运行输出保存在 `runs/<run_id>/`，工具工程位于该目录下的 `projects/`。`model.json` 保存模型轮次，`conversation.json` 保存消息历史，`tool_calls.json` 保存有序调用及结果，`events.jsonl` 保存界面事件，`result.json` 保存最终状态与产物。这些目录已被 Git 忽略。

`completed` 表示模型正常结束本次任务，不等同于设计已通过全部检查；检查结果以实际 ERC/DRC 报告为准。最终观察到的检查不通过时状态为 `design_invalid`，未解决的工具执行错误为 `tool_error`，API、协议或调用上限错误为 `failed`。CLI 对未完成或失败任务返回非零退出码。

## KiCad 插件窗口

安装 `plugin/requirements.txt` 中的依赖，并把 `plugin/` 放入相应 KiCad 版本的用户插件目录。由 PCB 编辑器工具栏启动插件后，输入需求并点击“生成”，窗口会逐步显示模型和工具事件。

“生成”当前创建和修改磁盘上的独立工程，不会自动改写编辑器里打开的 PCB。生成后在 KiCad 中打开输出文件查看。“读取当前 PCB”仍通过 IPC 读取当前编辑器中的板；这是与文件工具分开的通道。若窗口由 KiCad 10 启动，仍需单独配置 KiCad 9 的工具环境。

## 代码入口

- `app/agent/runner.py`：模型与工具之间的循环、调用限制、事件和结果记录。
- `app/llm/client.py`：Anthropic Messages API 请求，传递工具定义和完整消息历史。
- `app/tools/pcb_tool_definitions.py`：提供给模型的工具说明及参数 schema。
- `app/tools/pcb_agent_tools.py`：实际工具实现与 `KiCadToolBridge` 子进程接口。
- `app/config.py`：模型、密钥、解释器和调用上限配置。

旧的 `app/generation/` 和 `Circuit` JSON 生成代码仍保留，但新的工具循环不会把旧格式数据直接传给新工具。实时自动改当前打开的板尚未接入这条流程。

原理图画完后的验证：

- `verify_design` 从 `app/verification/knowledge/design_rules.json` 检索与这张图和用户要求相关的资料，只执行检索结果点名的规则。
- `export_spice_netlist` 用 kicad-cli 导出当前原理图的 spice 网表。
- `run_ngspice` 在这份网表上运行批处理仿真。调用方给出的电压范围不满足时，结果是 `metric_miss`，不是工具崩溃。

## 验证

```sh
python -m unittest discover -s tests -v
```

自动测试使用模拟模型响应和工具执行，覆盖工具循环、错误返回、调用限制及入口行为，不需要真实 API 密钥或 KiCad。真实 API、KiCad 文件生成、Freerouting 和插件界面仍需在配置好环境后做集成验证。

## 当前进度

前端进度：现在可以生成，读取 PCB 设计，但是无法生成完整的工程文件，需要以此调整 prompt。

后端进度：原理图画完后可以做 RAG 验证，并用 ngspice 仿真检查生成 PCB 所用的网表。

打开方式：

1. 安装 KiCad 10。
2. 在 偏好设置 → 插件 里启用 KiCad API。
3. 把仓库里的 plugin 目录接到 KiCad 的用户插件目录（Windows 是 文档\KiCad\10.0\plugins\）。
4. 完全退出 KiCad 再打开。第一次要等它装完 plugin/requirements.txt，按钮才会出现。
5. 进入 PCB 编辑器。
6. 点顶部工具栏最右侧的蓝色图标，提示是「打开 PCB 助手」。
