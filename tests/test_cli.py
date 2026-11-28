from __future__ import annotations

import contextlib
import io
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import cli
from app.agent.runner import AgentError


class CLITests(unittest.TestCase):
    def run_with_result(self, **overrides):
        values = {
            'run_dir': Path('/tmp/test-run'),
            'schematic': None,
            'pcb': None,
            'summary': '已完成参数计算',
            'status': 'completed',
        }
        values.update(overrides)
        output = io.StringIO()
        with patch.object(cli, 'load_config', return_value=object()), patch.object(
            cli, 'generate', return_value=SimpleNamespace(**values)
        ) as generate, contextlib.redirect_stdout(output):
            code = cli.main(['计算', 'LED 电阻'])
        self.assertEqual(generate.call_args.args[0].prompt, '计算 LED 电阻')
        return code, output.getvalue()

    def test_calculation_only_omits_absent_artifacts(self):
        code, output = self.run_with_result()
        self.assertEqual(code, 0)
        self.assertIn('已完成参数计算', output)
        self.assertNotIn('原理图:', output)
        self.assertNotIn('PCB:', output)
        self.assertNotIn('None', output)

    def test_prints_existing_artifact_paths(self):
        code, output = self.run_with_result(
            schematic=Path('/tmp/test-run/demo.kicad_sch'),
            pcb=Path('/tmp/test-run/demo.kicad_pcb'),
        )
        self.assertEqual(code, 0)
        self.assertIn(f"原理图: {Path('/tmp/test-run/demo.kicad_sch')}", output)
        self.assertIn(f"PCB: {Path('/tmp/test-run/demo.kicad_pcb')}", output)

    def test_incomplete_result_has_nonzero_exit_code(self):
        code, output = self.run_with_result(status='limit_reached', summary='已达到工具调用上限')
        self.assertEqual(code, 1)
        self.assertIn('已达到工具调用上限', output)

    def test_agent_error_is_reported_without_traceback(self):
        output = io.StringIO()
        with patch.object(cli, 'load_config', return_value=object()), patch.object(
            cli, 'generate', side_effect=AgentError('工具环境不可用')
        ), contextlib.redirect_stderr(output):
            code = cli.main(['创建 PCB'])
        self.assertEqual(code, 1)
        self.assertEqual(output.getvalue(), '工具环境不可用\n')

    def test_help_does_not_load_configuration(self):
        with patch.object(cli, 'load_config') as load_config, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(['--help']), 0)
        load_config.assert_not_called()


if __name__ == '__main__':
    unittest.main()
