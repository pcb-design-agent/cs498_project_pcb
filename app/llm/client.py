"""调用 Anthropic 接口，并把回复检查成结构化电路。

不写 KiCad 文件，也不决定要不要再调用一次。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

from app.config import Config
from app.schemas.circuit import Circuit, CircuitError, from_dict
from app.schemas.task import DesignTask

_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "generate.md"
_API_URL = "https://api.anthropic.com/v1/messages"


class ModelError(RuntimeError):
    """模型接口没有交出一份可用的电路。"""


def propose_circuit(task: DesignTask, config: Config) -> tuple[Circuit, dict]:
    payload = _request(task, config)
    text = _text_of(payload)
    usage = payload.get("usage") or {}
    record = {
        "model": payload.get("model", config.model),
        "stop_reason": payload.get("stop_reason"),
        "text": text,
        "usage": {
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
        },
    }
    if payload.get("stop_reason") == "max_tokens":
        raise ModelError("模型输出被长度截断，没有形成完整电路")
    try:
        circuit = from_dict(_extract_json(text))
    except CircuitError as exc:
        raise ModelError(str(exc)) from exc
    except json.JSONDecodeError as exc:
        raise ModelError(f"模型返回的 JSON 无法解析: {exc}") from exc
    return circuit, record


def _request(task: DesignTask, config: Config) -> dict:
    instruction = _PROMPT_PATH.read_text(encoding="utf-8")
    body = {
        "model": config.model,
        "max_tokens": config.max_tokens,
        "output_config": {
            "effort": "low",
            "format": {"type": "json_schema", "schema": _schema()},
        },
        "messages": [
            {
                "role": "user",
                "content": instruction + task.prompt.strip(),
            }
        ],
    }
    raw = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        _API_URL,
        data=raw,
        method="POST",
        headers={
            "content-type": "application/json",
            "anthropic-version": config.anthropic_version,
            "authorization": f"Bearer {config.api_key}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=config.timeout_seconds) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        detail = detail.replace(config.api_key, "[redacted]")
        raise ModelError(f"模型接口返回 {exc.code}: {detail[:800]}") from exc
    except urllib.error.URLError as exc:
        raise ModelError(f"无法连接模型接口: {exc.reason}") from exc


def _text_of(payload: dict) -> str:
    parts: list[str] = []
    for block in payload.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text", "")))
    text = "\n".join(parts).strip()
    if not text:
        raise ModelError("模型没有返回电路文本")
    return text


def _extract_json(text: str) -> object:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[-1]
        stripped = stripped.rsplit("```", 1)[0]
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start < 0 or end <= start:
        raise ModelError("模型没有返回 JSON 对象")
    return json.loads(stripped[start : end + 1])


def _schema() -> dict:
    part = {
        "type": "object",
        "additionalProperties": False,
        "required": ["ref", "type", "value"],
        "properties": {
            "ref": {"type": "string"},
            "type": {
                "type": "string",
                "enum": [
                    "resistor",
                    "capacitor",
                    "inductor",
                    "diode",
                    "led",
                    "voltage_source",
                    "ground",
                ],
            },
            "value": {"type": "string"},
        },
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["components", "connections", "outputs"],
        "properties": {
            "components": {"type": "array", "items": part},
            "connections": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["a", "b"],
                    "properties": {
                        "a": {"type": "string"},
                        "b": {"type": "string"},
                    },
                },
            },
            "outputs": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["name", "pin"],
                    "properties": {
                        "name": {"type": "string"},
                        "pin": {"type": "string"},
                    },
                },
            },
        },
    }
