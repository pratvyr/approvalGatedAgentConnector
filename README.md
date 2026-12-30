# approval-gated-agent-connector

I wanted to understand what an "AI agent that works inside another app
for you" actually needs before it should be trusted with anything. My
answer, at least for now: it can draft and summarise on its own, but
anything outward — scheduling or publishing a post — should stop and
ask a human first, with the exact text shown, and that approval should
expire and work exactly once.

So this is a small, stdlib-only Python version of that idea, built
around a LinkedIn-style workflow: draft posts, summarise inbox/profile
items you supply, schedule content. The connector is a **mock** — see
the honest limitations below before anything else.

## Run it (offline, no keys, no network)

```bash
python3 -m agent_connector demo
python3 -m unittest discover -s tests -v
```

The demo summarises sample inbox items, drafts a post, asks to schedule
it, shows the execution being refused without approval, then approves
and executes against the mock, and prints the audit trail.

Stateful CLI (drafts/approvals saved to a local JSON state file):

```bash
python3 -m agent_connector draft --topic "my ESP32 sensor build"
python3 -m agent_connector summarise-inbox --file examples/sample_inbox.json
python3 -m agent_connector schedule --draft-id <id> --when 2027-01-05T09:00:00+05:30
python3 -m agent_connector approve --action-id <id>
python3 -m agent_connector status
python3 -m agent_connector plan --goal "summarise my inbox and draft a post about sensors, then schedule it" --schedule-when 2027-01-05T09:00:00+05:30
```

## How it fits together

- `agent_connector/llm.py` — provider-agnostic LLM interface.
  `MockProvider` is the default (offline, deterministic, clearly
  labelled mock output). `ClaudeProvider` / `OpenAIProvider` are thin
  stdlib-HTTP clients for the official APIs, key from the environment
  (`ANTHROPIC_API_KEY` / `OPENAI_API_KEY`), tested with a fake transport.
- `agent_connector/connectors.py` — connector abstraction with a
  LinkedIn-style mock backend: drafts, supplied inbox items, scheduling.
  Outward methods refuse to run without approval.
- `agent_connector/approval.py` — the gate. Pending actions carry a
  SHA-256 fingerprint of the exact payload, expire (default 60 min),
  and can be executed once. Approving one text cannot be reused for a
  swapped text.
- `agent_connector/planner.py` — tiny task queue + rule-based planner.
  A plan's outward step is always an approval *request*; a plan can
  never publish by itself.
- `agent_connector/agent.py` — the service wiring it together, with
  retries/backoff for retryable provider errors and an audit log.
- `agent_connector/audit.py` — JSONL audit trail with recursive
  redaction of secret-looking keys. Inbox bodies are not copied into it.
- `agent_connector/config.py` — env-only config. There is deliberately
  no setting to disable the approval gate; trying raises an error.

Configuration (all optional): `AGENT_PROVIDER=mock|claude|openai`,
`AGENT_MODEL`, `AGENT_TIMEOUT_S`, `AGENT_MAX_RETRIES`,
`AGENT_APPROVAL_TTL_MINUTES`.

## What it refuses to do

Scraping, fake engagement/followers, spam, auto-commenting, mass
messaging, impersonation, and anything involving someone's password.
Those intents are rejected in code, not just in this README. It drafts
your own content and summarises data you supply.

## Honest limitations

- **It does not talk to LinkedIn.** A real integration needs LinkedIn's
  official API with OAuth and the relevant permissions; that is not
  wired up here, on purpose. "Published"/"scheduled" in the demo mean
  the mock backend changed a status field. Nothing was posted anywhere.
- The Claude/OpenAI clients are written against the documented
  request/response shapes and unit-tested with an injected fake
  transport. They were **not** run against the live APIs while building
  this (no keys were used), so treat them as unvalidated against the
  real services.
- The mock LLM is templated text, not a model. Its drafts say so.
- The planner is rule-based keyword matching, not LLM planning.
- State is a local JSON file, single-user, no locking. Fine for a
  personal tool prototype; not a service.
- Approval is CLI-based. A real version wants a proper review UI
  showing the exact payload before approve/reject.

## Tests

40 unit tests, all offline, covering: config validation and the
non-disableable gate, mock provider determinism, HTTP provider shapes /
error mapping / key-not-in-errors, retry backoff, approval expiry /
tamper refusal / single use, connector refusal without approval,
schedule validation, audit redaction, the full draft→approve→execute
flow, refused intents, planner stopping at approval, and CLI round
trips including the demo.

Built 2026-12-30. Python 3 stdlib only, no dependencies.
