"""Tiny task queue + rule-based planner.

The planner is deliberately boring: it turns a goal like "draft a post
about X and schedule it" into an ordered task list with dependencies,
where the outward step is always an approval request, never a direct
publish. A real LLM planner could replace ``plan()`` later; the queue,
dependency and stop-at-approval behaviour would stay the same.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field

from .errors import ValidationError

OUTWARD_KINDS = {"request_schedule", "request_publish"}


@dataclass
class Task:
    id: str
    kind: str
    title: str
    priority: int = 5  # lower runs first
    depends_on: list = field(default_factory=list)
    payload: dict = field(default_factory=dict)
    status: str = "pending"  # pending|done|failed|blocked|awaiting_approval
    result: dict | None = None
    error: str | None = None

    def to_dict(self):
        return dict(self.__dict__)


class TaskQueue:
    def __init__(self):
        self.tasks: dict[str, Task] = {}
        self._counter = itertools.count(1)

    def add(self, kind, title, *, priority=5, depends_on=None, payload=None):
        depends_on = list(depends_on or [])
        for dep in depends_on:
            if dep not in self.tasks:
                raise ValidationError(f"unknown dependency task {dep!r}")
        task = Task(id=f"t{next(self._counter)}", kind=kind, title=title,
                    priority=priority, depends_on=depends_on,
                    payload=dict(payload or {}))
        self.tasks[task.id] = task
        return task

    def ready(self):
        ready = []
        for task in self.tasks.values():
            if task.status != "pending":
                continue
            if all(self.tasks[d].status == "done" for d in task.depends_on):
                ready.append(task)
        return sorted(ready, key=lambda t: (t.priority, t.id))

    def mark(self, task_id, status, *, result=None, error=None):
        task = self.tasks[task_id]
        task.status = status
        task.result = result
        task.error = error
        return task

    def summary(self):
        counts = {}
        for task in self.tasks.values():
            counts[task.status] = counts.get(task.status, 0) + 1
        return counts


def plan(goal: str) -> TaskQueue:
    """Decompose a goal into tasks. Outward intent always ends at an
    approval-request task -- the plan itself can never publish."""
    goal = (goal or "").strip()
    if not goal:
        raise ValidationError("goal must not be empty")
    low = goal.lower()
    queue = TaskQueue()
    last = None

    def chain(kind, title, priority, payload=None):
        nonlocal last
        task = queue.add(kind, title, priority=priority,
                         depends_on=[last] if last else [], payload=payload)
        last = task.id
        return task

    if any(word in low for word in ("inbox", "messages", "summarise",
                                     "summarize")):
        chain("summarise_inbox", "Summarise supplied inbox items", 1)
    if any(word in low for word in ("post", "draft", "write", "publish",
                                     "schedule")):
        topic = goal
        for prefix in ("draft a post about ", "write a post about ",
                       "post about ", "draft about "):
            if low.startswith(prefix):
                topic = goal[len(prefix):].strip()
                break
        chain("draft_post", f"Draft a post about {topic}", 2,
              payload={"topic": topic})
        if "schedule" in low:
            chain("request_schedule",
                  "Request approval to schedule the draft", 3)
        elif "publish" in low or "post it" in low:
            chain("request_publish",
                  "Request approval to publish the draft", 3)
    if not queue.tasks:
        chain("draft_post", f"Draft something for: {goal}", 2,
              payload={"topic": goal})
    return queue
