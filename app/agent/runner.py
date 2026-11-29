"""Dispatch the tools the model selects, run them in order, and return the real results to the model."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from app.agent.resume import append_user_turn, repair_messages
from app.config import Config
from app.llm.client import ModelError, request_tool_turn
from app.schemas.events import Event
from app.schemas.task import DesignTask
from app.storage.workspace import RunDirectory, create_run, open_run
from app.tools.executor import ToolExecutor
from app.tools.pcb_tool_definitions import tools as TOOL_DEFINITIONS

_PROMPT_PATH = Path(__file__).resolve().parents[1] / "llm/prompts/tools.md"
_TOOL_NAMES = {tool["name"] for tool in TOOL_DEFINITIONS}
_BOARD_MUTATIONS = {"build_pcb", "place_components", "route_pcb", "fill_zones"}


class AgentError(RuntimeError):
    """The tool loop cannot continue; completed calls and files are kept in the run directory."""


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
        elif name in {"run_erc", "run_drc"}:
            self.checks.get(project, {}).pop(name[4:], None)

    def observe(self, name: str, arguments: object, output: dict) -> None:
        project = self.project_key(arguments)
        key = (name, project)
        if not output["ok"]:
            self.errors[key] = output.get("error", "Tool call failed")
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
        if name in {"run_erc", "run_drc"}:
            checks[name[4:]] = result
        elif name in {"route_pcb", "export_design"}:
            for kind in ("erc", "drc"):
                if isinstance(result.get(kind), dict):
                    checks[kind] = result[kind]

    def restore(self, result: object) -> None:
        """Re-register the projects and ERC/DRC results that an earlier turn of this run saved in result.json."""
        if not isinstance(result, dict):
            return
        for project in result.get("projects") or []:
            name = project.get("project") if isinstance(project, dict) else None
            if not isinstance(name, str):
                continue
            try:
                path = Path(name).resolve()
                inside = path.is_relative_to(self.workspace) and path.is_dir()
            except (OSError, ValueError, RuntimeError):
                continue
            if inside and str(path) not in self.projects:
                self.projects.append(str(path))
        saved = result.get("checks")
        if isinstance(saved, dict):
            for project, checks in saved.items():
                if project in self.projects and isinstance(checks, dict):
                    self.checks[project] = checks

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
        if any(check.get("passed") is False for checks in self.checks.values() for check in checks.values()):
            return "design_invalid"
        if any(project["board_stale"] for project in projects):
            return "design_invalid"
        return "completed"


def generate(
    task: DesignTask,
    config: Config,
    on_event: Callable[[Event], None] | None = None,
    resume: bool = False,
) -> GenerateResult:
    """Run the agent on one user message.

    With resume=True the run folder named by task.run_id is reopened: the agent
    gets the earlier conversation back (so it remembers what it already did) and
    keeps working in the same project folder. If that folder no longer exists, a
    new run starts and the user is told.
    """
    run = open_run(task.run_id) if resume else None
    resumed = run is not None
    if run is None:
        run = create_run(task)
    workspace = (run.path / "projects").resolve()
    observations = _Observations(workspace)
    executor = ToolExecutor(workspace, config.kicad_python)
    events: list[Event] = []
    history: list[dict] = []
    turns: list[dict] = []
    calls: list[dict] = []
    if resumed:
        # Read everything BEFORE the first save_history() overwrites these files.
        history = repair_messages(_read_json(run, "conversation.json", []))
        turns = _read_json(run, "model.json", {}).get("turns")
        turns = turns if isinstance(turns, list) else []
        calls = _read_json(run, "tool_calls.json", [])
        observations.restore(_read_json(run, "result.json", {}))
    messages = append_user_turn(history, task.prompt.strip())
    # The tool-call limit applies to this message only, not to the whole chat.
    calls_before = len(calls)
    used_ids = _tool_call_ids(history) | {
        c["id"] for c in calls if isinstance(c, dict) and isinstance(c.get("id"), str)
    }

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
    if resume and not resumed:
        record(Event(
            "step_started",
            "The previous session's files were not found; starting a new agent session.",
            "resume",
        ))
    save_history()
    try:
        system = _PROMPT_PATH.read_text(encoding="utf-8")
        system += f"\nThis run's project workspace is: {workspace}\n"
        for round_number in range(1, config.max_tool_rounds + 1):
            record(Event("step_started", f"Model is planning round {round_number}", "model"))
            response = request_tool_turn(messages, config, tools=TOOL_DEFINITIONS, system=system)
            turns.append(response)
            content = response.get("content")
            if not isinstance(content, list) or any(not isinstance(block, dict) for block in content):
                raise AgentError("Model reply is missing a valid content array.")
            messages.append({"role": "assistant", "content": content})
            save_history()
            stop = response.get("stop_reason")
            if stop == "max_tokens":
                raise AgentError("Model output hit the token limit; this round's possibly incomplete tool calls were not executed.")
            tool_calls = [block for block in content if block.get("type") == "tool_use"]
            if stop == "end_turn" and not tool_calls:
                text = "\n".join(str(b.get("text", "")) for b in content if b.get("type") == "text").strip()
                if not text:
                    raise AgentError("The model ended its turn but returned no summary.")
                projects = observations.artifacts()
                status = observations.status(projects)
                summary = _summary(text, observations, projects)
                result = save_result(status, summary)
                paths = [str(p) for p in (result.schematic, result.pcb) if p is not None]
                record(Event("run_finished", summary, artifact_paths=paths))
                return result
            if stop != "tool_use" or not tool_calls:
                raise AgentError(f"Model neither finished normally nor requested tools: stop_reason={stop!r}.")
            if len(calls) - calls_before + len(tool_calls) > config.max_tool_calls:
                raise AgentError(f"Tool call limit {config.max_tool_calls} reached; this round's tools were not executed.")
            # Validate all IDs before executing any side effects from this batch.
            batch_ids = set()
            for block in tool_calls:
                call_id = block.get("id")
                if not isinstance(call_id, str) or not call_id or call_id in used_ids | batch_ids:
                    raise AgentError("Model returned a missing or duplicate tool call ID.")
                if not isinstance(block.get("name"), str):
                    raise AgentError("Tool name returned by the model must be a string.")
                batch_ids.add(call_id)
            used_ids.update(batch_ids)
            results = []
            for block in tool_calls:
                name, arguments = block["name"], block.get("input")
                step = block["id"]
                record(Event("step_started", f"Calling {name}", step))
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
        raise AgentError(f"Model round limit {config.max_tool_rounds} reached; run log saved.")
    except (AgentError, ModelError, OSError) as exc:
        summary = str(exc)
        save_history()
        save_result("failed", summary)
        record(Event("run_finished", summary))
        if isinstance(exc, (AgentError, ModelError)):
            raise
        raise AgentError(summary) from exc


def _read_json(run: RunDirectory, name: str, default):
    """Read a JSON file from the run folder; return default if it is missing, broken, or the wrong shape."""
    try:
        data = run.read_json(name)
    except (OSError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


def _tool_call_ids(messages: list[dict]) -> set[str]:
    return {
        block["id"]
        for message in messages
        if isinstance(message.get("content"), list)
        for block in message["content"]
        if isinstance(block, dict) and block.get("type") == "tool_use" and isinstance(block.get("id"), str)
    }


def _real_file(path: Path, workspace: Path) -> bool:
    return path.resolve().is_relative_to(workspace) and path.is_file()


def _output_files(output: dict, workspace: Path) -> list[str]:
    paths = []

    def visit(value: object) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"schematic", "pcb", "report"} and isinstance(item, str):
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
        return f"{name} failed: {output.get('error', 'unknown error')}"
    result = output.get("result")
    if isinstance(result, dict):
        if "passed" in result:
            return f"{name}: {'passed' if result['passed'] else 'failed'}, {result.get('error_count', 0)} errors, {result.get('warning_count', 0)} warnings"
        if result.get("exported") is False:
            return f"{name} not exported: {result.get('reason', '')}"
    return f"{name} completed"


def _summary(text: str, observations: _Observations, projects: list[dict]) -> str:
    lines = [text]
    for project in projects:
        actual = [Path(project[key]).name for key in ("schematic", "pcb") if project[key]]
        lines.append(f"Actual files ({Path(project['project']).name}): {', '.join(actual) or 'no schematic or PCB generated yet'}.")
        if project["board_stale"]:
            lines.append("The PCB is stale; call build_pcb again.")
        checks = observations.checks.get(project["project"], {})
        labels = []
        for kind in ("erc", "drc"):
            passed = checks.get(kind, {}).get("passed")
            labels.append(f"{kind.upper()} {'passed' if passed is True else 'failed' if passed is False else 'not checked for current version'}")
        lines.append("; ".join(labels) + ".")
    if observations.errors:
        lines.append("Unresolved tool errors: " + "; ".join(f"{name}: {error}" for (name, _), error in observations.errors.items()))
    return "\n".join(lines)


def describe_open_board() -> str:
    """Read the board currently open in KiCad and return one sentence the window can display."""
    from app.kicad_ipc.board_edit import summarize_open_board

    return summarize_open_board()


def open_project_dir() -> Path:
    """Folder of the KiCad project that owns the board open in the editor."""
    from app.kicad_ipc.board_edit import open_project_dir as _open_project_dir

    return _open_project_dir()
