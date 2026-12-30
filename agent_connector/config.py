"""Configuration from environment variables only.

API keys are read from the environment at runtime and never written to
disk, state files, or logs by this project. There is deliberately no
config option to disable the approval gate for outward actions.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from .errors import ConfigError

PROVIDERS = ("mock", "claude", "openai")
_KEY_ENV = {"claude": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
_DEFAULT_MODEL = {"mock": "mock-1", "claude": "claude-sonnet-4-5",
                  "openai": "gpt-4o-mini"}
_DEFAULT_BASE = {"claude": "https://api.anthropic.com",
                 "openai": "https://api.openai.com"}


@dataclass(frozen=True)
class Config:
    provider: str = "mock"
    model: str = "mock-1"
    api_key: str | None = None
    base_url: str | None = None
    timeout_s: float = 30.0
    max_retries: int = 3
    approval_ttl_minutes: int = 60

    def __post_init__(self):
        if self.provider not in PROVIDERS:
            raise ConfigError(
                f"provider must be one of {PROVIDERS}, got {self.provider!r}")
        if self.provider != "mock" and not self.api_key:
            raise ConfigError(
                f"provider {self.provider!r} needs {_KEY_ENV[self.provider]} "
                "set in the environment (mock provider needs no key)")
        if self.timeout_s <= 0:
            raise ConfigError("timeout_s must be positive")
        if not 1 <= self.max_retries <= 6:
            raise ConfigError("max_retries must be between 1 and 6")
        if self.approval_ttl_minutes <= 0:
            raise ConfigError("approval_ttl_minutes must be positive")

    @classmethod
    def from_env(cls, env=None) -> "Config":
        env = os.environ if env is None else env
        provider = env.get("AGENT_PROVIDER", "mock").strip().lower()
        if provider not in PROVIDERS:
            raise ConfigError(
                f"AGENT_PROVIDER must be one of {PROVIDERS}, got {provider!r}")
        if env.get("AGENT_REQUIRE_APPROVAL", "true").strip().lower() in (
                "false", "0", "no"):
            raise ConfigError(
                "approval gate cannot be disabled for outward actions")
        try:
            timeout = float(env.get("AGENT_TIMEOUT_S", "30"))
            retries = int(env.get("AGENT_MAX_RETRIES", "3"))
            ttl = int(env.get("AGENT_APPROVAL_TTL_MINUTES", "60"))
        except ValueError as exc:
            raise ConfigError(f"numeric config value is invalid: {exc}") from exc
        return cls(
            provider=provider,
            model=env.get("AGENT_MODEL", _DEFAULT_MODEL[provider]),
            api_key=env.get(_KEY_ENV[provider]) if provider in _KEY_ENV else None,
            base_url=env.get("AGENT_BASE_URL", _DEFAULT_BASE.get(provider)),
            timeout_s=timeout,
            max_retries=retries,
            approval_ttl_minutes=ttl,
        )

    def public_dict(self) -> dict:
        """Config safe to print: says whether a key exists, never the key."""
        return {
            "provider": self.provider,
            "model": self.model,
            "base_url": self.base_url,
            "api_key_present": bool(self.api_key),
            "timeout_s": self.timeout_s,
            "max_retries": self.max_retries,
            "approval_ttl_minutes": self.approval_ttl_minutes,
            "approval_required": True,
        }
