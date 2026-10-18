"""把结构化电路写成 .kicad_sch。

KiCad 9 和 10 的 IPC 不能编辑原理图，所以电气连接只能先落成文件。
kicad-cli 再从这个文件导出网表。仿真因此对应的是这一版原理图。

谁可以调用它：
    app/agent/runner.py。

它可以调用谁：
    app/schemas/circuit.py，只读。
    写入位置由 app/storage/workspace.py 提供。

禁止：
    不调用模型。
    不连接 IPC。
    不运行 kicad-cli 或 ngspice。
    不发明电路里没有的元件。符号和封装必须能对应到电路里的参考名。

以后要交出的真实结果：
    一个 KiCad 能打开的原理图路径。
    打不开或参考名对不上时，返回失败，不返回一个看起来像成功的路径。
"""
