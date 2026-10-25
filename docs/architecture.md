# 架构图

先看第 1 张，再看第 2 张。第 3 张规定谁可以调用谁。第 4 张说明一次运行里数据怎么变。

开发目标先按 **KiCad 9 或 10**。这两版里，插件只能挂在 PCB 编辑器上，而且只能通过 IPC 改「正在打开的板」。原理图编辑、以及从 IPC 里导出网表，要到 KiCad 11 才有。所以原理图、ERC、DRC、网表导出走 `kicad-cli` 和文件。小组如果统一改用 KiCad 11，再把原理图那一扇门从文件换成 IPC，上面的执行器不用推倒。

## 1. 桌面上有两个窗口

用户看见并亲手修改的板，是 KiCad PCB 编辑器。插件是 KiCad 工具栏启动的另一个进程，自己开一个窗口，放在 KiCad 旁边。这个窗口里只有对话、步骤和按钮。它不画板。

```mermaid
flowchart TB
  user["用户"]

  subgraph visible ["用户看见的两个窗口"]
    editor["KiCad PCB 编辑器<br/>板的本体，用户可直接改"]
    panel["插件窗口 plugin/panel.py<br/>对话、步骤、生成按钮"]
  end

  user --> editor
  user --> panel

  panel -->|"把需求交给"| worker["plugin/worker.py<br/>后台线程，避免窗口卡住"]
  worker --> runner["app/agent/runner.py<br/>唯一的调度者"]

  runner -->|"读板、改板"| ipc["app/kicad_ipc<br/>IPC 管道"]
  ipc --> editor

  runner --> llm["app/llm/client.py"]
  runner --> gen["app/generation<br/>同一份电路写成文件"]
  runner --> kcli["app/tools/kicad_cli.py"]
  runner --> spice["app/tools/ngspice.py"]
  runner --> judge["app/verification"]
  runner --> store["app/storage<br/>runs/一次运行一份目录"]

  gen --> store
  kcli --> store
  spice --> store
```

KiCad 不会把我们的窗口嵌进它自己的边栏。它只在 PCB 编辑器工具栏放一个按钮。按下后启动 `plugin/panel.py`，并给这个进程两个环境变量：`KICAD_API_SOCKET`（Windows 上是命名管道）和 `KICAD_API_TOKEN`。改板只走这条管道。

## 2. 按一次「生成」时发生的事

窗口把用户的原话交给执行器，然后继续响应点击。执行器每做完一步，就往队列里放一条事件，窗口只负责把事件显示出来。板上的变化出现在 KiCad 里。

```mermaid
sequenceDiagram
  actor User as 用户
  participant Panel as 插件窗口
  participant Worker as 后台线程
  participant Runner as 执行器
  participant IPC as KiCad IPC
  participant Editor as PCB 编辑器
  participant LLM as 模型
  participant CLI as kicad-cli
  participant Spice as ngspice

  User->>Panel: 输入需求并按下生成
  Panel->>Worker: 交出这句需求
  Worker->>Runner: 开始一轮
  Runner->>IPC: 读取当前打开的板
  IPC->>Editor: 向正在运行的编辑器要板
  Editor-->>Runner: 当前元件、位置、锁定状态
  Runner->>LLM: 需求、当前板、合格指标、上一轮真实错误
  LLM-->>Runner: 结构化电路
  Runner->>IPC: 把电路对应的修改写到打开的板上
  IPC->>Editor: 编辑器里的板发生变化
  Note over Editor: 用户在这里看见修改，不在插件窗口里看见板
  Runner->>CLI: 检查已保存工程，并导出网表
  CLI-->>Runner: 检查报告和网表路径
  Runner->>Spice: 用这份网表做批处理仿真
  Spice-->>Runner: 日志和测量值
  Runner->>Runner: 判定通过、设计不合法、指标未达标，或工具没跑起来
  Runner-->>Panel: 追加步骤事件
  Panel-->>User: 窗口里多出这一步的结果
```

判定若未通过，并且还没到最大修改次数，执行器把这次的真实报告再交给模型，重复「改板 → 检查 → 仿真 → 判定」。模型不决定要不要调用 ngspice。检查和仿真每一轮都跑。

用户在 KiCad 里改动了同一个元件时，执行器在写入前再读一次板。对象和预期不一致，这一步就停，用新状态重新规划。不自动合并两个人的修改。

## 3. 谁可以调用谁

箭头表示「可以调用」。没有箭头，就不可以调用。插件窗口到不了模型、KiCad 和 ngspice。

```mermaid
flowchart TD
  panel["plugin/panel.py"] --> worker["plugin/worker.py"]
  worker --> runner["app/agent/runner.py"]
  course["app/cli.py"] --> runner

  runner --> llm["app/llm/client.py"]
  runner --> genSch["app/generation/schematic.py"]
  runner --> genPcb["app/generation/pcb.py"]
  runner --> ipc["app/kicad_ipc/board_edit.py"]
  runner --> kcli["app/tools/kicad_cli.py"]
  runner --> ng["app/tools/ngspice.py"]
  runner --> ver["app/verification/requirements.py"]
  runner --> store["app/storage/workspace.py"]

  ipc --> conn["app/kicad_ipc/connection.py"]
  kcli --> proc["app/tools/process.py"]
  ng --> proc

  llm --> circuit["app/schemas/circuit.py"]
  genSch --> circuit
  genPcb --> circuit
  ver --> results["app/schemas/results.py"]
  runner --> events["app/schemas/events.py"]
  panel --> events
```

`app/cli.py` 是不打开插件窗口时的入口，供课程里重复跑同一条流程。它和插件窗口调用同一个执行器。

## 4. 一次运行里，数据怎么交接

每一格只有一个写入者。后面的步骤只读前面交出来的结果。

```mermaid
flowchart LR
  task["任务 schemas/task.py<br/>写入者：窗口或命令行"]
  board0["当前板<br/>写入者：用户和 KiCad"]
  design["结构化电路 schemas/circuit.py<br/>写入者：模型，经 schema 检查"]
  live["打开的 PCB<br/>写入者：kicad_ipc"]
  files["原理图和 PCB 文件<br/>写入者：generation"]
  net["网表和检查报告<br/>写入者：kicad_cli"]
  meas["仿真日志和测量值<br/>写入者：ngspice"]
  verdict["判定 schemas/results.py<br/>写入者：verification"]
  shown["窗口事件 schemas/events.py<br/>写入者：runner"]

  task --> design
  board0 --> design
  design --> live
  design --> files
  files --> net
  net --> meas
  meas --> verdict
  verdict --> shown
  verdict -->|"未通过且仍可修改"| design
```

原理图文件和仿真网表都从同一份结构化电路来。仿真通过时，测到的就是这轮生成的那块电路。

KiCad 9 和 10 有两扇门，不要合成一个函数：

| 门 | 代码 | 碰得到什么 |
| --- | --- | --- |
| IPC | `app/kicad_ipc/` | 正在运行的 PCB 编辑器里的那块板 |
| 命令行 | `app/tools/kicad_cli.py` | 磁盘上的工程：ERC、DRC、导出网表 |

ngspice 只吃网表文件，所以它跟在命令行这扇门后面。移动一个封装，在没有寄生参数时，不改变理想电路的仿真结果。电气修改看原理图和网表，几何修改看 PCB。

## 和这四张图对应的文件

```text
cs498_project_pcb/
├── docs/architecture.md
├── plugin/
│   ├── plugin.json          KiCad 用来发现并启动插件
│   ├── panel.py             旁边那个窗口
│   └── worker.py            窗口和执行器之间的线程
└── app/
    ├── config.py            路径、超时、模型名，从环境变量读
    ├── cli.py               不打开窗口的入口
    ├── agent/runner.py      固定顺序的一轮循环
    ├── llm/client.py        调用模型，收回结构化电路
    ├── llm/prompts/         发给模型的说明
    ├── schemas/             任务、电路、工具结果、事件
    ├── generation/          电路 → 原理图文件和 PCB 文件
    ├── kicad_ipc/           连接并修改打开的板
    ├── tools/               子进程、kicad-cli、ngspice
    ├── verification/        判定
    └── storage/             runs/<run_id>/
```

已经实现的路径是：`python -m app.cli "电路需求"` 调用模型，把结构化电路写成 `design.kicad_sch` 和 `design.kicad_pcb`。实时改板、ERC/DRC 和 ngspice 还没有接上。
