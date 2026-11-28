"""Tool calls are validated before any KiCad process starts."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.tools.executor import ToolExecutor


class ToolExecutorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.workspace = Path(self.temporary.name).resolve() / "projects"
        patcher = patch("app.tools.executor.KiCadToolBridge")
        self.bridge_class = patcher.start()
        self.addCleanup(patcher.stop)
        self.bridge = self.bridge_class.return_value
        self.bridge.call.return_value = {"ok": True, "result": {"value": 1}}
        self.executor = ToolExecutor(self.workspace)

    def test_default_and_explicit_interpreter(self):
        self.bridge_class.assert_called_once_with(sys.executable, self.workspace)
        ToolExecutor(self.workspace, "/custom/kicad/python")
        self.bridge_class.assert_called_with("/custom/kicad/python", self.workspace)

    def test_valid_call_and_failure_envelope_pass_through(self):
        arguments = {"circuit": "led_resistor", "targets": {"vin": 5, "vf": 2, "current": .01}}
        self.assertTrue(self.executor.call("calculate_parameters", arguments)["ok"])
        self.bridge.call.assert_called_once_with("calculate_parameters", arguments)
        failure = {"ok": False, "error": "Use a KiCad 9.x CLI", "error_type": "RuntimeError"}
        self.bridge.call.return_value = failure
        self.assertEqual(self.executor.call("calculate_parameters", arguments), failure)

    def test_rejects_unknown_missing_extra_and_wrongly_typed_arguments(self):
        cases = [
            ("__getattribute__", {}),
            ("create_project", {}),
            ("create_project", {"name": "demo", "command": "anything"}),
            ("create_project", []),
            ("lookup_component", {"query": "R", "constraints": {"limit": True}}),
            ("lookup_component", {"query": "R", "constraints": {"limit": 101}}),
            ("lookup_component", {"query": "R", "constraints": {"limit": 0}}),
            ("calculate_parameters", {"circuit": "unsupported", "targets": {}}),
            ("calculate_parameters", {"circuit": "led_resistor", "targets": {"vin": float("nan")}}),
            ("calculate_parameters", {"circuit": "led_resistor", "targets": {"vin": True}}),
            ("calculate_parameters", {"circuit": "led_resistor", "targets": {"vin": "5"}}),
            ("run_drc", {"project": "demo", "check_schematic": 1}),
            ("export_design", {"project": "demo", "formats": []}),
            ("route_pcb", {"project": "demo", "constraints": {"tracks": [{"net": "GND", "points": [[0, 0, 1], [1, 1]]}]}}),
            ("write_schematic", {"project": "demo", "components": [{"ref": "R1", "symbol": "Device:R", "footprint": "R"}], "connections": {"GND": []}}),
            ("verify_design", {"project": "demo"}),
            ("run_ngspice", {"project": "demo", "sources": [], "analyses": []}),
            ("export_spice_netlist", {"project": "demo", "netlist": "other.cir"}),
            ("run_ngspice", {"project": "demo", "sources": ["shell rm"], "analyses": [".include secret"]}),
        ]
        for name, arguments in cases:
            with self.subTest(name=name, arguments=arguments):
                result = self.executor.call(name, arguments)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error_type"], "ValueError")
        self.bridge.call.assert_not_called()

    def test_paths_are_normalized_without_modifying_input(self):
        arguments = {"project": "demo"}
        self.executor.call("run_erc", arguments)
        self.bridge.call.assert_called_once_with("run_erc", {"project": str(self.workspace / "demo")})
        self.assertEqual(arguments, {"project": "demo"})
        self.executor.call("create_project", {"name": "demo", "directory": "."})
        self.bridge.call.assert_called_with("create_project", {"name": "demo", "directory": str(self.workspace)})

    def test_path_escape_and_symlink_escape_are_rejected(self):
        outside = self.workspace.parent / "outside"
        self.workspace.mkdir()
        outside.mkdir()
        values = ["../outside", str(outside)]
        try:
            (self.workspace / "link").symlink_to(outside, target_is_directory=True)
        except OSError:
            pass
        else:
            values.append("link/demo")
        for value in values:
            with self.subTest(value=value):
                result = self.executor.call("run_erc", {"project": value})
                self.assertFalse(result["ok"])
        result = self.executor.call("create_project", {"name": "demo", "directory": ".."})
        self.assertFalse(result["ok"])
        self.bridge.call.assert_not_called()

    def test_process_errors_become_tool_errors(self):
        for error in (FileNotFoundError("missing KiCad Python"), subprocess.TimeoutExpired("python", 180)):
            with self.subTest(error=error):
                self.bridge.call.side_effect = error
                result = self.executor.call("create_project", {"name": "demo"})
                self.assertFalse(result["ok"])
                self.assertEqual(result["error_type"], type(error).__name__)

    def test_rag_and_spice_stay_out_of_the_kicad_process(self):
        rag = self.executor.call("verify_design", {"project": "demo", "query": "5V LED"})
        spice = self.executor.call(
            "run_ngspice",
            {"project": "demo", "sources": ["V1 VIN 0 DC 5"], "analyses": [".op"]},
        )
        self.assertFalse(rag["ok"])
        self.assertFalse(spice["ok"])
        self.assertIn("create_project", rag["error"])
        self.bridge.call.assert_not_called()

    def test_malformed_process_result_is_an_error(self):
        for result in (None, {"ok": 1}, {"ok": True}, {"ok": False}):
            with self.subTest(result=result):
                self.bridge.call.return_value = result
                self.assertFalse(self.executor.call("create_project", {"name": "demo"})["ok"])


if __name__ == "__main__":
    unittest.main()
