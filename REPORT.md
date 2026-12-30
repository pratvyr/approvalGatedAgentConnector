# Report — approval-gated-agent-connector — 2026-12-30

## What I built today

An AI-agent/automator prototype in the "AI that helps a person do things
inside another app" style, with the part I actually care about being
the safety shape rather than the drafting:

- Provider-agnostic LLM layer: offline deterministic mock by default,
  plus Claude-style and OpenAI-style HTTP clients (official APIs, key
  from environment only) behind the same interface.
- A LinkedIn-style connector abstraction with a mock backend: draft
  posts, summarise inbox/profile items the user supplies, schedule
  content. Real LinkedIn is explicitly not wired — that needs the
  official API + OAuth and partner permissions.
- An approval gate in front of every outward action: exact-payload
  fingerprint, expiry, single use, reject path.
- A small task queue/planner whose outward step is always an approval
  request, retries with exponential backoff for retryable provider
  errors, a redacting audit log, env-only config, and a CLI with an
  offline demo.

## What I verified

- `python3 -m unittest discover -s tests -v` — 40 tests, all passing,
  fully offline. Includes the negative cases: executing without
  approval is refused, approving a swapped payload is refused, expired
  approvals are refused, an approval cannot be executed twice, the
  connector itself refuses outward actions without approval, and
  scraping/spam/fake-engagement intents are rejected.
- `python3 -m agent_connector demo` runs end to end offline and shows
  the refusal-then-approve flow plus the audit trail.

## What I did not verify / limitations

- No live Claude or OpenAI API call was made (no keys used); those
  clients are tested only against a fake transport and the documented
  request/response shapes.
- Nothing was posted or scheduled on any real platform. The connector
  is a mock; "scheduled"/"published" are local status changes.
- Mock LLM output is templated and labelled as mock. The planner is
  rule-based. State is a single local JSON file with no locking.
- No scraping, credential handling, or fake-engagement features exist
  in the code; those requests are refused by design.

## Next steps if I continue this

1. A small review UI for approvals (show exact payload, approve/reject).
2. Validate one real provider client with my own key and record the
   result honestly.
3. Only if official LinkedIn API access is available: implement that
   connector behind the same interface and gate.
