from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.agent import runner
from app.config import Config
from app.llm.client import ModelError
from app.schemas.task import DesignTask
from app.storage.workspace import RunDirectory


def tool(call_id, name, arguments):
    return {"type": "tool_use", "id": call_id, "name": name, "input": arguments}


def turn(*blocks, stop="tool_use"):
    return {"role": "assistant", "content": list(blocks), "stop_reason": stop}


def finish(text="已完成"):
    return turn({"type": "text", "text": text}, stop="end_turn")


class FileTools:
    """Small fixture that writes real artifact/state files without invoking KiCad."""

    def __init__(self, workspace, kicad_python=None):
        self.workspace = workspace
        self.calls = []
        self.revision = 0

    def call(self, name, arguments):
        self.calls.append((name, copy.deepcopy(arguments)))
        if name == "create_project":
            project = self.workspace / arguments["name"]
            project.mkdir(parents=True)
            (project / "agent_state.json").write_text(json.dumps({"name": arguments["name"]}))
            return {"ok": True, "result": {"project": str(project)}}
        if name == "calculate_parameters":
            return {"ok": True, "result": {"resistance_ohm": 300.0}}
        project = self.workspace / arguments["project"]
        state_path = project / "agent_state.json"
        if not state_path.exists():
            return {"ok": False, "error": "Project not found"}
        state = json.loads(state_path.read_text())
        if name == "write_schematic":
            self.revision += 1
            state["schematic_revision"] = str(self.revision)
            target = project / (state["name"] + ".kicad_sch")
            target.write_text("fixture schematic")
            result = {"schematic": str(target)}
        elif name == "build_pcb":
            state["board_revision"] = state["schematic_revision"]
            target = project / (state["name"] + ".kicad_pcb")
            target.write_text("fixture pcb")
            result = {"pcb": str(target)}
        elif name in {"run_erc", "run_drc"}:
            result = {"passed": True, "error_count": 0, "warning_count": 0}
        else:
            result = {}
        state_path.write_text(json.dumps(state))
        return {"ok": True, "result": result}


class AgentRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.run = RunDirectory("test", self.root)
        self.task = DesignTask("test", "生成一个 LED 电路")
        self.config = Config(api_key="unused-test-key")
        self.requests = []
        self.tools = FileTools(self.root / "projects")
        self.create_patch = patch.object(runner, "create_run", return_value=self.run)
        self.executor_patch = patch.object(runner, "ToolExecutor", return_value=self.tools)
        self.create_patch.start()
        self.executor_patch.start()
        self.addCleanup(self.create_patch.stop)
        self.addCleanup(self.executor_patch.stop)

    def execute(self, responses):
        responses = iter(responses)

        def request(messages, config, **kwargs):
            self.requests.append(copy.deepcopy(messages))
            return next(responses)

        with patch.object(runner, "request_tool_turn", side_effect=request):
            return runner.generate(self.task, self.config)

    def saved(self, name="result.json"):
        return json.loads((self.root / name).read_text(encoding="utf-8"))

    def test_full_tool_cycle_preserves_content_and_real_artifacts(self):
        thinking = {"type": "thinking", "thinking": "fixture", "signature": "sig"}
        result = self.execute([
            turn(thinking, tool("c1", "create_project", {"name": "design"})),
            turn(tool("c2", "write_schematic", {"project": "design"})),
            turn(tool("c3", "build_pcb", {"project": "design"})),
            turn(tool("c4", "run_erc", {"project": "design"}), tool("c5", "run_drc", {"project": "design"})),
            finish(),
        ])
        self.assertEqual(result.status, "completed")
        self.assertTrue(result.schematic.is_file())
        self.assertTrue(result.pcb.is_file())
        self.assertEqual(self.requests[1][1]["content"][0], thinking)
        results = self.requests[-1][-1]
        self.assertEqual(results["role"], "user")
        self.assertEqual([b["tool_use_id"] for b in results["content"]], ["c4", "c5"])
        self.assertTrue(all(not b["is_error"] for b in results["content"]))
        self.assertEqual(self.saved()["tool_call_count"], 5)
        self.assertEqual(len(self.saved("model.json")["turns"]), 5)
        self.assertEqual(self.saved("conversation.json"), self.requests[-1] + [{"role": "assistant", "content": finish()["content"]}])
        self.assertIn("ERC 通过", result.summary)

    def test_error_is_returned_to_model_and_successful_retry_recovers(self):
        self.tools.call = Mock(side_effect=[
            {"ok": False, "error": "missing targets"},
            {"ok": True, "result": {"resistance_ohm": 300}},
        ])
        result = self.execute([
            turn(tool("c1", "calculate_parameters", {})),
            turn(tool("c2", "calculate_parameters", {"circuit": "led_resistor", "targets": {}})),
            finish("电阻为 300 欧姆"),
        ])
        failed = self.requests[1][-1]["content"][0]
        self.assertTrue(failed["is_error"])
        self.assertEqual(json.loads(failed["content"])["error"], "missing targets")
        self.assertEqual(result.status, "completed")
        self.assertIsNone(result.schematic)
        self.assertIsNone(result.pcb)
        self.assertEqual(self.saved()["tool_errors"], [])

    def test_correcting_mistyped_project_path_clears_obsolete_failure(self):
        result = self.execute([
            turn(tool("c1", "create_project", {"name": "design"})),
            turn(tool("c2", "run_erc", {"project": "deisgn"})),
            turn(tool("c3", "run_erc", {"project": "design"})),
            finish(),
        ])
        self.assertEqual(result.status, "completed")
        self.assertEqual(self.saved()["tool_errors"], [])

    def test_malformed_path_reaches_executor_as_error_then_recovers(self):
        self.tools.call = Mock(side_effect=[
            {"ok": False, "error": "embedded null byte"},
            {"ok": True, "result": {"passed": True}},
        ])
        result = self.execute([
            turn(tool("c1", "run_erc", {"project": "\0"})),
            turn(tool("c2", "run_erc", {"project": "design"})),
            finish(),
        ])
        self.assertTrue(self.requests[1][-1]["content"][0]["is_error"])
        self.assertEqual(result.status, "completed")

    def test_unresolved_environment_error_is_not_completed(self):
        self.tools.call = Mock(return_value={"ok": False, "error": "Install KiCad 9"})
        result = self.execute([turn(tool("c1", "create_project", {"name": "design"})), finish("请配置 KiCad 9")])
        self.assertEqual(result.status, "tool_error")
        self.assertIn("Install KiCad 9", result.summary)

    def test_design_violation_is_feedback_and_not_process_error(self):
        self.tools.call = Mock(return_value={"ok": True, "result": {"passed": False, "error_count": 1}})
        result = self.execute([turn(tool("c1", "run_erc", {"project": "design"})), finish()])
        self.assertFalse(self.requests[1][-1]["content"][0]["is_error"])
        self.assertEqual(result.status, "design_invalid")
        self.assertFalse(self.saved()["checks"][str((self.root / "projects/design").resolve())]["erc"]["passed"])

    def test_schematic_rewrite_invalidates_old_board_and_checks(self):
        result = self.execute([
            turn(tool("c1", "create_project", {"name": "design"})),
            turn(tool("c2", "write_schematic", {"project": "design"})),
            turn(tool("c3", "build_pcb", {"project": "design"})),
            turn(tool("c4", "run_erc", {"project": "design"}), tool("c5", "run_drc", {"project": "design"})),
            turn(tool("c6", "write_schematic", {"project": "design"})),
            finish(),
        ])
        self.assertEqual(result.status, "design_invalid")
        self.assertIsNone(result.pcb)
        self.assertTrue(result.schematic.is_file())
        self.assertIn("ERC 未检查当前版本", result.summary)
        self.assertIn("PCB 已过期", result.summary)

    def test_placement_invalidates_preceding_drc(self):
        result = self.execute([
            turn(tool("c1", "create_project", {"name": "design"})),
            turn(tool("c2", "write_schematic", {"project": "design"})),
            turn(tool("c3", "build_pcb", {"project": "design"})),
            turn(tool("c4", "run_drc", {"project": "design"})),
            turn(tool("c5", "place_components", {"project": "design"})),
            finish(),
        ])
        self.assertIn("DRC 未检查当前版本", result.summary)
        self.assertTrue(result.pcb.is_file())

    def test_call_budget_rejects_entire_batch_before_side_effects(self):
        self.config.max_tool_calls = 1
        with self.assertRaisesRegex(runner.AgentError, "工具调用上限"):
            self.execute([turn(tool("c1", "calculate_parameters", {}), tool("c2", "create_project", {"name": "design"}))])
        self.assertEqual(self.tools.calls, [])
        self.assertEqual(self.saved()["status"], "failed")

    def test_round_limit_preserves_completed_calls(self):
        self.config.max_tool_rounds = 1
        with self.assertRaisesRegex(runner.AgentError, "轮数上限"):
            self.execute([turn(tool("c1", "calculate_parameters", {}))])
        self.assertEqual(self.saved()["tool_call_count"], 1)
        self.assertTrue(self.saved("tool_calls.json")[0]["output"]["ok"])
        self.assertEqual(self.saved("conversation.json")[-1]["role"], "user")

    def test_truncated_or_inconsistent_response_never_executes_tools(self):
        for reason in ("max_tokens", "end_turn", "refusal"):
            with self.subTest(reason=reason), self.assertRaises(runner.AgentError):
                self.execute([turn(tool("c1", "create_project", {"name": "design"}), stop=reason)])
        self.assertEqual(self.tools.calls, [])

    def test_duplicate_ids_are_rejected_before_any_call_in_batch(self):
        with self.assertRaisesRegex(runner.AgentError, "重复"):
            self.execute([turn(tool("same", "create_project", {"name": "design"}), tool("same", "calculate_parameters", {}))])
        self.assertEqual(self.tools.calls, [])

    def test_rag_failure_and_metric_miss_are_not_tool_crashes(self):
        project_dir = self.root / "projects" / "design"
        project_dir.mkdir(parents=True)
        (project_dir / "agent_state.json").write_text(json.dumps({"name": "design"}), encoding="utf-8")
        self.tools.call = Mock(side_effect=[
            {"ok": True, "result": {"passed": False, "coverage": "checked",
                                    "verdict": {"status": "design_invalid", "summary": "LED 没有串联电阻。"}}},
            {"ok": True, "result": {"passed": False, "converged": True, "measurements": {"v(out)": 0.2},
                                    "verdict": {"status": "metric_miss", "summary": "v(out)=0.2 低于 1.5。"}}},
        ])
        failed = self.execute([
            turn(tool("c1", "verify_design", {"project": "design", "query": "LED"})),
            finish(),
        ])
        self.assertEqual(failed.status, "design_invalid")
        self.assertFalse(self.requests[1][-1]["content"][0]["is_error"])
        self.assertIn("RAG 未通过", failed.summary)
        missed = self.execute([
            turn(tool("c2", "run_ngspice", {"project": "design", "sources": [], "analyses": [".op"]})),
            finish(),
        ])
        self.assertEqual(missed.status, "metric_miss")
        self.assertIn("仿真 指标未达到", missed.summary)
        self.assertIn("v(out)=0.2", missed.summary)

    def test_api_failure_saves_error_result_and_one_terminal_event(self):
        events = []
        with patch.object(runner, "request_tool_turn", side_effect=ModelError("API unavailable")):
            with self.assertRaises(ModelError):
                runner.generate(self.task, self.config, on_event=events.append)
        self.assertEqual(self.saved()["status"], "failed")
        self.assertEqual(sum(e.type == "run_finished" for e in events), 1)


if __name__ == "__main__":
    unittest.main()
