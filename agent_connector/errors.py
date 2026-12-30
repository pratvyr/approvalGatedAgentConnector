"""Error types. Keeping these separate makes retry / CLI handling honest:
a validation problem should never be retried, a 429 from a provider should.
"""


class AgentError(Exception):
    """Base class for everything this project raises on purpose."""


class ConfigError(AgentError):
    pass


class ValidationError(AgentError):
    pass


class ApprovalError(AgentError):
    pass


class ConnectorError(AgentError):
    pass


class ProviderError(AgentError):
    def __init__(self, message, *, retryable=False, status=None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status
