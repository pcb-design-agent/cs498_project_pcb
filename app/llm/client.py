"""调用 Anthropic 接口，保留模型回复中的文字和工具调用。

不写 KiCad 文件，也不决定要不要再调用一次。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from app.config import Config
from app.generation.symbols import PARTS
from app.schemas.circuit import Circuit, CircuitError, UnsupportedRequest, from_dict
from app.schemas.task import DesignTask

_PROMPTS = Path(__file__).resolve().parent / "prompts"
_PROMPT_PATH = _PROMPTS / "generate.md"
_REPAIR_PATH = _PROMPTS / "repair.md"
_API_URL = "https://api.anthropic.com/v1/messages"


class ModelError(RuntimeError):
    """模型接口失败，或没有交出可用的响应。"""

    def __init__(self, message: str, record: dict | None = None) -> None:
        super().__init__(message)
        self.record = record


class CircuitRejected(ModelError):
    """模型交回了电路，但内容不合约定。

    unsupported 为 False 时，把 problems 交还给模型可以再试一次。
    unsupported 为 True 时，是需求里有画不出来的元件，再问也没有用。
    """

    def __init__(self, problems: list[str], record: dict, unsupported: bool = False) -> None:
        super().__init__("；".join(problems), record)
        self.problems = problems
        self.unsupported = unsupported


@dataclass
class Retry:
    """上一轮模型的原始回复，以及它没有被接受的原因。"""

    previous_text: str
    problems: list[str]


def request_tool_turn(
    messages: list[dict],
    config: Config,
    *,
    tools: list[dict],
    system: str,
) -> dict:
    """请求一轮工具选择；工具的执行和循环由 runner 负责。"""
    return _post_messages(
        {
            "model": config.model,
            "max_tokens": config.max_tokens,
            "system": system,
            "tools": tools,
            "tool_choice": {"type": "auto", "disable_parallel_tool_use": True},
            "messages": messages,
        },
        config,
    )


def propose_circuit(task: DesignTask, config: Config, retry: Retry | None = None) -> tuple[Circuit, dict]:
    payload = _request(task, config, retry)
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
        raise ModelError("模型输出被长度截断，没有形成完整电路", record)
    try:
        circuit = from_dict(_extract_json(text))
    except UnsupportedRequest as exc:
        raise CircuitRejected(exc.items, record, unsupported=True) from exc
    except CircuitError as exc:
        raise CircuitRejected([str(exc)], record) from exc
    except json.JSONDecodeError as exc:
        raise ModelError(f"模型返回的 JSON 无法解析: {exc}", record) from exc
    return circuit, record


def _messages(task: DesignTask, retry: Retry | None) -> list[dict]:
    instruction = _PROMPT_PATH.read_text(encoding="utf-8")
    messages = [{"role": "user", "content": instruction + task.prompt.strip()}]
    if retry is not None:
        # 重问时把上一轮的回复和问题接在同一段对话后面，模型能同时看到需求、自己画的电路和错在哪。
        problems = "\n".join(f"- {item}" for item in retry.problems)
        messages.append({"role": "assistant", "content": retry.previous_text})
        messages.append({"role": "user", "content": _REPAIR_PATH.read_text(encoding="utf-8") + problems})
    return messages


def _request(task: DesignTask, config: Config, retry: Retry | None = None) -> dict:
    body = {
        "model": config.model,
        "max_tokens": config.max_tokens,
        "output_config": {
            "effort": "low",
            "format": {"type": "json_schema", "schema": _schema()},
        },
        "messages": _messages(task, retry),
    }
    return _post_messages(body, config)


def _safe_detail(detail: object, config: Config) -> str:
    text = str(detail)
    if config.api_key:
        text = text.replace(config.api_key, "[redacted]")
    return text[:800]


def _post_messages(body: dict, config: Config) -> dict:
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        _API_URL,
        data=raw,
        method="POST",
        headers={
            "content-type": "application/json",
            "anthropic-version": config.anthropic_version,
            "x-api-key": config.api_key,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=config.timeout_seconds) as response:
            response_body = response.read()
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except OSError:
            detail = str(exc)
        raise ModelError(
            f"模型接口返回 {exc.code}: {_safe_detail(detail, config)}"
        ) from exc
    except urllib.error.URLError as exc:
        raise ModelError(
            f"无法连接模型接口: {_safe_detail(exc.reason, config)}"
        ) from exc
    except TimeoutError as exc:
        raise ModelError("模型接口请求超时。") from exc
    except OSError as exc:
        raise ModelError(f"模型接口读取失败: {_safe_detail(exc, config)}") from exc

    try:
        payload = json.loads(response_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ModelError("模型接口返回了无法解析的 JSON。") from exc
    if not isinstance(payload, dict):
        raise ModelError("模型接口返回的 JSON 必须是对象。")
    if payload.get("type") == "error" or payload.get("error") is not None:
        raise ModelError(
            f"模型接口返回错误: {_safe_detail(payload.get('error', payload), config)}"
        )
    if not isinstance(payload.get("content"), list):
        raise ModelError("模型接口响应缺少 content 数组。")
    return payload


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
            # 类型表只有一份，在 app/generation/symbols.py。这里不再另抄一遍。
            "type": {"type": "string", "enum": list(PARTS)},
            "value": {"type": "string"},
        },
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["unsupported", "components", "connections", "outputs"],
        "properties": {
            # 放在最前面：模型先说清楚哪些画不出来，再写电路。
            "unsupported": {"type": "array", "items": {"type": "string"}},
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
