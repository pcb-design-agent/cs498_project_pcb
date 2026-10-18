"""一份电路的内部表示。这是模型唯一允许产出的设计本体。

KiCad 文件和 ngspice 网表都从这里生成，所以仿真的电路和写成文件的电路是同一份。

谁可以写入：
    app/llm/client.py，而且必须先通过这里的字段检查。

谁可以读取：
    app/generation/schematic.py
    app/generation/pcb.py
    app/agent/runner.py
    app/storage/workspace.py

字段以后包括：
    components：每个元件的参考名、类型、参数值、封装。
    connections：引脚之间的连接关系。
    outputs：需要测量的命名节点，以及它对应哪个引脚。

禁止：
    不包含 KiCad 的 s 表达式。
    不包含已经铺好的铜皮坐标。几何布置由 generation/pcb.py 和 IPC 模块处理。
    不在这个文件里放任何一块具体电路。
"""
