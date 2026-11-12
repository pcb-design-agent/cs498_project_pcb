"""不打开插件窗口时的入口。

在仓库根目录运行：

    python -m app.cli "一个 5V 电源、220 欧电阻和 LED 串联到地"
"""

from __future__ import annotations

import sys
import uuid
from datetime import datetime

from app.agent.runner import AgentError, generate
from app.config import ConfigError, load_config
from app.llm.client import ModelError
from app.schemas.task import DesignTask


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help"}:
        print('用法: python -m app.cli "电路需求"')
        return 0 if args else 2
    prompt = " ".join(args).strip()
    if not prompt:
        print("请写出要生成的电路。", file=sys.stderr)
        return 2
    try:
        config = load_config()
        run_id = datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
        result = generate(DesignTask(run_id, prompt), config)
    except (AgentError, ConfigError, ModelError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"运行目录: {result.run_dir}")
    if result.schematic is not None:
        print(f"原理图: {result.schematic}")
    if result.pcb is not None:
        print(f"PCB: {result.pcb}")
    print(result.summary)
    return 0 if result.status == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
