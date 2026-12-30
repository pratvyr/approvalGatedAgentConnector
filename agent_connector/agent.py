"""The agent service: LLM + connector + approval gate + audit, wired.

Flow this enforces:
  draft / summarise   -> free, nothing leaves the machine
  schedule / publish  -> becomes a pending approval; only an explicit
                         approve() of that exact payload lets it execute,
                         exactly once, and every step is audit-logged.
"""
from __future__ import annotations

import random
import time

from .approval import ApprovalGate
from .audit import AuditLog
from .config import Config
from .connectors import MockLinkedInConnector
from .errors import ValidationError
from .llm import LLMRequest, make_provider
from .planner import OUTWARD_KINDS, plan
from .retry import RetryPolicy, run_with_retry

# Requests this tool refuses by design. It is for drafting your own
# content and summarising data you supply -- not for growth-hacking.
_REFUSED_PHRASES = (
    "fake follower", "fake engagement", "buy followers", "scrape",
    "scraping", "spam", "auto-comment", "auto comment", "auto-like",
    "mass message", "password", "login as", "impersonate",
)

_SYSTEM = ("You help one person draft their own posts and summarise data "
           "they supplied. Be plain and honest; never invent results, "
           "metrics, or endorsements.")


def _check_intent(text: str):
    low = (text or "").lower()
    for phrase in _REFUSED_PHRASES:
        if phrase in low:
            raise ValidationError(
                f"refused: this tool does not do {phrase!r}. It drafts "
                "your own content and summarises data you supply, via "
                "official APIs only.")


class AgentService:
    def __init__(self, config=None, *, provider=None, connector=None,
                 gate=None, audit=None, sleep=time.sleep, rng=None):
        self.config = config or Config()
        self.provider = provider or make_provider(self.config)
        self.connector = connector or MockLinkedInConnector()
        self.gate = gate or ApprovalGate(
            ttl_minutes=self.config.approval_ttl_minutes)
        self.audit = audit or AuditLog()
        self.sleep = sleep
        self.rng = rng or random.Random(7)
        self.retry_policy = RetryPolicy(max_attempts=self.config.max_retries)

    # -- LLM helper ----------------------------------------------------
    def _complete(self, user: str) -> str:
        request = LLMRequest(system=_SYSTEM, user=user)

        def call():
            return self.provider.complete(request)

        def on_retry(attempt, delay, exc):
            self.audit.record("provider_retry", attempt=attempt,
                              delay_s=round(delay, 3), error=str(exc))

        response = run_with_retry(call, self.retry_policy, sleep=self.sleep,
                                  rng=self.rng, on_retry=on_retry)
        self.audit.record("llm_complete", provider=response.provider,
                          model=response.model,
                          output_chars=len(response.text))
        return response.text

    # -- free actions (nothing outward) --------------------------------
    def draft_post(self, topic: str, *, tone="plain", audience="",
                   tags=None):
        topic = (topic or "").strip()
        if not topic:
            raise ValidationError("topic must not be empty")
        _check_intent(topic)
        text = self._complete(
            "DRAFT_POST\n"
            f"Topic: {topic}\nTone: {tone}\nAudience: {audience}\n"
            "Write a short first-person post. No invented metrics.")
        draft = self.connector.create_draft(text, tags=tags)
        self.audit.record("draft_created", draft_id=draft.id, topic=topic)
        return draft

    def summarise_inbox(self, items=None) -> str:
        if items is not None:
            self.connector.add_inbox_items(items)
        inbox = self.connector.list_inbox()
        if not inbox:
            raise ValidationError(
                "no inbox items supplied; pass items explicitly "
                "(this tool never fetches an inbox itself)")
        listing = "\n".join(f"- [{i.sender}] {i.body}" for i in inbox)
        summary = self._complete(
            "SUMMARISE\nSummarise these supplied inbox items, one line "
            f"each, most important first:\n{listing}")
        # Audit counts, not bodies: the log should not become a second
        # copy of someone's messages.
        self.audit.record("inbox_summarised", item_count=len(inbox))
        return summary

    def summarise_profile(self, profile: dict) -> str:
        if not isinstance(profile, dict) or not profile:
            raise ValidationError("profile must be a non-empty dict of "
                                  "facts you supply")
        _check_intent(" ".join(str(v) for v in profile.values()))
        facts = "\n".join(f"- {k}: {v}" for k, v in sorted(profile.items()))
        summary = self._complete(
            f"PROFILE_SUMMARY\nSummarise only these supplied facts:\n{facts}")
        self.audit.record("profile_summarised", fields=sorted(profile))
        return summary

    # -- outward actions: request -> approve -> execute -----------------
    def request_schedule(self, draft_id: str, when_iso: str):
        draft = self.connector.get_draft(draft_id)  # validates existence
        if draft.status != "draft":
            raise ValidationError(
                f"draft {draft_id} is {draft.status}, cannot schedule")
        action = self.gate.request(
            "schedule_post", {"draft_id": draft_id, "when": when_iso,
                              "text": draft.text})
        self.audit.record("approval_requested", action_id=action.id,
                          kind=action.kind, draft_id=draft_id,
                          when=when_iso)
        return action

    def request_publish(self, draft_id: str):
        draft = self.connector.get_draft(draft_id)
        if draft.status == "published":
            raise ValidationError(f"draft {draft_id} is already published")
        action = self.gate.request(
            "publish_post", {"draft_id": draft_id, "text": draft.text})
        self.audit.record("approval_requested", action_id=action.id,
                          kind=action.kind, draft_id=draft_id)
        return action

    def approve(self, action_id: str):
        action = self.gate.approve(action_id)
        self.audit.record("approval_granted", action_id=action_id,
                          kind=action.kind)
        return action

    def reject(self, action_id: str):
        action = self.gate.reject(action_id)
        self.audit.record("approval_rejected", action_id=action_id,
                          kind=action.kind)
        return action

    def execute_approved(self, action_id: str):
        """Run an approved outward action exactly once.

        The gate verifies kind + payload fingerprint first. If the
        connector then fails, the approval stays usable for a retry
        (it is only consumed on success) and the failure is audited.
        """
        action = self.gate.get(action_id)
        self.gate.check_executable(action_id, action.kind, action.payload)
        try:
            if action.kind == "schedule_post":
                result = self.connector.schedule_draft(
                    action.payload["draft_id"], action.payload["when"],
                    approved=True)
            elif action.kind == "publish_post":
                result = self.connector.publish_draft(
                    action.payload["draft_id"], approved=True)
            else:  # pragma: no cover - gate only stores our kinds
                raise ValidationError(f"unknown action kind {action.kind!r}")
        except Exception as exc:
            self.audit.record("outward_action_failed", action_id=action_id,
                              kind=action.kind, error=str(exc))
            raise
        self.gate.mark_executed(action_id)
        self.audit.record("outward_action_executed", action_id=action_id,
                          kind=action.kind, draft_id=result.id,
                          draft_status=result.status,
                          connector=self.connector.name)
        return result

    # -- planner ---------------------------------------------------------
    def run_plan(self, goal: str, *, schedule_when=None) -> dict:
        """Execute a planned goal, stopping at the approval step.

        Returns a report dict; an outward step shows up as a pending
        approval id for a human to decide on, never as a done publish.
        """
        _check_intent(goal)
        queue = plan(goal)
        last_draft_id = None
        pending_action_id = None
        while True:
            ready = queue.ready()
            if not ready:
                break
            task = ready[0]
            try:
                if task.kind == "summarise_inbox":
                    result = {"summary": self.summarise_inbox()}
                elif task.kind == "draft_post":
                    draft = self.draft_post(task.payload["topic"])
                    last_draft_id = draft.id
                    result = {"draft_id": draft.id}
                elif task.kind in OUTWARD_KINDS:
                    if last_draft_id is None:
                        raise ValidationError("no draft to act on")
                    if task.kind == "request_schedule":
                        if not schedule_when:
                            raise ValidationError(
                                "schedule_when is required to request "
                                "scheduling")
                        action = self.request_schedule(last_draft_id,
                                                       schedule_when)
                    else:
                        action = self.request_publish(last_draft_id)
                    pending_action_id = action.id
                    queue.mark(task.id, "awaiting_approval",
                               result={"action_id": action.id})
                    continue
                else:  # pragma: no cover
                    raise ValidationError(f"unknown task kind {task.kind!r}")
            except Exception as exc:
                queue.mark(task.id, "failed", error=str(exc))
                break
            queue.mark(task.id, "done", result=result)
        report = {
            "goal": goal,
            "tasks": [t.to_dict() for t in queue.tasks.values()],
            "task_summary": queue.summary(),
            "draft_id": last_draft_id,
            "pending_action_id": pending_action_id,
        }
        self.audit.record("plan_run", goal=goal,
                          task_summary=report["task_summary"],
                          pending_action_id=pending_action_id)
        return report

    def status(self) -> dict:
        return {
            "config": self.config.public_dict(),
            "connector": self.connector.status(),
            "pending_approvals": [a.id for a in self.gate.pending()],
            "audit_events": len(self.audit.events),
        }
