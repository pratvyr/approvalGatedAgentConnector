import json
import random
import unittest

from agent_connector.config import Config
from agent_connector.errors import ConfigError, ProviderError, ValidationError
from agent_connector.llm import (ClaudeProvider, LLMRequest, MockProvider,
                                OpenAIProvider, make_provider)
from agent_connector.retry import RetryPolicy, run_with_retry


class ConfigTests(unittest.TestCase):
    def test_default_is_mock_no_key_needed(self):
        cfg = Config.from_env({})
        self.assertEqual(cfg.provider, "mock")
        self.assertFalse(cfg.public_dict()["api_key_present"])

    def test_claude_needs_env_key(self):
        with self.assertRaises(ConfigError):
            Config.from_env({"AGENT_PROVIDER": "claude"})
        cfg = Config.from_env({"AGENT_PROVIDER": "claude",
                               "ANTHROPIC_API_KEY": "test-key"})
        self.assertTrue(cfg.public_dict()["api_key_present"])
        self.assertNotIn("test-key", json.dumps(cfg.public_dict()))

    def test_unknown_provider_and_bad_numbers(self):
        with self.assertRaises(ConfigError):
            Config.from_env({"AGENT_PROVIDER": "whatever"})
        with self.assertRaises(ConfigError):
            Config.from_env({"AGENT_MAX_RETRIES": "lots"})

    def test_approval_gate_cannot_be_disabled(self):
        with self.assertRaises(ConfigError):
            Config.from_env({"AGENT_REQUIRE_APPROVAL": "false"})


class MockProviderTests(unittest.TestCase):
    def setUp(self):
        self.provider = MockProvider()

    def test_draft_is_deterministic_and_labelled_mock(self):
        req = LLMRequest(system="s", user="DRAFT_POST\nTopic: ESP32 sensors\nTone: plain\nAudience: students")
        a, b = self.provider.complete(req), self.provider.complete(req)
        self.assertEqual(a.text, b.text)
        self.assertIn("ESP32 sensors", a.text)
        self.assertIn("[mock draft", a.text)

    def test_summarise_counts_items(self):
        text = self.provider.complete(LLMRequest(
            system="s",
            user="SUMMARISE\n- [Asha] Review the slide. Please.\n- [Lab] Call this week?")).text
        self.assertIn("2 item(s)", text)
        self.assertIn("Asha: Review the slide.", text)

    def test_empty_prompt_rejected(self):
        with self.assertRaises(ValidationError):
            LLMRequest(system="s", user="   ")


def fake_transport(status, payload, captured=None):
    def transport(url, headers, body, timeout):
        if captured is not None:
            captured.update(url=url, headers=headers,
                            body=json.loads(body), timeout=timeout)
        return status, json.dumps(payload).encode()
    return transport


class HttpProviderTests(unittest.TestCase):
    """Fake transport only -- no live API was called building this."""

    def test_claude_shape_and_headers(self):
        captured = {}
        cfg = Config(provider="claude", model="m", api_key="k",
                     base_url="https://example.invalid")
        provider = ClaudeProvider(cfg, transport=fake_transport(
            200, {"content": [{"type": "text", "text": "hello"}],
                  "usage": {"input_tokens": 3}}, captured))
        resp = provider.complete(LLMRequest(system="sys", user="hi"))
        self.assertEqual(resp.text, "hello")
        self.assertEqual(captured["url"], "https://example.invalid/v1/messages")
        self.assertEqual(captured["headers"]["x-api-key"], "k")
        self.assertEqual(captured["body"]["messages"][0]["content"], "hi")

    def test_openai_shape(self):
        cfg = Config(provider="openai", model="m", api_key="k",
                     base_url="https://example.invalid")
        provider = OpenAIProvider(cfg, transport=fake_transport(
            200, {"choices": [{"message": {"content": "yo"}}]}))
        self.assertEqual(
            provider.complete(LLMRequest(system="s", user="hi")).text, "yo")

    def test_429_retryable_400_not_and_key_not_in_error(self):
        cfg = Config(provider="claude", model="m", api_key="sekret",
                     base_url="https://example.invalid")
        for status, retryable in ((429, True), (500, True), (400, False)):
            provider = ClaudeProvider(
                cfg, transport=fake_transport(status, {"error": "x"}))
            with self.assertRaises(ProviderError) as ctx:
                provider.complete(LLMRequest(system="s", user="hi"))
            self.assertEqual(ctx.exception.retryable, retryable)
            self.assertNotIn("sekret", str(ctx.exception))

    def test_bad_json_and_bad_shape(self):
        cfg = Config(provider="openai", model="m", api_key="k",
                     base_url="https://example.invalid")
        bad_json = OpenAIProvider(cfg, transport=lambda *a: (200, b"not json"))
        with self.assertRaises(ProviderError):
            bad_json.complete(LLMRequest(system="s", user="hi"))
        bad_shape = OpenAIProvider(cfg, transport=fake_transport(200, {}))
        with self.assertRaises(ProviderError):
            bad_shape.complete(LLMRequest(system="s", user="hi"))

    def test_factory(self):
        self.assertIsInstance(make_provider(Config()), MockProvider)


class RetryTests(unittest.TestCase):
    def test_retries_then_succeeds_with_backoff(self):
        calls, delays = [], []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise ProviderError("rate limited", retryable=True)
            return "ok"

        result = run_with_retry(
            flaky, RetryPolicy(max_attempts=3, base_delay_s=0.5, jitter_s=0),
            sleep=delays.append, rng=random.Random(1))
        self.assertEqual(result, "ok")
        self.assertEqual(delays, [0.5, 1.0])

    def test_non_retryable_raises_immediately(self):
        calls = []

        def bad():
            calls.append(1)
            raise ProviderError("bad request", retryable=False)

        with self.assertRaises(ProviderError):
            run_with_retry(bad, RetryPolicy(), sleep=lambda s: None)
        self.assertEqual(len(calls), 1)

    def test_exhaustion_raises_last_error(self):
        def always():
            raise ProviderError("down", retryable=True)

        with self.assertRaises(ProviderError):
            run_with_retry(always, RetryPolicy(max_attempts=2, jitter_s=0),
                           sleep=lambda s: None, rng=random.Random(1))


if __name__ == "__main__":
    unittest.main()
