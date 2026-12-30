"""Small exponential-backoff helper.

Only errors flagged ``retryable`` are retried. Sleep and randomness are
injectable so tests run instantly and deterministically.
"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass

from .errors import ProviderError


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay_s: float = 0.5
    max_delay_s: float = 8.0
    jitter_s: float = 0.25

    def __post_init__(self):
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay_s < 0 or self.max_delay_s < self.base_delay_s:
            raise ValueError("delays must satisfy 0 <= base <= max")

    def delay_for(self, attempt: int, rng: random.Random) -> float:
        """Delay before retry number ``attempt`` (1 = first retry)."""
        backoff = min(self.max_delay_s, self.base_delay_s * (2 ** (attempt - 1)))
        return backoff + rng.uniform(0, self.jitter_s)


def run_with_retry(fn, policy: RetryPolicy, *, sleep=time.sleep, rng=None, on_retry=None):
    rng = rng or random.Random()
    attempt = 0
    while True:
        attempt += 1
        try:
            return fn()
        except ProviderError as exc:
            if not exc.retryable or attempt >= policy.max_attempts:
                raise
            delay = policy.delay_for(attempt, rng)
            if on_retry is not None:
                on_retry(attempt, delay, exc)
            sleep(delay)
