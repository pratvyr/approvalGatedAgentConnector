"""Approval-gated agent connector.

An LLM drafts and summarises; a human approves anything outward.
Mock-first and offline by default; real providers / real LinkedIn
(official API + OAuth only) are deliberately not wired up by default.
"""
from .agent import AgentService
from .approval import ApprovalGate
from .config import Config
from .connectors import MockLinkedInConnector

__all__ = ["AgentService", "ApprovalGate", "Config", "MockLinkedInConnector"]
__version__ = "0.1.0"
