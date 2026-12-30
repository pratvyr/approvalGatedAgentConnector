"""CLI. Default provider is the offline mock, so `demo` works with no
keys and no network:

    python -m agent_connector demo
    python -m agent_connector draft --topic "my ESP32 sensor build"
    python -m agent_connector summarise-inbox --file examples/sample_inbox.json
    python -m agent_connector schedule --draft-id <id> --when 2027-01-05T09:00:00+05:30
    python -m agent_connector approve --action-id <id>   # then execute
    python -m agent_connector status

State (drafts, approvals) lives in a local JSON file (--state). It never
contains API keys; those come from the environment only.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .agent import AgentService
from .approval import ApprovalGate
from .audit import AuditLog
from .config import Config
from .connectors import MockLinkedInConnector
from .errors import AgentError

_SAMPLE_INBOX = [
    {"sender": "Asha (hackathon teammate)",
     "body": "PPT draft is ready. Can you review the architecture slide "
             "tonight? Deadline is tomorrow morning."},
    {"sender": "Recruiter, Example Labs",
     "body": "Thanks for applying. Are you available for a 30 minute "
             "call this week about the embedded internship?"},
    {"sender": "Newsletter",
     "body": "This week in embedded: new ESP32 boards and a RISC-V "
             "toolchain release."},
]


def _load_service(state_path: Path, audit_path=None) -> AgentService:
    config = Config.from_env()
    connector, gate = MockLinkedInConnector(), ApprovalGate(
        ttl_minutes=config.approval_ttl_minutes)
    if state_path.exists():
        data = json.loads(state_path.read_text(encoding="utf-8"))
        connector = MockLinkedInConnector.from_dict(data.get("connector", {}))
        gate = ApprovalGate.from_dict(
            data.get("gate", {}), ttl_minutes=config.approval_ttl_minutes)
    return AgentService(config, connector=connector, gate=gate,
                        audit=AuditLog(audit_path))


def _save_service(service: AgentService, state_path: Path):
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({
        "connector": service.connector.to_dict(),
        "gate": service.gate.to_dict(),
    }, indent=2), encoding="utf-8")


def _demo(out) -> int:
    service = AgentService(Config())  # mock provider, mock connector
    out("== approval-gated agent connector: offline demo ==")
    out("Provider: mock (offline). Connector: linkedin-mock "
        "(real LinkedIn would need the official API + OAuth; not wired).")
    out("")
    out("-- 1. summarise supplied inbox items")
    out(service.summarise_inbox(_SAMPLE_INBOX))
    out("")
    out("-- 2. draft a post (nothing leaves the machine)")
    draft = service.draft_post("an approval-gated agent connector I built",
                               audience="student builders")
    out(draft.text)
    out("")
    out("-- 3. ask to schedule it -> this only creates a pending approval")
    when = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    action = service.request_schedule(draft.id, when)
    out(f"pending action {action.id} (kind={action.kind}, when={when})")
    out(f"draft status is still: {service.connector.get_draft(draft.id).status}")
    out("")
    out("-- 4. executing without approval is refused")
    try:
        service.execute_approved(action.id)
        out("ERROR: executed without approval (this should not happen)")
        return 1
    except AgentError as exc:
        out(f"refused as designed: {exc}")
    out("")
    out("-- 5. human approves the exact payload, then it executes (mock)")
    service.approve(action.id)
    result = service.execute_approved(action.id)
    out(f"draft {result.id} status: {result.status} "
        f"for {result.scheduled_for} [mock only, nothing was posted]")
    out("")
    out("-- 6. audit trail")
    for entry in service.audit.events:
        out(f"  {entry['event']}: {json.dumps(entry['details'], sort_keys=True)}")
    return 0


def main(argv=None, out=print, err=None) -> int:
    err = err or (lambda msg: print(msg, file=sys.stderr))
    parser = argparse.ArgumentParser(prog="agent_connector")
    parser.add_argument("--state", default=".agent_state.json")
    parser.add_argument("--audit-log", default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo")
    sub.add_parser("status")
    p = sub.add_parser("draft"); p.add_argument("--topic", required=True)
    p.add_argument("--tone", default="plain"); p.add_argument("--audience", default="")
    p = sub.add_parser("summarise-inbox"); p.add_argument("--file", required=True)
    p = sub.add_parser("plan"); p.add_argument("--goal", required=True)
    p.add_argument("--schedule-when", default=None)
    p = sub.add_parser("schedule")
    p.add_argument("--draft-id", required=True); p.add_argument("--when", required=True)
    p = sub.add_parser("publish"); p.add_argument("--draft-id", required=True)
    p = sub.add_parser("approve"); p.add_argument("--action-id", required=True)
    p = sub.add_parser("reject"); p.add_argument("--action-id", required=True)
    p = sub.add_parser("execute"); p.add_argument("--action-id", required=True)
    args = parser.parse_args(argv)

    try:
        if args.command == "demo":
            return _demo(out)
        state_path = Path(args.state)
        service = _load_service(state_path, args.audit_log)
        if args.command == "status":
            out(json.dumps(service.status(), indent=2))
            return 0
        if args.command == "draft":
            draft = service.draft_post(args.topic, tone=args.tone,
                                       audience=args.audience)
            out(f"draft {draft.id}:\n{draft.text}")
        elif args.command == "summarise-inbox":
            items = json.loads(Path(args.file).read_text(encoding="utf-8"))
            out(service.summarise_inbox(items))
        elif args.command == "plan":
            report = service.run_plan(args.goal,
                                      schedule_when=args.schedule_when)
            out(json.dumps(report, indent=2))
        elif args.command == "schedule":
            action = service.request_schedule(args.draft_id, args.when)
            out(f"pending approval {action.id}: schedule draft "
                f"{args.draft_id} for {args.when}. "
                f"Run: approve --action-id {action.id}")
        elif args.command == "publish":
            action = service.request_publish(args.draft_id)
            out(f"pending approval {action.id}: publish draft "
                f"{args.draft_id} [mock]. "
                f"Run: approve --action-id {action.id}")
        elif args.command == "approve":
            service.approve(args.action_id)
            result = service.execute_approved(args.action_id)
            out(f"approved and executed [mock]: draft {result.id} "
                f"is now {result.status}")
        elif args.command == "reject":
            service.reject(args.action_id)
            out(f"rejected action {args.action_id}; nothing was sent")
        elif args.command == "execute":
            result = service.execute_approved(args.action_id)
            out(f"executed [mock]: draft {result.id} is now {result.status}")
        _save_service(service, state_path)
        return 0
    except (AgentError, OSError, ValueError) as exc:
        err(f"error: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
