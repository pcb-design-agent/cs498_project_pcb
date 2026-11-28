"""ngspice 工具集合。

模型只能看到这里声明的两个工具：
    export_spice_netlist：让 kicad-cli 从当前原理图导出 spice 网表。
    run_ngspice：只仿真这份导出的网表，并返回测量值。

网表内容来自 kicad-cli。本模块可以在它后面追加电源激励和分析语句，
因为原理图工具不放置仿真电源符号；激励不算进电路连接。
合格与否交给 app/verification/requirements.py，不在 ngspice 适配层里判断。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path

from app.tools.kicad_cli import export_spice_netlist
from app.tools.ngspice import analysis_converged, parse_measurements, run_batch
from app.verification.requirements import judge_simulation

TOOL_NAMES = ("export_spice_netlist", "run_ngspice")

tools = [
    {
        "name": "export_spice_netlist",
        "description": (
            "Export a SPICE netlist from the current schematic with kicad-cli. "
            "Call this after write_schematic and again after every schematic change. "
            "The netlist is the connectivity build_pcb uses; this tool does not run ngspice."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"project": {"type": "string"}},
            "required": ["project"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_ngspice",
        "description": (
            "Simulate the kicad-cli SPICE netlist exported for this schematic revision. "
            "sources are external stimuli such as 'V1 VIN 0 DC 5', not schematic edits. "
            "analyses are cards such as '.op' and '.print op v(vin)'. "
            "Optional expectations compare parsed measurements and can return metric_miss. "
            "This checks the netlist the PCB is built from. It does not simulate copper."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "sources": {"type": "array", "items": {"type": "string"}, "minItems": 0, "maxItems": 20},
                "analyses": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 20},
                "expectations": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "min": {"type": "number"},
                            "max": {"type": "number"},
                        },
                        "required": ["name"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["project", "sources", "analyses"],
            "additionalProperties": False,
        },
    },
]

_SOURCE = re.compile(
    r"^[VI][A-Za-z0-9_]{0,15}\s+"
    r"[A-Za-z0-9_.+\-]+\s+[A-Za-z0-9_.+\-]+\s+"
    r"(?:DC|AC|PULSE|SIN|EXP)\s*[0-9A-Za-z.+\-eE(),\s]{1,120}$",
    re.IGNORECASE,
)
_ANALYSIS = re.compile(
    r"^\.(?:op|tf|dc|tran|ac|print|meas|probe|options|temp|ic|noise)\b"
    r"[A-Za-z0-9_.,()+\-*/<>=\s]{0,180}$",
    re.IGNORECASE,
)
_FORBIDDEN = re.compile(r"(?:include|shell|system|fopen|\.write|\.save|\.lib\b|`)", re.IGNORECASE)
_DEVICE = re.compile(r"^[RCLDQMVIXEFGH][A-Za-z0-9_]*\s+\S+", re.IGNORECASE)


class NgspiceTools:
    """在运行目录里导出网表并调用 ngspice。"""

    def __init__(
        self,
        workspace: Path,
        ngspice: str | None = None,
        ngspice_timeout: float = 60,
        kicad_cli: str | None = None,
        kicad_timeout: float = 60,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.ngspice = ngspice or os.environ.get("NGSPICE", "").strip() or shutil.which("ngspice")
        self.ngspice_timeout = ngspice_timeout
        self.kicad_cli = kicad_cli or os.environ.get("KICAD_CLI", "").strip() or shutil.which("kicad-cli")
        self.kicad_timeout = kicad_timeout

    def call(self, name: str, arguments: dict) -> dict:
        try:
            if name == "export_spice_netlist":
                result = self.export_spice_netlist(**arguments)
            elif name == "run_ngspice":
                result = self.run_ngspice(**arguments)
            else:
                raise ValueError(f"Unknown ngspice tool: {name}")
            return {"ok": True, "result": result}
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc).strip() or type(exc).__name__,
                "error_type": type(exc).__name__,
            }

    def export_spice_netlist(self, project: str) -> dict:
        path, state, base = self._project(project)
        schematic = base.with_suffix(".kicad_sch")
        if not state.get("schematic_revision") or not schematic.is_file():
            raise ValueError("当前工程没有原理图，先调用 write_schematic。")
        netlist = base.with_suffix(".spice")
        if not self.kicad_cli:
            raise FileNotFoundError("找不到程序 kicad-cli")
        output = export_spice_netlist(
            schematic,
            netlist,
            kicad_cli=self.kicad_cli,
            timeout=self.kicad_timeout,
        )
        if output.timed_out:
            raise TimeoutError("kicad-cli 导出 spice 网表超时")
        if output.exit_code != 0 or not netlist.is_file():
            message = (output.stderr or output.stdout or "kicad-cli 没有写出 spice 网表").strip()
            raise RuntimeError(message[-2000:])
        text = netlist.read_text(encoding="utf-8", errors="replace")
        digest = hashlib.sha256(netlist.read_bytes()).hexdigest()
        manifest = {
            "schematic_revision": state["schematic_revision"],
            "netlist": str(netlist.resolve()),
            "sha256": digest,
        }
        (path / "spice_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return {
            "netlist": str(netlist.resolve()),
            "schematic_revision": state["schematic_revision"],
            "sha256": digest,
            "device_count": device_count(text),
            "preview": text[:8000],
        }

    def run_ngspice(self, project: str, sources: list[str], analyses: list[str], expectations=None) -> dict:
        path, state, _base = self._project(project)
        manifest = self._manifest(path, state)
        netlist = Path(manifest["netlist"])
        raw = netlist.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != manifest["sha256"]:
            raise ValueError("导出的 spice 网表已被改动，请重新调用 export_spice_netlist。")
        source_cards = _cards(sources, _SOURCE, "sources")
        analysis_cards = _cards(analyses, _ANALYSIS, "analyses")
        if not analysis_cards:
            raise ValueError("至少要给一条分析语句，例如 .op。")
        _check_expectations(expectations)
        text = raw.decode("utf-8", "replace")
        devices = device_count(text)
        if devices == 0:
            verdict = judge_simulation(
                {},
                expectations,
                converged=False,
                note="kicad-cli 导出的网表里没有可仿真器件，不能用来验证这块 PCB 的电路。",
            )
            return _simulation_result(
                verdict,
                measurements={},
                converged=False,
                netlist=netlist,
                digest=digest,
                deck=None,
                log=None,
                exit_code=None,
                expectations=expectations,
            )
        if not self.ngspice:
            raise FileNotFoundError("找不到程序 ngspice")
        sim = path / "sim"
        sim.mkdir(exist_ok=True)
        deck = sim / "deck.cir"
        deck.write_text(build_deck(text, source_cards, analysis_cards), encoding="utf-8")
        log = sim / "ngspice.log"
        output = run_batch(deck, ngspice=self.ngspice, timeout=self.ngspice_timeout, log_path=log)
        if output.timed_out:
            raise TimeoutError("ngspice 仿真超时，没有自动更换分析条件。")
        if output.exit_code not in (0, 1):
            raise RuntimeError(f"ngspice 退出码 {output.exit_code}：" + _tail(log.read_text(encoding="utf-8", errors="replace")))
        log_text = log.read_text(encoding="utf-8", errors="replace")
        measurements = parse_measurements(log_text)
        converged = analysis_converged(log_text, output.exit_code)
        note = "" if converged else "ngspice 没有算出工作点。日志：" + _tail(log_text)
        verdict = judge_simulation(measurements, expectations, converged=converged, note=note)
        return _simulation_result(
            verdict,
            measurements=measurements,
            converged=converged,
            netlist=netlist,
            digest=digest,
            deck=deck,
            log=log,
            exit_code=output.exit_code,
            expectations=expectations,
        )

    def _project(self, project: str) -> tuple[Path, dict, Path]:
        path = Path(project).expanduser()
        path = (path if path.is_absolute() else self.workspace / path).resolve()
        if not path.is_relative_to(self.workspace):
            raise ValueError("Project must be inside the configured workspace")
        state_path = path / "agent_state.json"
        if not state_path.is_file():
            raise ValueError("工程状态不存在，先调用 create_project。")
        state = json.loads(state_path.read_text(encoding="utf-8"))
        name = state.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("工程状态缺少 name")
        return path, state, path / name

    def _manifest(self, path: Path, state: dict) -> dict:
        file = path / "spice_manifest.json"
        if not file.is_file():
            raise ValueError("还没有导出 spice 网表，先调用 export_spice_netlist。")
        manifest = json.loads(file.read_text(encoding="utf-8"))
        if manifest.get("schematic_revision") != state.get("schematic_revision"):
            raise ValueError("原理图已经更新，请重新调用 export_spice_netlist。")
        netlist = Path(str(manifest.get("netlist", ""))).resolve()
        if not netlist.is_file() or not netlist.is_relative_to(self.workspace):
            raise ValueError("spice 网表不在本次运行目录里，请重新导出。")
        manifest["netlist"] = str(netlist)
        return manifest


def build_deck(netlist: str, sources: list[str], analyses: list[str]) -> str:
    """保留导出网表的器件行，只把最后的 .end 挪到激励和分析之后。"""
    lines = netlist.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and lines[-1].strip().lower() == ".end":
        lines = lines[:-1]
    body = "\n".join(lines).rstrip()
    extra = "\n".join([*sources, *analyses])
    return f"{body}\n{extra}\n.end\n"


def device_count(netlist: str) -> int:
    count = 0
    for line in netlist.splitlines():
        stripped = line.split("*", 1)[0].strip()
        if _DEVICE.match(stripped):
            count += 1
    return count


def _cards(lines: list[str], pattern: re.Pattern[str], label: str) -> list[str]:
    if not isinstance(lines, list):
        raise ValueError(f"{label} 必须是字符串列表")
    if len(lines) > 20:
        raise ValueError(f"{label} 最多 20 行")
    cleaned = []
    for line in lines:
        if not isinstance(line, str):
            raise ValueError(f"{label} 里的每一行都必须是字符串")
        card = " ".join(line.strip().split())
        if not card:
            raise ValueError(f"{label} 不能有空行")
        if _FORBIDDEN.search(card) or not pattern.match(card):
            raise ValueError(f"不允许的仿真语句: {card}")
        cleaned.append(card)
    return cleaned


def _check_expectations(expectations) -> None:
    if expectations is None:
        return
    if not isinstance(expectations, list) or len(expectations) > 20:
        raise ValueError("expectations 必须是最多 20 条的列表")
    for item in expectations:
        if not isinstance(item, dict):
            raise ValueError("expectations 的每一项都必须是对象")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("expectations.name 不能是空的")
        low, high = item.get("min"), item.get("max")
        if low is None and high is None:
            continue
        for label, value in (("min", low), ("max", high)):
            if value is not None and type(value) not in (int, float):
                raise ValueError(f"expectations.{label} 必须是数字")
        if low is not None and high is not None and low > high:
            raise ValueError("expectations 的 min 不能大于 max")


def _simulation_result(
    verdict: dict,
    *,
    measurements: dict,
    converged: bool,
    netlist: Path,
    digest: str,
    deck: Path | None,
    log: Path | None,
    exit_code: int | None,
    expectations,
) -> dict:
    return {
        "passed": verdict["status"] == "pass",
        "converged": converged,
        "measurements": measurements,
        "expectations": expectations or [],
        "verdict": verdict,
        "netlist": str(netlist),
        "netlist_sha256": digest,
        "deck": str(deck) if deck else None,
        "log": str(log) if log else None,
        "exit_code": exit_code,
        "validates": "kicad-cli 从当前原理图导出的网表。build_pcb 按这份连接关系生成 PCB。仿真不检查铜皮几何。",
    }


def _tail(text: str, limit: int = 800) -> str:
    compact = " ".join(text.split())
    return compact[-limit:]
