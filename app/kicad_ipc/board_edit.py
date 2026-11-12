"""读取并修改当前打开的 PCB。

板的本体在 KiCad 编辑器的内存里。用户可能还没保存，所以当前状态以编辑器为准，
不以磁盘上的 .kicad_pcb 为准。

谁可以调用它：
    app/agent/runner.py。

它可以调用谁：
    app/kicad_ipc/connection.py。

禁止：
    不调用模型，不写原理图，不运行 ngspice 或 kicad-cli。
    不在本文件里规划「应该把元件放到哪」。位置来自 generation/pcb.py 给出的修改说明。
    不覆盖刚刚被用户改过的对象。写入前重新读取目标，核对这些项：
        目标是否还在；
        位置是否仍是规划时看到的位置；
        对象是否被锁定；
        坐标和单位是否合法；
        编辑器是否正忙。
    任一不满足，就把冲突交回执行器，不写入。
    超时之后先查询这次修改是否已经出现在板上，再决定要不要重试，避免同一个封装被放两次。

以后要交出的真实结果：
    读取：当前封装的稳定标识、参考名、位置、锁定状态。
    写入：一次提交到 KiCad 撤销栈的修改；或一份说明冲突原因的失败结果。
    多项修改合成一次撤销，使用户可以单独撤销助手的这一步。
"""

from __future__ import annotations

from app.kicad_ipc.connection import KiCadConnectionError, open_client


def summarize_open_board() -> str:
    """读取当前打开的板，返回封装数量。位置和锁定状态还没有从这里交出。"""
    kicad = open_client()
    try:
        footprints = kicad.get_board().get_footprints()
    except KiCadConnectionError:
        raise
    except Exception as exc:
        raise KiCadConnectionError(f"读不到当前打开的板: {exc}") from exc
    return f"已连上 KiCad，当前板有 {len(footprints)} 个封装。"
