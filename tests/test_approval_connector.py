import unittest
from datetime import datetime, timedelta, timezone

from agent_connector.approval import ApprovalGate, fingerprint
from agent_connector.audit import AuditLog, redact
from agent_connector.connectors import MockLinkedInConnector
from agent_connector.errors import ApprovalError, ConnectorError, ValidationError

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class ApprovalGateTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        ids = iter(["a1", "a2", "a3"])
        self.gate = ApprovalGate(ttl_minutes=30, clock=self.clock,
                                 id_factory=lambda: next(ids))

    def test_happy_path_and_single_use(self):
        action = self.gate.request("publish_post", {"draft_id": "d1"})
        with self.assertRaises(ApprovalError):
            self.gate.check_executable(action.id, "publish_post",
                                       {"draft_id": "d1"})
        self.gate.approve(action.id)
        self.gate.check_executable(action.id, "publish_post",
                                   {"draft_id": "d1"})
        self.gate.mark_executed(action.id)
        with self.assertRaises(ApprovalError):
            self.gate.check_executable(action.id, "publish_post",
                                       {"draft_id": "d1"})

    def test_payload_tampering_refused(self):
        action = self.gate.request("publish_post", {"draft_id": "d1",
                                                    "text": "original"})
        with self.assertRaises(ApprovalError):
            self.gate.approve(action.id, payload={"draft_id": "d1",
                                                  "text": "swapped"})
        self.gate.approve(action.id)
        with self.assertRaises(ApprovalError):
            self.gate.check_executable(action.id, "publish_post",
                                       {"draft_id": "d1", "text": "swapped"})

    def test_expiry_and_reject(self):
        action = self.gate.request("schedule_post", {"draft_id": "d1"})
        self.clock.now += timedelta(minutes=31)
        with self.assertRaises(ApprovalError):
            self.gate.approve(action.id)
        self.assertEqual(self.gate.get(action.id).status, "expired")
        other = self.gate.request("publish_post", {"draft_id": "d2"})
        self.gate.reject(other.id)
        with self.assertRaises(ApprovalError):
            self.gate.approve(other.id)

    def test_unknown_id_and_fingerprint_stability(self):
        with self.assertRaises(ApprovalError):
            self.gate.approve("nope")
        self.assertEqual(fingerprint("k", {"a": 1, "b": 2}),
                         fingerprint("k", {"b": 2, "a": 1}))

    def test_round_trip_persistence(self):
        action = self.gate.request("publish_post", {"draft_id": "d1"})
        restored = ApprovalGate.from_dict(self.gate.to_dict(),
                                          clock=self.clock)
        self.assertEqual(restored.get(action.id).payload, {"draft_id": "d1"})


class ConnectorTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        ids = iter(["d1", "d2"])
        self.conn = MockLinkedInConnector(clock=self.clock,
                                          id_factory=lambda: next(ids))

    def test_draft_validation(self):
        with self.assertRaises(ValidationError):
            self.conn.create_draft("   ")
        with self.assertRaises(ValidationError):
            self.conn.create_draft("x" * 3001)
        draft = self.conn.create_draft("hello", tags=["build"])
        self.assertEqual(draft.status, "draft")

    def test_outward_actions_refuse_without_approval(self):
        draft = self.conn.create_draft("hello")
        future = (NOW + timedelta(days=1)).isoformat()
        with self.assertRaises(ConnectorError):
            self.conn.schedule_draft(draft.id, future)
        with self.assertRaises(ConnectorError):
            self.conn.publish_draft(draft.id)
        self.assertEqual(self.conn.get_draft(draft.id).status, "draft")

    def test_schedule_rules(self):
        draft = self.conn.create_draft("hello")
        with self.assertRaises(ValidationError):
            self.conn.schedule_draft(draft.id, "not-a-date", approved=True)
        with self.assertRaises(ValidationError):
            self.conn.schedule_draft(
                draft.id, (NOW - timedelta(hours=1)).isoformat(),
                approved=True)
        scheduled = self.conn.schedule_draft(
            draft.id, (NOW + timedelta(days=1)).isoformat(), approved=True)
        self.assertEqual(scheduled.status, "scheduled")
        with self.assertRaises(ConnectorError):
            self.conn.schedule_draft(
                draft.id, (NOW + timedelta(days=2)).isoformat(),
                approved=True)

    def test_publish_once_and_unknown_draft(self):
        draft = self.conn.create_draft("hello")
        self.conn.publish_draft(draft.id, approved=True)
        with self.assertRaises(ConnectorError):
            self.conn.publish_draft(draft.id, approved=True)
        with self.assertRaises(ConnectorError):
            self.conn.get_draft("missing")

    def test_inbox_items_must_be_supplied_well_formed(self):
        with self.assertRaises(ValidationError):
            self.conn.add_inbox_items([{"sender": "Asha"}])
        self.assertEqual(self.conn.add_inbox_items(
            [{"sender": "Asha", "body": "hi"}]), 1)
        self.assertEqual(len(self.conn.list_inbox(unread_only=True)), 1)

    def test_status_labels_mock_and_official_api(self):
        status = self.conn.status()
        self.assertTrue(status["official_api_required_for_real_use"])
        self.assertIn("mock", status["mode"])


class AuditTests(unittest.TestCase):
    def test_redaction_is_recursive(self):
        cleaned = redact({"api_key": "k", "nested": {"auth_token": "t"},
                          "ok": "visible", "list": [{"password": "p"}]})
        self.assertEqual(cleaned["api_key"], "[redacted]")
        self.assertEqual(cleaned["nested"]["auth_token"], "[redacted]")
        self.assertEqual(cleaned["list"][0]["password"], "[redacted]")
        self.assertEqual(cleaned["ok"], "visible")

    def test_record_and_query(self):
        log = AuditLog(clock=Clock())
        log.record("draft_created", draft_id="d1", api_key="k")
        events = log.events_named("draft_created")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["details"]["api_key"], "[redacted]")


if __name__ == "__main__":
    unittest.main()
