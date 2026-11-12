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

from __future__ import annotations

import os

_client = None
_token = ""


class KiCadConnectionError(RuntimeError):
    """连不上正在运行的 KiCad。"""


def open_client():
    """连上当前 KiCad。同一次进程、同一个令牌复用这一条连接。"""
    global _client, _token

    socket_path = os.environ.get("KICAD_API_SOCKET", "").strip()
    token = os.environ.get("KICAD_API_TOKEN", "").strip()
    if not socket_path or not token:
        raise KiCadConnectionError(
            "没有 KiCad 连接信息。请从 PCB 编辑器的工具栏启动这个窗口。"
        )
    if _client is not None and _token == token:
        return _client
    try:
        from kipy import KiCad
    except ImportError as exc:
        raise KiCadConnectionError("当前 Python 没有安装 kicad-python。") from exc
    try:
        client = KiCad()
    except Exception as exc:
        raise KiCadConnectionError(f"连不上 KiCad: {exc}") from exc
    _client = client
    _token = token
    return client
