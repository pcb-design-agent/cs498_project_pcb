"""建立到正在运行的 KiCad 的 IPC 连接。

KiCad 启动插件时会提供：
    KICAD_API_SOCKET：Windows 上是命名管道的路径。
    KICAD_API_TOKEN：这一次 KiCad 进程的令牌。令牌变了，说明 KiCad 重启过。

谁可以调用它：
    app/kicad_ipc/board_edit.py。
    其他模块不自己新建连接。一次运行内复用这一条连接。
    官方说明并行开多条连接也不会让 KiCad 并行执行。

它可以调用谁：
    app/config.py。
    以后调用 kicad-python 的连接对象。

禁止：
    不修改板。
    不读网表，不调用 kicad-cli。
    不在连接失败时改成读取某个样例文件冒充当前板。

以后要交出的真实结果：
    一个已经连上当前 KiCad 的客户端，以及它报告的 KiCad 版本。
    连不上时返回 tool_error，说明 API server 没开、令牌无效，或没有正在运行的编辑器。
"""
