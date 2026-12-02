import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from services.gemini_color_picker import generate_gemini_color_pick


class GroqFallbackTests(unittest.TestCase):
    def setUp(self):
        self.history = [{"dice": ["R", "B", "G"]}]
        self.colors = ("R", "B", "G", "Y", "W", "P")

    @patch("services.gemini_color_picker._generate_gemini_color_pick", return_value=(None, "unavailable"))
    @patch("services.gemini_color_picker.urlopen")
    def test_retired_configured_model_uses_supported_model(self, mock_urlopen, _gemini):
        response = unittest.mock.MagicMock()
        response.status = 200
        response.read.return_value = json.dumps({"choices": [{"message": {"content": '{"colors":["R","B","G"]}'}}]}).encode()
        mock_urlopen.return_value.__enter__.return_value = response
        with patch.dict(os.environ, {"GROQ_API_KEY": "test", "GROQ_MODEL": "llama-3.3-70b-versatile", "SUPRALOTTO_D1": "0"}):
            picks, status = generate_gemini_color_pick("user", self.history, self.colors)
        self.assertEqual((picks, status), (["R", "B", "G"], "groq_ready"))
        body = json.loads(mock_urlopen.call_args.args[0].data)
        self.assertEqual(body["model"], "openai/gpt-oss-120b")

    @patch("services.gemini_color_picker._generate_gemini_color_pick", return_value=(None, "unavailable"))
    @patch("services.gemini_color_picker.urlopen")
    def test_unknown_model_404_retries_supported_model(self, mock_urlopen, _gemini):
        response = unittest.mock.MagicMock()
        response.status = 200
        response.read.return_value = json.dumps({"choices": [{"message": {"content": '{"colors":["R","B","G"]}'}}]}).encode()
        response.__enter__.return_value = response
        mock_urlopen.side_effect = [HTTPError("url", 404, "missing", {}, None), response]
        with patch.dict(os.environ, {"GROQ_API_KEY": "test", "GROQ_MODEL": "old-model", "SUPRALOTTO_D1": "0"}):
            picks, status = generate_gemini_color_pick("user", self.history, self.colors)
        self.assertEqual((picks, status), (["R", "B", "G"], "groq_ready"))
        self.assertEqual(mock_urlopen.call_count, 2)

    @patch("services.gemini_color_picker._generate_gemini_color_pick", return_value=(None, "gemini_http_429"))
    @patch("services.gemini_color_picker.urlopen", side_effect=HTTPError("url", 404, "missing", {}, None))
    def test_both_provider_failures_are_reported(self, _urlopen, _gemini):
        with patch.dict(os.environ, {"GROQ_API_KEY": "test", "GROQ_MODEL": "openai/gpt-oss-120b", "SUPRALOTTO_D1": "0"}):
            picks, status = generate_gemini_color_pick("user", self.history, self.colors)
        self.assertIsNone(picks)
        self.assertEqual(status, "gemini_http_429;groq_http_404")

    @patch("services.gemini_color_picker._generate_gemini_color_pick", return_value=(None, "gemini_http_429"))
    @patch("services.gemini_color_picker.urlopen")
    def test_groq_success_keeps_gemini_failure_visible(self, mock_urlopen, _gemini):
        response = unittest.mock.MagicMock()
        response.status = 200
        response.read.return_value = json.dumps({"choices": [{"message": {"content": '{"colors":["R","B","G"]}'}}]}).encode()
        mock_urlopen.return_value.__enter__.return_value = response
        with patch.dict(os.environ, {"GROQ_API_KEY": "test", "GROQ_MODEL": "openai/gpt-oss-120b", "SUPRALOTTO_D1": "0"}):
            picks, source, gemini_reason = generate_gemini_color_pick(
                "user", self.history, self.colors, include_diagnostics=True)
        self.assertEqual((picks, source, gemini_reason), (["R", "B", "G"], "groq_ready", "gemini_http_429"))


if __name__ == "__main__":
    unittest.main()
