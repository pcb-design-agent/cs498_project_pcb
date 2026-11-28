"""根据真实的仿真输出和调用方给出的范围，写下这一轮的判定。

四种 status 的含义要分开，执行器据此决定下一步：

    pass：仿真正常结束；如果给出了范围，测量值也都落在里面。
    design_invalid：仿真进程跑完了，但没有收敛，或网表里没有可计算的电路。
    metric_miss：仿真正常结束，但测量值不在调用方给出的范围内。
    tool_error：程序没装、超时、通信失败。这个状态不在这里产生。

谁可以调用它：
    app/tools/ngspice_tools.py。

禁止：
    不运行 KiCad、ngspice 或模型。
    不修改电路来让判定变成通过。
    不把某个电路的期望电压写死在这里。范围只能来自这次调用。
"""

from __future__ import annotations


def judge_simulation(
    measurements: dict[str, float],
    expectations: list[dict] | None,
    *,
    converged: bool,
    note: str = "",
) -> dict:
    """返回 status 和一句可以直接放进结果里的 summary。"""
    if not converged:
        summary = note.strip() or "仿真没有得到可用的工作点。"
        return {"status": "design_invalid", "summary": summary}
    misses: list[str] = []
    for item in expectations or []:
        name = str(item["name"]).strip().lower()
        if name not in measurements:
            misses.append(f"没有测到 {name}")
            continue
        value = measurements[name]
        low = item.get("min")
        high = item.get("max")
        if low is not None and value < low:
            misses.append(f"{name}={_format(value)} 低于 {low}")
        elif high is not None and value > high:
            misses.append(f"{name}={_format(value)} 高于 {high}")
    if misses:
        return {"status": "metric_miss", "summary": "仿真已结束，但" + "；".join(misses) + "。"}
    if expectations:
        return {"status": "pass", "summary": "仿真结束，测量值落在给出的范围内。"}
    if measurements:
        return {"status": "pass", "summary": "仿真正常结束，已记录测量值。"}
    return {"status": "pass", "summary": note.strip() or "仿真正常结束。"}


def _format(value: float) -> str:
    return f"{value:.6g}"
