"""Connector abstraction + a LinkedIn-style mock backend.

IMPORTANT, plainly: this does not talk to LinkedIn. There is no scraping,
no password handling, no unofficial API, no fake engagement. A real
LinkedIn integration would need LinkedIn's official API with OAuth and
the relevant partner permissions, and it is intentionally not wired up
here. The mock backend keeps drafts / inbox items / schedules in memory
(or a local JSON state file) so the agent workflow -- draft, summarise,
request approval, then act -- can be built and tested end to end offline.

Outward methods (``schedule_draft`` / ``publish_draft``) refuse to run
unless the caller passes ``approved=True``, which the agent service only
does after the approval gate has verified an approval. Defence in depth:
even a buggy caller cannot publish by accident through this layer alone
without explicitly claiming approval, and the service layer checks the
real gate before claiming it.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .errors import ConnectorError, ValidationError

MAX_POST_CHARS = 3000  # LinkedIn's documented post limit, used as a sanity cap


@dataclass
class Draft:
    id: str
    text: str
    tags: list = field(default_factory=list)
    status: str = "draft"  # draft|scheduled|published
    created_at: str = ""
    scheduled_for: str | None = None
    published_at: str | None = None

    def to_dict(self):
        return dict(self.__dict__)


@dataclass
class InboxItem:
    sender: str
    body: str
    received_at: str = ""
    unread: bool = True

    def to_dict(self):
        return dict(self.__dict__)


class MockLinkedInConnector:
    """In-memory stand-in with the shape a real official-API connector
    would expose. ``official_api_required`` is surfaced in status output
    so nobody mistakes the mock for the real thing."""

    name = "linkedin-mock"
    official_api_required = True
    outward_actions = ("schedule_post", "publish_post")

    def __init__(self, clock=None, id_factory=None):
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.id_factory = id_factory or (lambda: uuid.uuid4().hex[:10])
        self.drafts: dict[str, Draft] = {}
        self.inbox: list[InboxItem] = []

    # -- internal (nothing leaves the machine) -------------------------
    def create_draft(self, text: str, tags=None) -> Draft:
        text = (text or "").strip()
        if not text:
            raise ValidationError("draft text must not be empty")
        if len(text) > MAX_POST_CHARS:
            raise ValidationError(
                f"draft is {len(text)} chars; limit is {MAX_POST_CHARS}")
        draft = Draft(id=self.id_factory(), text=text,
                      tags=list(tags or []),
                      created_at=self.clock().isoformat())
        self.drafts[draft.id] = draft
        return draft

    def get_draft(self, draft_id: str) -> Draft:
        try:
            return self.drafts[draft_id]
        except KeyError:
            raise ConnectorError(f"unknown draft id {draft_id!r}") from None

    def list_drafts(self, status=None):
        drafts = list(self.drafts.values())
        return [d for d in drafts if status is None or d.status == status]

    def add_inbox_items(self, items) -> int:
        """Inbox items are supplied by the user (export / paste / fixture).
        This connector never fetches anyone's inbox itself."""
        added = 0
        for raw in items:
            if not isinstance(raw, dict) or not raw.get("sender") \
                    or not raw.get("body"):
                raise ValidationError(
                    "each inbox item needs at least 'sender' and 'body'")
            self.inbox.append(InboxItem(
                sender=str(raw["sender"]), body=str(raw["body"]),
                received_at=str(raw.get("received_at", "")),
                unread=bool(raw.get("unread", True))))
            added += 1
        return added

    def list_inbox(self, unread_only=False):
        return [i for i in self.inbox if not unread_only or i.unread]

    # -- outward (approval required) -----------------------------------
    def _require_approval(self, approved: bool, what: str):
        if not approved:
            raise ConnectorError(
                f"refusing to {what} without approval; outward actions "
                "go through the approval gate first")

    def schedule_draft(self, draft_id: str, when_iso: str, *,
                       approved=False) -> Draft:
        self._require_approval(approved, "schedule a post")
        draft = self.get_draft(draft_id)
        if draft.status != "draft":
            raise ConnectorError(
                f"draft {draft_id} is {draft.status}, cannot schedule")
        try:
            when = datetime.fromisoformat(when_iso)
        except (TypeError, ValueError):
            raise ValidationError(
                f"schedule time {when_iso!r} is not ISO-8601") from None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when <= self.clock():
            raise ValidationError("schedule time must be in the future")
        draft.status = "scheduled"
        draft.scheduled_for = when.isoformat()
        return draft

    def publish_draft(self, draft_id: str, *, approved=False) -> Draft:
        self._require_approval(approved, "publish a post")
        draft = self.get_draft(draft_id)
        if draft.status == "published":
            raise ConnectorError(f"draft {draft_id} is already published")
        draft.status = "published"
        draft.published_at = self.clock().isoformat()
        draft.scheduled_for = None
        return draft

    # -- persistence ---------------------------------------------------
    def to_dict(self):
        return {
            "drafts": [d.to_dict() for d in self.drafts.values()],
            "inbox": [i.to_dict() for i in self.inbox],
        }

    @classmethod
    def from_dict(cls, data, **kwargs):
        conn = cls(**kwargs)
        for raw in data.get("drafts", []):
            draft = Draft(**raw)
            conn.drafts[draft.id] = draft
        conn.inbox = [InboxItem(**raw) for raw in data.get("inbox", [])]
        return conn

    def status(self) -> dict:
        return {
            "connector": self.name,
            "mode": "mock (offline, in-memory/local state)",
            "official_api_required_for_real_use": True,
            "drafts": len(self.drafts),
            "scheduled": len(self.list_drafts("scheduled")),
            "published_mock": len(self.list_drafts("published")),
            "inbox_items_supplied": len(self.inbox),
        }
