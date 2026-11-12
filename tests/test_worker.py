from __future__ import annotations

import unittest
from unittest.mock import patch

from app.agent.runner import AgentError
from app.config import ConfigError
from app.schemas.events import Event
from plugin import worker as worker_module


class WorkerEventTests(unittest.TestCase):
    def test_runner_error_already_reported_has_one_terminal_and_sentinel(self):
        worker = worker_module.AssistantWorker()
        terminal = Event('run_finished', '模型达到调用上限')

        def generate(_task, _config, *, on_event):
            on_event(terminal)
            raise AgentError('模型达到调用上限')

        with patch.object(worker_module, 'load_config', return_value=object()), patch.object(
            worker_module, 'generate', side_effect=generate
        ):
            worker._guard(lambda: worker._generate('创建工程'))

        self.assertEqual(worker.drain(), [terminal, None])
        self.assertEqual(worker.drain(), [])

    def test_configuration_failure_still_emits_terminal_and_sentinel(self):
        worker = worker_module.AssistantWorker()
        with patch.object(
            worker_module, 'load_config', side_effect=ConfigError('缺少模型密钥')
        ), patch.object(worker_module, 'generate') as generate:
            worker._guard(lambda: worker._generate('创建工程'))

        events = worker.drain()
        generate.assert_not_called()
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].type, 'run_finished')
        self.assertEqual(events[0].message, '缺少模型密钥')
        self.assertIsNone(events[1])

    def test_terminal_tracking_resets_between_guarded_runs(self):
        worker = worker_module.AssistantWorker()
        first = Event('run_finished', '第一次完成')
        worker._guard(lambda: worker._on_event(first))
        self.assertEqual(worker.drain(), [first, None])

        def fail_before_runner_reports():
            raise RuntimeError('第二次启动失败')

        worker._guard(fail_before_runner_reports)
        events = worker.drain()
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].type, 'run_finished')
        self.assertEqual(events[0].message, '第二次启动失败')
        self.assertIsNone(events[1])

    def test_normal_generation_keeps_callback_events_in_order(self):
        worker = worker_module.AssistantWorker()
        config = object()
        expected = [
            Event('user_message', '查询元件'),
            Event('step_started', '正在查询', 'call_1'),
            Event('step_finished', '查询完成', 'call_1'),
            Event('run_finished', '找到匹配元件'),
        ]

        def generate(task, received_config, *, on_event):
            self.assertEqual(task.prompt, '查询元件')
            self.assertIs(received_config, config)
            self.assertTrue(task.run_id)
            for event in expected:
                on_event(event)

        with patch.object(worker_module, 'load_config', return_value=config), patch.object(
            worker_module, 'generate', side_effect=generate
        ) as generate_mock:
            worker._guard(lambda: worker._generate('查询元件'))

        generate_mock.assert_called_once()
        self.assertEqual(worker.drain(), expected + [None])
        self.assertEqual(worker.drain(), [])


if __name__ == '__main__':
    unittest.main()
