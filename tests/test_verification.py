"""RAG 资料检查、spice 网表约束，以及 ngspice 日志解析。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.tools.ngspice import analysis_converged, parse_measurements
from app.tools.ngspice_tools import NgspiceTools, build_deck
from app.tools.pcb_agent_tools import _spice_annotation
from app.tools.process import ProcessOutput, run_command
from app.verification.rag import verify_design
from app.verification.requirements import judge_simulation


NETLIST = """* kicad-cli export
R1 VIN LED_A 330
D1 LED_A 0 LED
.model LED D(Is=1.5e-14 N=1.9 Rs=4)
.end
"""


def component(ref, symbol, value, pins):
    return {"ref": ref, "symbol": symbol, "value": value, "pins": [{"number": number, "name": name} for number, name in pins]}


class RagTests(unittest.TestCase):
    def test_led_without_series_resistor_uses_retrieved_rule(self):
        result = verify_design(
            {
                "components": [
                    component("J1", "Connector_Generic:Conn_01x02", "PWR", [("1", "1"), ("2", "2")]),
                    component("D1", "Device:LED", "red", [("1", "K"), ("2", "A")]),
                ],
                "connections": {"VIN": ["J1.1", "D1.2"], "GND": ["J1.2", "D1.1"]},
            },
            "5V 发光二极管直接点亮",
        )
        self.assertFalse(result["passed"])
        self.assertEqual(result["coverage"], "checked")
        self.assertIn("led-series-resistor", [item["id"] for item in result["passages"]])
        self.assertIn("串联", " ".join(item["text"] for item in result["passages"]))
        self.assertTrue(any(item["rule"] == "led_has_series_resistor" and item["passed"] is False for item in result["findings"]))

    def test_series_led_and_divider_pass_only_their_retrieved_rules(self):
        led = verify_design(
            {
                "components": [
                    component("J1", "Connector_Generic:Conn_01x02", "PWR", [("1", "1"), ("2", "2")]),
                    component("R1", "Device:R", "330", [("1", "1"), ("2", "2")]),
                    component("D1", "Device:LED", "red", [("1", "K"), ("2", "A")]),
                ],
                "connections": {
                    "VIN": ["J1.1", "R1.1"],
                    "LED_A": ["R1.2", "D1.2"],
                    "GND": ["J1.2", "D1.1"],
                },
            },
            "5V LED 串联限流电阻",
        )
        self.assertTrue(led["passed"])
        self.assertNotIn("voltage_divider", [item["rule"] for item in led["findings"]])

        divider = verify_design(
            {
                "components": [
                    component("J1", "Connector_Generic:Conn_01x02", "PWR", [("1", "1"), ("2", "2")]),
                    component("R1", "Device:R", "10k", [("1", "1"), ("2", "2")]),
                    component("R2", "Device:R", "10k", [("1", "1"), ("2", "2")]),
                ],
                "connections": {
                    "VIN": ["J1.1", "R1.1"],
                    "MID": ["R1.2", "R2.1"],
                    "GND": ["R2.2", "J1.2"],
                },
            },
            "把 5V 分压得到中间电压",
        )
        self.assertTrue(divider["passed"])
        self.assertIn("voltage-divider", [item["id"] for item in divider["passages"]])

    def test_short_and_missing_decoupling_fail(self):
        shorted = verify_design(
            {
                "components": [component("R1", "Device:R", "330", [("1", "1"), ("2", "2")])],
                "connections": {"GND": ["R1.1", "R1.2"]},
            },
            "电阻",
        )
        self.assertFalse(shorted["passed"])
        self.assertIn("two_pin_not_shorted", [item["rule"] for item in shorted["findings"] if not item["passed"]])

        bare_ic = verify_design(
            {
                "components": [component("U1", "Regulator_Linear:L7805", "7805", [("1", "IN"), ("2", "GND"), ("3", "OUT")])],
                "connections": {"VIN": ["U1.1"], "GND": ["U1.2"], "VOUT": ["U1.3"]},
            },
            "7805 稳压",
        )
        self.assertFalse(bare_ic["passed"])
        self.assertIn("ic_has_decoupling", [item["rule"] for item in bare_ic["findings"] if not item["passed"]])


class SpiceAnnotationTests(unittest.TestCase):
    def test_led_pin_order_and_passive_values(self):
        led = _spice_annotation({
            "ref": "D1", "symbol": "Device:LED", "value": "red",
            "pins": [{"number": "1", "name": "K"}, {"number": "2", "name": "A"}],
        })
        self.assertEqual(led["enabled"], "Y")
        self.assertEqual(led["model"], "LED")
        self.assertEqual(led["sequence"], "2 1")
        resistor = _spice_annotation({
            "ref": "R1", "symbol": "Device:R", "value": "4.7kΩ",
            "pins": [{"number": "1", "name": "1"}, {"number": "2", "name": "2"}],
        })
        self.assertEqual(resistor["model"], "4.7k")
        capacitor = _spice_annotation({
            "ref": "C1", "symbol": "Device:C", "value": "100nF",
            "pins": [{"number": "1", "name": "1"}, {"number": "2", "name": "2"}],
        })
        self.assertEqual(capacitor["model"], "100n")
        connector = _spice_annotation({
            "ref": "J1", "symbol": "Connector_Generic:Conn_01x02", "value": "PWR",
            "pins": [{"number": "1", "name": "1"}, {"number": "2", "name": "2"}],
        })
        self.assertEqual(connector["enabled"], "N")


class NgspiceToolTests(unittest.TestCase):
    def test_parser_table_assignment_and_convergence(self):
        text = """
Index   v(vin)          v(led_a)
0       5.000000e+00    1.800000e+00
vmax = 1.850000e+00
"""
        values = parse_measurements(text)
        self.assertEqual(values["v(vin)"], 5)
        self.assertEqual(values["v(led_a)"], 1.8)
        self.assertEqual(values["vmax"], 1.85)
        self.assertTrue(analysis_converged(text, 0))
        self.assertFalse(analysis_converged("Error on line 3: unknown device\n", 1))

    def test_requirements_do_not_invent_limits(self):
        measurements = {"v(led_a)": 1.2}
        self.assertEqual(judge_simulation(measurements, None, converged=True)["status"], "pass")
        missed = judge_simulation(measurements, [{"name": "V(LED_A)", "min": 1.5, "max": 2.2}], converged=True)
        self.assertEqual(missed["status"], "metric_miss")
        self.assertIn("1.2", missed["summary"])
        failed = judge_simulation({}, [{"name": "v(led_a)", "min": 1}], converged=False, note="没有工作点")
        self.assertEqual(failed["status"], "design_invalid")

    def test_deck_keeps_exported_devices_and_rejects_shell(self):
        deck = build_deck(NETLIST, ["V1 VIN 0 DC 5"], [".op", ".print op v(LED_A)"])
        self.assertIn("R1 VIN LED_A 330", deck)
        self.assertIn("V1 VIN 0 DC 5", deck)
        self.assertEqual(deck.count(".end"), 1)
        self.assertTrue(deck.strip().endswith(".end"))
        with tempfile.TemporaryDirectory() as directory:
            tools = self._tools(Path(directory), netlist=NETLIST)
            with self.assertRaisesRegex(ValueError, "不允许"):
                tools.run_ngspice("demo", [".include /tmp/secret.lib"], [".op"])

    def test_simulation_uses_exported_netlist_and_reports_metric_miss(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tools = self._tools(root, netlist=NETLIST)
            captured = {}

            def fake(argv, timeout, cwd=None):
                captured["deck"] = Path(argv[-1]).read_text(encoding="utf-8")
                return ProcessOutput(tuple(argv), 0, "v(led_a) = 1.200000e+00\n", "", False)

            with patch("app.tools.ngspice.run_command", side_effect=fake):
                result = tools.run_ngspice(
                    "demo",
                    ["V1 VIN 0 DC 5"],
                    [".op", ".print op v(LED_A)"],
                    [{"name": "v(led_a)", "min": 1.6, "max": 2.4}],
                )
            self.assertEqual(result["verdict"]["status"], "metric_miss")
            self.assertIn("R1 VIN LED_A 330", captured["deck"])
            self.assertTrue((root / "demo" / "demo.spice").read_text(encoding="utf-8").endswith(".end\n"))
            revised = json.loads((root / "demo" / "agent_state.json").read_text(encoding="utf-8"))
            revised["schematic_revision"] = "newer"
            (root / "demo" / "agent_state.json").write_text(json.dumps(revised), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "重新调用 export_spice_netlist"):
                tools.run_ngspice("demo", ["V1 VIN 0 DC 5"], [".op"])

    def test_process_reports_missing_program_and_timeout(self):
        import sys
        seen = run_command([sys.executable, "-c", "print('spice-ok')"], timeout=10)
        self.assertEqual(seen.exit_code, 0)
        self.assertIn("spice-ok", seen.stdout)
        self.assertFalse(seen.timed_out)
        with self.assertRaisesRegex(FileNotFoundError, "missing-ngspice-binary"):
            run_command(["missing-ngspice-binary"], timeout=2)
        timed = run_command([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.3)
        self.assertTrue(timed.timed_out)
        self.assertIsNone(timed.exit_code)

    def _tools(self, root: Path, netlist: str) -> NgspiceTools:
        project = root / "demo"
        project.mkdir()
        (project / "agent_state.json").write_text(
            json.dumps({"name": "demo", "schematic_revision": "rev-1"}),
            encoding="utf-8",
        )
        (project / "demo.kicad_sch").write_text("(kicad_sch)", encoding="utf-8")
        spice = project / "demo.spice"
        spice.write_text(netlist, encoding="utf-8")
        manifest = {
            "schematic_revision": "rev-1",
            "netlist": str(spice.resolve()),
            "sha256": __import__("hashlib").sha256(spice.read_bytes()).hexdigest(),
        }
        (project / "spice_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return NgspiceTools(root, ngspice="ngspice", kicad_cli="kicad-cli")


if __name__ == "__main__":
    unittest.main()
