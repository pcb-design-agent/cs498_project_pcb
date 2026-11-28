import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.config import ConfigError, load_config


class ConfigTests(unittest.TestCase):
    def test_defaults_and_secret_repr(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-secret"}, clear=True):
            config = load_config()
        self.assertEqual(config.max_tool_rounds, 24)
        self.assertEqual(config.max_tool_calls, 80)
        self.assertEqual(config.ngspice_timeout, 60)
        self.assertIsNone(config.kicad_python)
        self.assertNotIn("test-secret", repr(config))

    def test_tool_environment_configuration(self):
        environment = {
            "ANTHROPIC_API_KEY": "test-secret",
            "ANTHROPIC_MODEL": "custom-model",
            "PCB_MAX_TOOL_ROUNDS": "8",
            "PCB_MAX_TOOL_CALLS": "20",
            "KICAD_PYTHON": " /opt/kicad/python3 ",
        }
        with patch.dict(os.environ, environment, clear=True):
            config = load_config()
        self.assertEqual(config.model, "custom-model")
        self.assertEqual(config.max_tool_rounds, 8)
        self.assertEqual(config.max_tool_calls, 20)
        self.assertEqual(config.kicad_python, "/opt/kicad/python3")

    def test_invalid_spice_timeout_fails_before_model_calls(self):
        for value in ("0", "-1", "nan", "many"):
            with self.subTest(value=value):
                with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-secret", "NGSPICE_TIMEOUT": value}, clear=True):
                    with self.assertRaisesRegex(ConfigError, "NGSPICE_TIMEOUT"):
                        load_config()

    def test_invalid_limits_fail_before_model_calls(self):
        for name in ("PCB_MAX_TOOL_ROUNDS", "PCB_MAX_TOOL_CALLS"):
            for value in ("0", "-1", "1.5", "many", ""):
                with self.subTest(name=name, value=value):
                    with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-secret", name: value}, clear=True):
                        with self.assertRaisesRegex(ConfigError, name):
                            load_config()

    def test_key_file_bom_and_missing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "key.txt"
            path.write_text("test-secret\n", encoding="utf-8-sig")
            with patch.dict(os.environ, {"API_KEY_FILE": str(path)}, clear=True):
                self.assertEqual(load_config().api_key, "test-secret")
            path.unlink()
            with patch.dict(os.environ, {"API_KEY_FILE": str(path)}, clear=True):
                with self.assertRaises(ConfigError):
                    load_config()


if __name__ == "__main__":
    unittest.main()
