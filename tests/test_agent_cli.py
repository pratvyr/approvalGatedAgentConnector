import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_connector.agent import AgentService
from agent_connector.cli import main
from agent_connector.config import Config
from agent_connector.errors import (ApprovalError, ProviderError,
                                   ValidationError)
from agent_connector.llm import LLMResponse
from agent_connector.planner import plan

FUTURE = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()


class AgentFlowTests(unittest.TestCase):
    def setUp(self):
        self.service = AgentService(Config())

    def test_draft_then_schedule_only_after_approval(self):
        draft = self.service.draft_post("my ESP32 sensor build")
        action = self.service.request_schedule(draft.id, FUTURE)
        # Requesting approval must not change the draft.
        self.assertEqual(
            self.service.connector.get_draft(draft.id).status, "draft")
        with self.assertRaises(ApprovalError):
            self.service.execute_approved(action.id)
        self.service.approve(action.id)
        result = self.service.execute_approved(action.id)
        self.assertEqual(result.status, "scheduled")
        with self.assertRaises(ApprovalError):  # single use
            self.service.execute_approved(action.id)
        events = [e["event"] for e in self.service.audit.events]
        for expected in ("draft_created", "approval_requested",
                         "approval_granted", "outward_action_executed"):
            self.assertIn(expected, events)

    def test_reject_means_nothing_happens(self):
        draft = self.service.draft_post("a build log")
        action = self.service.request_publish(draft.id)
        self.service.reject(action.id)
        with self.assertRaises(ApprovalError):
            self.service.execute_approved(action.id)
        self.assertEqual(
            self.service.connector.get_draft(draft.id).status, "draft")

    def test_failed_execution_keeps_approval_for_retry(self):
        draft = self.service.draft_post("a build log")
        past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        action = self.service.request_schedule(draft.id, past)
        self.service.approve(action.id)
        with self.assertRaises(ValidationError):
            self.service.execute_approved(action.id)
        self.assertEqual(self.service.gate.get(action.id).status, "approved")
        self.assertEqual(len(self.service.audit.events_named(
            "outward_action_failed")), 1)

    def test_summarise_inbox_and_profile(self):
        summary = self.service.summarise_inbox([
            {"sender": "Asha", "body": "Review the slide tonight. Please."}])
        self.assertIn("Asha", summary)
        profile = self.service.summarise_profile(
            {"role": "ECE student", "interests": "embedded"})
        self.assertIn("ECE student", profile)
        with self.assertRaises(ValidationError):
            AgentService(Config()).summarise_inbox()

    def test_refused_intents(self):
        for topic in ("how to scrape LinkedIn profiles",
                      "get fake followers fast",
                      "spam my connections"):
            with self.assertRaises(ValidationError):
                self.service.draft_post(topic)

    def test_provider_retry_wired_through_service(self):
        class Flaky:
            name, model = "flaky", "f1"
            calls = 0

            def complete(self, request):
                Flaky.calls += 1
                if Flaky.calls == 1:
                    raise ProviderError("429", retryable=True)
                return LLMResponse(text="draft text", provider="flaky",
                                   model="f1")

        service = AgentService(Config(), provider=Flaky(),
                               sleep=lambda s: None)
        draft = service.draft_post("sensors")
        self.assertEqual(draft.text, "draft text")
        self.assertEqual(len(service.audit.events_named("provider_retry")), 1)


class PlannerTests(unittest.TestCase):
    def test_plan_stops_at_approval(self):
        service = AgentService(Config())
        service.summarise_inbox([{"sender": "A", "body": "Hello there."}])
        report = service.run_plan(
            "summarise my inbox and draft a post about sensors, "
            "then schedule it", schedule_when=FUTURE)
        kinds = [t["kind"] for t in report["tasks"]]
        self.assertEqual(kinds, ["summarise_inbox", "draft_post",
                                 "request_schedule"])
        self.assertIsNotNone(report["pending_action_id"])
        draft = service.connector.get_draft(report["draft_id"])
        self.assertEqual(draft.status, "draft")  # NOT scheduled yet

    def test_plan_dependency_order_and_empty_goal(self):
        queue = plan("draft a post about OLED displays and publish it")
        ready = queue.ready()
        self.assertEqual([t.kind for t in ready], ["draft_post"])
        with self.assertRaises(ValidationError):
            plan("   ")


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        lines, errors = [], []
        code = main(argv, out=lines.append, err=errors.append)
        return code, "\n".join(lines), "\n".join(errors)

    def test_demo_runs_offline_and_shows_gate(self):
        code, out, _ = self.run_cli(["demo"])
        self.assertEqual(code, 0)
        self.assertIn("refused as designed", out)
        self.assertIn("nothing was posted", out)
        self.assertIn("official API", out)

    def test_stateful_draft_schedule_approve_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = str(Path(tmp) / "state.json")
            code, out, _ = self.run_cli(
                ["--state", state, "draft", "--topic", "sensor build"])
            self.assertEqual(code, 0)
            draft_id = out.split()[1].rstrip(":")
            code, out, _ = self.run_cli(
                ["--state", state, "schedule", "--draft-id", draft_id,
                 "--when", FUTURE])
            self.assertEqual(code, 0)
            action_id = out.split("pending approval ")[1].split(":")[0]
            code, out, _ = self.run_cli(
                ["--state", state, "approve", "--action-id", action_id])
            self.assertEqual(code, 0)
            self.assertIn("scheduled", out)
            # State file must not contain anything key-like.
            self.assertNotIn("api_key", Path(state).read_text())

    def test_cli_error_returns_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err = self.run_cli(
                ["--state", str(Path(tmp) / "s.json"), "publish",
                 "--draft-id", "missing"])
            self.assertEqual(code, 2)
            self.assertIn("error:", err)

    def test_status_is_honest_about_mock(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _ = self.run_cli(
                ["--state", str(Path(tmp) / "s.json"), "status"])
            self.assertEqual(code, 0)
            status = json.loads(out)
            self.assertEqual(status["config"]["provider"], "mock")
            self.assertTrue(
                status["connector"]["official_api_required_for_real_use"])


if __name__ == "__main__":
    unittest.main()
