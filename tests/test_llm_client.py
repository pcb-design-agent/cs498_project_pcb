import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from app.config import Config
from app.llm.client import ModelError, _request, request_tool_turn
from app.schemas.task import DesignTask


class ToolTransportTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(api_key="test-secret", model="configured-model")

    def respond(self, payload):
        patcher = patch("app.llm.client.urllib.request.urlopen")
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        mock.return_value.__enter__.return_value.read.return_value = raw
        return mock

    def request(self):
        return request_tool_turn(
            [{"role": "user", "content": "计算电阻"}],
            self.config,
            tools=[{"name": "calculate_parameters", "input_schema": {"type": "object"}}],
            system="Use the tools.",
        )

    def test_tool_request_and_full_response_are_preserved(self):
        payload = {
            "type": "message",
            "stop_reason": "tool_use",
            "content": [
                {"type": "thinking", "thinking": "reason", "signature": "signature"},
                {"type": "tool_use", "id": "call1", "name": "calculate_parameters", "input": {}},
            ],
        }
        transport = self.respond(payload)
        self.assertEqual(self.request(), payload)
        request = transport.call_args.args[0]
        body = json.loads(request.data)
        headers = {key.lower(): value for key, value in request.header_items()}
        self.assertEqual(headers["x-api-key"], "test-secret")
        self.assertEqual(headers["anthropic-version"], self.config.anthropic_version)
        self.assertEqual(body["model"], "configured-model")
        self.assertEqual(body["tool_choice"]["type"], "auto")
        self.assertTrue(body["tool_choice"]["disable_parallel_tool_use"])
        self.assertEqual(body["tools"][0]["name"], "calculate_parameters")
        self.assertEqual(body["system"], "Use the tools.")
        self.assertNotIn("output_config", body)
        self.assertEqual(transport.call_args.kwargs["timeout"], self.config.timeout_seconds)

    def test_legacy_circuit_request_still_has_its_schema(self):
        transport = self.respond({"content": [{"type": "text", "text": "{}"}]})
        _request(DesignTask("test", "LED"), self.config)
        body = json.loads(transport.call_args.args[0].data)
        self.assertIn("schema", body["output_config"]["format"])
        self.assertNotIn("tools", body)

    def test_bad_json_and_response_shapes_become_model_errors(self):
        for payload in (b"not-json", b"\xff", [], {}, {"content": "bad"}):
            with self.subTest(payload=payload):
                with patch("app.llm.client.urllib.request.urlopen") as transport:
                    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                    transport.return_value.__enter__.return_value.read.return_value = raw
                    with self.assertRaises(ModelError):
                        self.request()

    def test_http_error_redacts_the_api_key(self):
        error = urllib.error.HTTPError(
            "https://api.anthropic.com/v1/messages", 401, "bad key", {},
            io.BytesIO(b"Rejected test-secret"),
        )
        with patch("app.llm.client.urllib.request.urlopen", side_effect=error):
            with self.assertRaises(ModelError) as raised:
                self.request()
        self.assertIn("401", str(raised.exception))
        self.assertIn("[redacted]", str(raised.exception))
        self.assertNotIn("test-secret", str(raised.exception))

    def test_api_error_envelope_redacts_the_api_key(self):
        self.respond({"type": "error", "error": {"message": "Rejected test-secret"}})
        with self.assertRaises(ModelError) as raised:
            self.request()
        self.assertNotIn("test-secret", str(raised.exception))

    def test_network_and_timeout_errors_become_model_errors(self):
        for error in (urllib.error.URLError("network test-secret"), TimeoutError()):
            with self.subTest(error=error):
                with patch("app.llm.client.urllib.request.urlopen", side_effect=error):
                    with self.assertRaises(ModelError) as raised:
                        self.request()
                self.assertNotIn("test-secret", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
