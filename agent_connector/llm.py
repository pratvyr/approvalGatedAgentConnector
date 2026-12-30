"""Provider-agnostic LLM interface.

Three providers behind one ``complete()`` call:

- ``MockProvider`` (default): fully offline, deterministic. This is what
  the demo and every test use, so nothing here needs a key to try.
- ``ClaudeProvider`` / ``OpenAIProvider``: thin stdlib-HTTP clients for
  the official APIs, key from the environment. They were written against
  the documented request/response shapes and are tested with an injected
  fake transport -- they have NOT been run against the live APIs in this
  project (no keys were used while building it).
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .config import Config
from .errors import ProviderError, ValidationError


@dataclass(frozen=True)
class LLMRequest:
    system: str
    user: str
    max_tokens: int = 600

    def __post_init__(self):
        if not self.user.strip():
            raise ValidationError("LLM request user prompt must not be empty")
        if not 1 <= self.max_tokens <= 8000:
            raise ValidationError("max_tokens must be between 1 and 8000")


@dataclass(frozen=True)
class LLMResponse:
    text: str
    provider: str
    model: str
    usage: dict = field(default_factory=dict)


class MockProvider:
    """Deterministic offline stand-in.

    It understands the three task markers the agent puts in prompts
    (DRAFT_POST / SUMMARISE / PROFILE_SUMMARY) and produces plain,
    clearly-templated text. It is not pretending to be a real model.
    """

    name = "mock"

    def __init__(self, model="mock-1"):
        self.model = model

    def complete(self, request: LLMRequest) -> LLMResponse:
        user = request.user
        if user.startswith("DRAFT_POST"):
            text = self._draft(user)
        elif user.startswith("SUMMARISE"):
            text = self._summarise(user)
        elif user.startswith("PROFILE_SUMMARY"):
            text = self._profile(user)
        else:
            text = "[mock] " + " ".join(user.split())[:280]
        return LLMResponse(text=text, provider=self.name, model=self.model,
                           usage={"input_chars": len(user),
                                  "output_chars": len(text)})

    @staticmethod
    def _field(user: str, label: str) -> str:
        match = re.search(rf"^{label}:\s*(.+)$", user, re.MULTILINE)
        return match.group(1).strip() if match else ""

    def _draft(self, user: str) -> str:
        topic = self._field(user, "Topic") or "something I built"
        tone = self._field(user, "Tone") or "plain"
        audience = self._field(user, "Audience")
        lines = [
            f"Spent some time on {topic} recently.",
            "",
            "The interesting part was not the happy path -- it was "
            "deciding what the tool should refuse to do on its own, "
            "and where a human should stay in the loop.",
            "",
            "Still a work in progress, but it runs, it is tested, "
            "and the limitations are written down honestly.",
        ]
        if audience:
            lines += ["", f"Curious how others building for {audience} "
                          "handle this trade-off."]
        lines += ["", f"[mock draft, tone={tone} -- edit before posting]"]
        return "\n".join(lines)

    @staticmethod
    def _summarise(user: str) -> str:
        items = re.findall(r"^- \[(.*?)\] (.*)$", user, re.MULTILINE)
        if not items:
            return "No items to summarise."
        lines = [f"{len(items)} item(s) to look at:"]
        for sender, body in items:
            first = re.split(r"(?<=[.!?])\s", body.strip())[0]
            lines.append(f"- {sender}: {first[:140]}")
        return "\n".join(lines)

    @staticmethod
    def _profile(user: str) -> str:
        body = user.split("\n", 1)[1] if "\n" in user else ""
        facts = [ln.strip("- ").strip() for ln in body.splitlines()
                 if ln.strip().startswith("-")]
        if not facts:
            return "Not enough supplied profile detail to summarise."
        return "Profile summary (from supplied data only): " + "; ".join(facts[:6]) + "."


def _urllib_transport(url, headers, body: bytes, timeout: float):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ProviderError(f"network error calling provider: {exc}",
                            retryable=True) from exc


class _HttpProvider:
    name = "http"

    def __init__(self, config: Config, transport=None):
        self.config = config
        self.model = config.model
        self.transport = transport or _urllib_transport

    def _post(self, path: str, headers: dict, payload: dict) -> dict:
        url = (self.config.base_url or "").rstrip("/") + path
        body = json.dumps(payload).encode("utf-8")
        status, raw = self.transport(
            url, {"content-type": "application/json", **headers},
            body, self.config.timeout_s)
        if status != 200:
            # Never echo the request (it carries the key in headers) or a
            # raw provider body that might contain account detail.
            raise ProviderError(
                f"{self.name} API returned HTTP {status}",
                retryable=status in (408, 429) or status >= 500,
                status=status)
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ProviderError(f"{self.name} API returned invalid JSON",
                                retryable=False) from exc


class ClaudeProvider(_HttpProvider):
    name = "claude"

    def complete(self, request: LLMRequest) -> LLMResponse:
        data = self._post(
            "/v1/messages",
            {"x-api-key": self.config.api_key,
             "anthropic-version": "2023-06-01"},
            {"model": self.model, "max_tokens": request.max_tokens,
             "system": request.system,
             "messages": [{"role": "user", "content": request.user}]})
        try:
            text = "".join(block.get("text", "")
                           for block in data["content"]
                           if block.get("type") == "text").strip()
        except (KeyError, TypeError, AttributeError) as exc:
            raise ProviderError("unexpected Claude response shape") from exc
        if not text:
            raise ProviderError("Claude returned an empty response")
        return LLMResponse(text=text, provider=self.name, model=self.model,
                           usage=data.get("usage", {}) or {})


class OpenAIProvider(_HttpProvider):
    name = "openai"

    def complete(self, request: LLMRequest) -> LLMResponse:
        data = self._post(
            "/v1/chat/completions",
            {"authorization": f"Bearer {self.config.api_key}"},
            {"model": self.model, "max_tokens": request.max_tokens,
             "messages": [{"role": "system", "content": request.system},
                          {"role": "user", "content": request.user}]})
        try:
            text = data["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ProviderError("unexpected OpenAI response shape") from exc
        if not text:
            raise ProviderError("OpenAI returned an empty response")
        return LLMResponse(text=text, provider=self.name, model=self.model,
                           usage=data.get("usage", {}) or {})


def make_provider(config: Config, transport=None):
    if config.provider == "mock":
        return MockProvider(model=config.model)
    if config.provider == "claude":
        return ClaudeProvider(config, transport=transport)
    if config.provider == "openai":
        return OpenAIProvider(config, transport=transport)
    raise ProviderError(f"unknown provider {config.provider!r}")  # unreachable via Config
