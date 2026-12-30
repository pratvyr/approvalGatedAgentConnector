"""Approval gate for outward actions.

The agent can draft and summarise freely (nothing leaves the machine),
but anything outward -- scheduling or publishing a post -- first becomes
a pending action here. A human approves the exact payload (checked by
SHA-256 fingerprint, so approving one text cannot be reused for another),
approvals expire, and each approval can be executed exactly once.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .errors import ApprovalError


def fingerprint(kind: str, payload: dict) -> str:
    canonical = json.dumps({"kind": kind, "payload": payload},
                           sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class PendingAction:
    id: str
    kind: str
    payload: dict
    fingerprint: str
    created_at: str
    expires_at: str
    status: str = "pending"  # pending|approved|rejected|executed|expired
    decided_at: str | None = None

    def to_dict(self):
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, data):
        return cls(**data)


class ApprovalGate:
    def __init__(self, ttl_minutes=60, clock=None, id_factory=None):
        self.ttl = timedelta(minutes=ttl_minutes)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.id_factory = id_factory or (lambda: uuid.uuid4().hex[:12])
        self.actions: dict[str, PendingAction] = {}

    # -- lifecycle -----------------------------------------------------
    def request(self, kind: str, payload: dict) -> PendingAction:
        now = self.clock()
        action = PendingAction(
            id=self.id_factory(), kind=kind, payload=dict(payload),
            fingerprint=fingerprint(kind, payload),
            created_at=now.isoformat(),
            expires_at=(now + self.ttl).isoformat())
        self.actions[action.id] = action
        return action

    def _get(self, action_id: str) -> PendingAction:
        try:
            action = self.actions[action_id]
        except KeyError:
            raise ApprovalError(f"unknown action id {action_id!r}") from None
        if action.status in ("pending", "approved") and \
                self.clock() > datetime.fromisoformat(action.expires_at):
            action.status = "expired"
        return action

    def get(self, action_id: str) -> PendingAction:
        return self._get(action_id)

    def approve(self, action_id: str, payload: dict | None = None) -> PendingAction:
        action = self._get(action_id)
        if action.status != "pending":
            raise ApprovalError(
                f"action {action_id} is {action.status}, cannot approve")
        if payload is not None and \
                fingerprint(action.kind, payload) != action.fingerprint:
            raise ApprovalError(
                "payload does not match the action that was requested; "
                "refusing to approve a different action than the one shown")
        action.status = "approved"
        action.decided_at = self.clock().isoformat()
        return action

    def reject(self, action_id: str) -> PendingAction:
        action = self._get(action_id)
        if action.status not in ("pending", "approved"):
            raise ApprovalError(
                f"action {action_id} is {action.status}, cannot reject")
        action.status = "rejected"
        action.decided_at = self.clock().isoformat()
        return action

    def check_executable(self, action_id: str, kind: str, payload: dict):
        """Verify (without consuming) that an approved action matches."""
        action = self._get(action_id)
        if action.status != "approved":
            raise ApprovalError(
                f"action {action_id} is {action.status}; outward actions "
                "need an explicit approval first")
        if action.kind != kind or \
                fingerprint(kind, payload) != action.fingerprint:
            raise ApprovalError("approved payload does not match execution payload")
        return action

    def mark_executed(self, action_id: str) -> PendingAction:
        action = self._get(action_id)
        if action.status != "approved":
            raise ApprovalError(
                f"action {action_id} is {action.status}, cannot mark executed")
        action.status = "executed"
        action.decided_at = self.clock().isoformat()
        return action

    def pending(self):
        return [a for a in self.actions.values()
                if self._get(a.id).status == "pending"]

    # -- persistence ---------------------------------------------------
    def to_dict(self):
        return {"actions": [a.to_dict() for a in self.actions.values()]}

    @classmethod
    def from_dict(cls, data, **kwargs):
        gate = cls(**kwargs)
        for raw in data.get("actions", []):
            action = PendingAction.from_dict(raw)
            gate.actions[action.id] = action
        return gate
