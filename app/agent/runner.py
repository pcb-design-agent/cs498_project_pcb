"""调度模型选择工具，顺序执行，并把真实结果交回模型。"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from app.config import Config
from app.llm.client import ModelError, request_tool_turn
from app.schemas.events import Event
from app.schemas.task import DesignTask
from app.storage.workspace import create_run
from app.tools.executor import ToolExecutor
from app.tools.pcb_tool_definitions import tools as TOOL_DEFINITIONS

_PROMPT_PATH = Path(__file__).resolve().parents[1] / "llm/prompts/tools.md"
_TOOL_NAMES = {tool["name"] for tool in TOOL_DEFINITIONS}
_BOARD_MUTATIONS = {"build_pcb", "place_components", "route_pcb", "fill_zones"}
_CHECK_TOOLS = {
    "run_erc": "erc",
    "run_drc": "drc",
    "verify_design": "rag",
    "run_ngspice": "spice",
}
_VERDICTS = {"pass", "design_invalid", "metric_miss"}


class AgentError(RuntimeError):
    """工具循环无法继续；已完成的调用和文件仍保留在运行目录。"""


@dataclass
class GenerateResult:
    run_dir: Path
    schematic: Path | None
    pcb: Path | None
    summary: str
    events: list[Event]
    status: str = "completed"


@dataclass
class _Observations:
    workspace: Path
    projects: list[str] = field(default_factory=list)
    checks: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)

    def project_key(self, arguments: object) -> str:
        if not isinstance(arguments, dict) or not isinstance(arguments.get("project"), str):
            return ""
        try:
            path = Path(arguments["project"]).expanduser()
            return str((path if path.is_absolute() else self.workspace / path).resolve())
        except (OSError, ValueError, RuntimeError):
            # The executor returns the actual validation error to the model.
            return ""

    def before_call(self, name: str, arguments: object) -> None:
        project = self.project_key(arguments)
        # Failed mutations can also have written files before reporting an error.
        if name == "write_schematic":
            self.checks.pop(project, None)
        elif name in _BOARD_MUTATIONS:
            self.checks.get(project, {}).pop("drc", None)
        elif name in _CHECK_TOOLS:
            self.checks.get(project, {}).pop(_CHECK_TOOLS[name], None)

    def observe(self, name: str, arguments: object, output: dict) -> None:
        project = self.project_key(arguments)
        key = (name, project)
        if not output["ok"]:
            self.errors[key] = output.get("error", "工具调用失败")
            return
        self.errors.pop(key, None)
        # A corrected declared call can recover from an earlier unknown tool name.
        for old_key in list(self.errors):
            if old_key[0] not in _TOOL_NAMES or (
                old_key[0] == name and old_key[1] not in self.projects
            ):
                self.errors.pop(old_key)
        result = output.get("result")
        if not isinstance(result, dict):
            return
        if name == "create_project":
            project = result.get("project", "")
        if isinstance(project, str) and project:
            path = Path(project).resolve()
            if path.is_relative_to(self.workspace) and str(path) not in self.projects:
                self.projects.append(str(path))
        if not project:
            return
        checks = self.checks.setdefault(project, {})
        if name in _CHECK_TOOLS:
            checks[_CHECK_TOOLS[name]] = result
        elif name in {"route_pcb", "export_design"}:
            for kind in ("erc", "drc"):
                if isinstance(result.get(kind), dict):
                    checks[kind] = result[kind]

    def artifacts(self) -> list[dict]:
        projects = []
        for project in self.projects:
            path = Path(project)
            try:
                state = json.loads((path / "agent_state.json").read_text(encoding="utf-8"))
                base = path / state["name"]
                if base.parent != path:
                    continue
            except (OSError, ValueError, KeyError, TypeError):
                continue
            sch, pcb = base.with_suffix(".kicad_sch"), base.with_suffix(".kicad_pcb")
            schematic = sch if state.get("schematic_revision") and _real_file(sch, self.workspace) else None
            stale = state.get("board_revision") != state.get("schematic_revision")
            board = pcb if schematic and not stale and _real_file(pcb, self.workspace) else None
            projects.append({
                "project": project,
                "schematic": str(schematic) if schematic else None,
                "pcb": str(board) if board else None,
                "board_stale": _real_file(pcb, self.workspace) and (stale or not schematic),
            })
        return projects

    def status(self, projects: list[dict]) -> str:
        if self.errors:
            return "tool_error"
        seen = []
        for checks in self.checks.values():
            for check in checks.values():
                if not isinstance(check, dict):
                    continue
                verdict = check.get("verdict")
                verdict_status = verdict.get("status") if isinstance(verdict, dict) else None
                if verdict_status in _VERDICTS:
                    seen.append(verdict_status)
                elif check.get("passed") is False:
                    seen.append("design_invalid")
        if "design_invalid" in seen or any(project["board_stale"] for project in projects):
            return "design_invalid"
        if "metric_miss" in seen:
            return "metric_miss"
        return "completed"


def generate(
    task: DesignTask,
    config: Config,
    on_event: Callable[[Event], None] | None = None,
) -> GenerateResult:
    run = create_run(task)
    workspace = (run.path / "projects").resolve()
    observations = _Observations(workspace)
    executor = ToolExecutor(
        workspace,
        config.kicad_python,
        ngspice=config.ngspice,
        ngspice_timeout=config.ngspice_timeout,
        kicad_cli=config.kicad_cli,
    )
    events: list[Event] = []
    messages = [{"role": "user", "content": task.prompt.strip()}]
    turns: list[dict] = []
    calls: list[dict] = []
    used_ids: set[str] = set()

    def record(event: Event) -> None:
        events.append(event)
        run.append_event(event)
        if on_event is not None:
            on_event(event)

    def save_history() -> None:
        run.write_json("model.json", {"model": config.model, "turns": turns})
        run.write_json("conversation.json", messages)
        run.write_json("tool_calls.json", calls)

    def save_result(status: str, summary: str) -> GenerateResult:
        projects = observations.artifacts()
        selected = next((p for p in reversed(projects) if p["schematic"] or p["pcb"]), {})
        run.write_json("result.json", {
            "status": status, "summary": summary,
            "schematic": selected.get("schematic"), "pcb": selected.get("pcb"),
            "projects": projects, "checks": observations.checks,
            "tool_errors": [
                {"name": name, "project": project, "error": error}
                for (name, project), error in observations.errors.items()
            ],
            "model_turn_count": len(turns), "tool_call_count": len(calls),
        })
        return GenerateResult(
            run.path,
            Path(selected["schematic"]) if selected.get("schematic") else None,
            Path(selected["pcb"]) if selected.get("pcb") else None,
            summary, events, status,
        )

    record(Event("user_message", task.prompt))
    save_history()
    try:
        system = _PROMPT_PATH.read_text(encoding="utf-8")
        system += f"\nThis run's project workspace is: {workspace}\n"
        for round_number in range(1, config.max_tool_rounds + 1):
            record(Event("step_started", f"模型正在规划第 {round_number} 轮操作", "model"))
            response = request_tool_turn(messages, config, tools=TOOL_DEFINITIONS, system=system)
            turns.append(response)
            content = response.get("content")
            if not isinstance(content, list) or any(not isinstance(block, dict) for block in content):
                raise AgentError("模型回复缺少有效的 content 数组。")
            messages.append({"role": "assistant", "content": content})
            save_history()
            stop = response.get("stop_reason")
            if stop == "max_tokens":
                raise AgentError("模型输出达到 token 上限，未执行本轮可能不完整的工具调用。")
            tool_calls = [block for block in content if block.get("type") == "tool_use"]
            if stop == "end_turn" and not tool_calls:
                text = "\n".join(str(b.get("text", "")) for b in content if b.get("type") == "text").strip()
                if not text:
                    raise AgentError("模型结束了调用，但没有返回总结。")
                projects = observations.artifacts()
                status = observations.status(projects)
                summary = _summary(text, observations, projects)
                result = save_result(status, summary)
                paths = [str(p) for p in (result.schematic, result.pcb) if p is not None]
                record(Event("run_finished", summary, artifact_paths=paths))
                return result
            if stop != "tool_use" or not tool_calls:
                raise AgentError(f"模型未正常结束或请求工具：stop_reason={stop!r}。")
            if len(calls) + len(tool_calls) > config.max_tool_calls:
                raise AgentError(f"已达到工具调用上限 {config.max_tool_calls}，未执行本轮工具。")
            # Validate all IDs before executing any side effects from this batch.
            batch_ids = set()
            for block in tool_calls:
                call_id = block.get("id")
                if not isinstance(call_id, str) or not call_id or call_id in used_ids | batch_ids:
                    raise AgentError("模型返回了缺失或重复的工具调用 ID。")
                if not isinstance(block.get("name"), str):
                    raise AgentError("模型返回的工具名必须是字符串。")
                batch_ids.add(call_id)
            used_ids.update(batch_ids)
            results = []
            for block in tool_calls:
                name, arguments = block["name"], block.get("input")
                step = block["id"]
                record(Event("step_started", f"正在调用 {name}", step))
                call = {"round": round_number, "id": step, "name": name, "arguments": arguments}
                calls.append(call)
                save_history()
                observations.before_call(name, arguments)
                try:
                    output = executor.call(name, arguments)
                except Exception as exc:
                    output = {"ok": False, "error": str(exc), "error_type": type(exc).__name__}
                call["output"] = output
                observations.observe(name, arguments, output)
                results.append({
                    "type": "tool_result", "tool_use_id": step,
                    "content": json.dumps(output, ensure_ascii=False),
                    "is_error": not output["ok"],
                })
                save_history()
                record(Event("step_finished", _tool_message(name, output), step, _output_files(output, workspace)))
            messages.append({"role": "user", "content": results})
            save_history()
        raise AgentError(f"已达到模型调用轮数上限 {config.max_tool_rounds}，运行记录已保存。")
    except (AgentError, ModelError, OSError) as exc:
        summary = str(exc)
        save_history()
        save_result("failed", summary)
        record(Event("run_finished", summary))
        if isinstance(exc, (AgentError, ModelError)):
            raise
        raise AgentError(summary) from exc


def _real_file(path: Path, workspace: Path) -> bool:
    return path.resolve().is_relative_to(workspace) and path.is_file()


def _output_files(output: dict, workspace: Path) -> list[str]:
    paths = []

    def visit(value: object) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"schematic", "pcb", "report", "netlist", "log"} and isinstance(item, str):
                    if _real_file(Path(item), workspace):
                        paths.append(item)
                elif key == "files" and isinstance(item, list):
                    paths.extend(p for p in item if isinstance(p, str) and _real_file(Path(p), workspace))
                elif isinstance(item, dict):
                    visit(item)

    visit(output)
    return list(dict.fromkeys(paths))


def _tool_message(name: str, output: dict) -> str:
    if not output["ok"]:
        return f"{name} 失败：{output.get('error', '未知错误')}"
    result = output.get("result")
    if isinstance(result, dict):
        verdict = result.get("verdict")
        if isinstance(verdict, dict) and verdict.get("status") == "metric_miss":
            return f"{name}：指标未达到。{verdict.get('summary', '')}"
        if "passed" in result and "error_count" not in result:
            return f"{name}：{'通过' if result['passed'] else '未通过'}"
        if "passed" in result:
            return f"{name}：{'通过' if result['passed'] else '未通过'}，{result.get('error_count', 0)} 个错误，{result.get('warning_count', 0)} 个警告"
        if result.get("exported") is False:
            return f"{name} 未导出：{result.get('reason', '')}"
    return f"{name} 已完成"


def _summary(text: str, observations: _Observations, projects: list[dict]) -> str:
    lines = [text]
    for project in projects:
        actual = [Path(project[key]).name for key in ("schematic", "pcb") if project[key]]
        lines.append(f"实际文件（{Path(project['project']).name}）：{'、'.join(actual) or '尚未生成原理图或 PCB'}。")
        if project["board_stale"]:
            lines.append("PCB 已过期，需要重新调用 build_pcb。")
        checks = observations.checks.get(project["project"], {})
        labels = []
        for kind, label in (("erc", "ERC"), ("drc", "DRC"), ("rag", "RAG"), ("spice", "仿真")):
            check = checks.get(kind, {})
            if not isinstance(check, dict):
                check = {}
            verdict = check.get("verdict") if isinstance(check.get("verdict"), dict) else {}
            if check.get("coverage") == "none":
                labels.append(f"{label} 未检索到适用规则")
            elif verdict.get("status") == "metric_miss":
                labels.append(f"{label} 指标未达到")
            elif verdict.get("status") == "pass" or check.get("passed") is True:
                labels.append(f"{label} 通过")
            elif verdict.get("status") == "design_invalid" or check.get("passed") is False:
                labels.append(f"{label} 未通过")
            else:
                labels.append(f"{label} 未检查当前版本")
        lines.append("；".join(labels) + "。")
        for kind, title in (("rag", "RAG"), ("spice", "仿真")):
            verdict = checks.get(kind, {})
            verdict = verdict.get("verdict") if isinstance(verdict, dict) else None
            if isinstance(verdict, dict) and verdict.get("summary"):
                lines.append(f"{title}：{verdict['summary']}")
    if observations.errors:
        lines.append("尚未解决的工具错误：" + "；".join(f"{name}: {error}" for (name, _), error in observations.errors.items()))
    return "\n".join(lines)


def describe_open_board() -> str:
    """读取 KiCad 里正在打开的板，返回窗口可以直接显示的一句话。"""
    from app.kicad_ipc.board_edit import summarize_open_board

    return summarize_open_board()
