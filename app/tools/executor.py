"""Validate model tool calls and execute them in the KiCad Python process."""

from __future__ import annotations

import math
import shutil
import sys
from pathlib import Path

from app.tools.ngspice_tools import TOOL_NAMES as NGSPICE_TOOLS
from app.tools.ngspice_tools import NgspiceTools
from app.tools.pcb_agent_tools import KiCadToolBridge
from app.tools.pcb_tool_definitions import tools
from app.verification.rag import TOOL as RAG_TOOL
from app.verification.rag import DesignVerifier


class ToolExecutor:
    """Execute only declared tools inside one run's project workspace."""

    def __init__(
        self,
        workspace: Path,
        kicad_python: str | None = None,
        *,
        ngspice: str | None = None,
        ngspice_timeout: float = 60,
        kicad_cli: str | None = None,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        executable = kicad_python or sys.executable
        executable = shutil.which(executable) or executable
        self._bridge = KiCadToolBridge(executable, self.workspace)
        self._ngspice = NgspiceTools(
            self.workspace,
            ngspice=ngspice,
            ngspice_timeout=ngspice_timeout,
            kicad_cli=kicad_cli,
        )
        self._rag = DesignVerifier(self.workspace)
        self._local = set(NGSPICE_TOOLS) | {RAG_TOOL["name"]}
        self._schemas = {tool["name"]: tool["input_schema"] for tool in tools}

    def call(self, name: str, arguments: dict) -> dict:
        """Return a tool result envelope, including validation and process failures."""
        try:
            if not isinstance(name, str) or name not in self._schemas:
                raise ValueError(f"Unknown PCB tool: {name!r}")
            _validate(arguments, self._schemas[name], "arguments")
            arguments = dict(arguments)
            for key in ("project", "directory"):
                if key in arguments:
                    arguments[key] = str(self._inside_workspace(arguments[key]))
            if name in self._local:
                result = self._rag.call(arguments) if name == RAG_TOOL["name"] else self._ngspice.call(name, arguments)
            else:
                result = self._bridge.call(name, arguments)
            if not isinstance(result, dict) or type(result.get("ok")) is not bool:
                raise ValueError("KiCad process returned an invalid tool result envelope")
            if result["ok"] and "result" not in result:
                raise ValueError("KiCad process returned no tool result")
            if not result["ok"] and not isinstance(result.get("error"), str):
                raise ValueError("KiCad process returned no tool error message")
            return result
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc).strip() or type(exc).__name__,
                "error_type": type(exc).__name__,
            }

    def _inside_workspace(self, value: str) -> Path:
        path = Path(value).expanduser()
        path = (path if path.is_absolute() else self.workspace / path).resolve()
        if not path.is_relative_to(self.workspace):
            raise ValueError("Project and directory paths must stay inside this run's workspace")
        return path


def _validate(value: object, schema: dict, location: str) -> None:
    """Validate the JSON Schema subset used by pcb_tool_definitions.py."""
    kind = schema.get("type")
    valid = {
        "object": lambda: isinstance(value, dict),
        "array": lambda: isinstance(value, list),
        "string": lambda: isinstance(value, str),
        "boolean": lambda: type(value) is bool,
        "integer": lambda: type(value) is int,
        "number": lambda: type(value) is int or (type(value) is float and math.isfinite(value)),
    }
    if kind in valid and not valid[kind]():
        raise ValueError(f"{location}: expected {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{location}: expected one of {schema['enum']!r}")

    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValueError(f"{location}: object keys must be strings")
        for key in schema.get("required", []):
            if key not in value:
                raise ValueError(f"{location}: missing required property {key!r}")
        properties = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                _validate(item, properties[key], f"{location}.{key}")
            elif extra is False:
                raise ValueError(f"{location}: unknown property {key!r}")
            elif isinstance(extra, dict):
                _validate(item, extra, f"{location}.{key}")
    elif isinstance(value, list):
        for keyword, compare in (("minItems", lambda n: len(value) < n),
                                 ("maxItems", lambda n: len(value) > n)):
            if keyword in schema and compare(schema[keyword]):
                raise ValueError(f"{location}: {keyword} is {schema[keyword]}")
        if "items" in schema:
            for index, item in enumerate(value):
                _validate(item, schema["items"], f"{location}[{index}]")
    elif type(value) in (int, float):
        if "minimum" in schema and value < schema["minimum"]:
            raise ValueError(f"{location}: minimum is {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ValueError(f"{location}: maximum is {schema['maximum']}")
