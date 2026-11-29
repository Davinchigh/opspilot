"""Tests for the v2 inbox API. They need the packages in requirements-v2-dev.txt.

Kept out of tests/ so the version 1 tests still run with nothing installed.
"""
import csv
import io
import json
import os
import re
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    if os.environ.get("CI"):
        raise  # on CI a missing package is a failure, not a skip
    raise unittest.SkipTest("FastAPI is not installed: pip install -r requirements-v2-dev.txt")

from opspilot import guardrails
from opspilot.config import Settings
from opspilot.v2 import seed
from opspilot.v2.__main__ import main as cli
from opspilot.v2.app import MAX_BODY, create_app
from opspilot.v2.service import InboxService

ORDER = "I would like to order 2 cakes for Saturday, delivery to Osu."
RISKY = "My cake arrived smashed and I want a refund."
JSON = {"Content-Type": "application/json"}
MINE, THEIRS = {"X-Workspace": "a" * 32}, {"X-Workspace": "b" * 32}
ANCHOR = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = Settings(db_path=str(Path(self.tmp.name) / "v1.db"))

    def start(self, settings=None, seeded=False):
        settings = settings or self.settings
        self.service = InboxService(settings, db_path=str(Path(self.tmp.name) / "inbox.db"))
        if seeded:
            self.service.seed("local", ANCHOR)
        self.client = TestClient(create_app(settings, self.service), base_url="http://localhost")
        return self.client

    def post(self, path, body, headers=None):
        return self.client.post(path, content=json.dumps(body), headers={**JSON, **(headers or {})})

    def new_thread(self, message=ORDER, headers=None, **extra):
        response = self.post("/api/messages", {"body": message, "customer_name": "Ama", **extra}, headers)
        self.assertIn(response.status_code, (200, 201), response.text)
        return response.json()["thread"]

    def decide(self, detail, headers=None, **body):
        thread = detail["thread"]["id"]
        return self.post(f"/api/threads/{thread}/decision",
                         {"run_id": detail["latest_run"]["id"], "reviewer": "Manager", **body}, headers)


class PortedFromV1(Base):
    def test_full_flow(self):
        self.start()
        detail = self.new_thread()
        self.assertEqual(detail["thread"]["status"], "needs_reply")
        self.assertEqual(self.decide(detail, action="approve", reviewer="").status_code, 400)
        approved = self.decide(detail, action="approve")
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertIn("nothing was sent", approved.json()["delivery"])
        self.assertEqual(approved.json()["thread"]["thread"]["status"], "replied")
        self.assertEqual(self.decide(detail, action="approve").status_code, 409)
        listed = self.client.get("/api/threads", params={"status": "replied"}).json()
        self.assertEqual(listed["total"], 1)
        self.assertEqual(self.client.get("/api/threads/999").status_code, 404)
        self.assertEqual(self.client.get("/api/threads/999").json(), {"error": "No thread 999"})
        actions = [e["action"] for e in self.client.get("/api/audit").json()]
        self.assertEqual(actions, ["decision_approve", "run_created", "message_received"])

    def test_rejects_bad_input_and_foreign_hosts(self):
        self.start()
        self.assertEqual(self.post("/api/messages", {"body": "  "}).status_code, 400)
        self.assertEqual(self.post("/api/messages", {"body": "hi", "surprise": 1}).status_code, 400)
        plain = self.client.post("/api/messages", content=json.dumps({"body": "hi"}),
                                 headers={"Content-Type": "text/plain"})
        self.assertEqual(plain.status_code, 400)
        self.assertIn("error", plain.json())
        self.assertEqual(self.client.get("/api/threads", headers={"Host": "evil.example"}).status_code, 401)

    def test_token_is_required_when_set(self):
        self.start(replace(self.settings, token="test-token"))
        self.assertEqual(self.client.get("/api/threads").status_code, 401)
        self.assertEqual(self.client.get("/api/threads", headers={"Authorization": "Bearer nope"}).status_code, 401)
        ok = self.client.get("/api/threads", headers={"Authorization": "Bearer test-token"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.client.get("/health").status_code, 200)

    def test_public_bind_needs_token(self):
        with mock.patch("opspilot.v2.__main__.Settings.from_env", return_value=self.settings):
            self.assertEqual(cli(["serve", "--host", "0.0.0.0"]), 2)

    def test_audit_export_neutralises_formulas(self):
        self.start()
        detail = self.new_thread(customer_name="=HYPERLINK(1)")
        self.assertEqual(self.decide(detail, action="reject", reviewer="@SUM(1)").status_code, 200)
        response = self.client.get("/api/audit.csv")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/csv"))
        rows = list(csv.reader(io.StringIO(response.text)))
        cells = [cell for row in rows[1:] for cell in row]
        self.assertIn("'=HYPERLINK(1)", cells)
        self.assertIn("'@SUM(1)", cells)
        self.assertFalse([c for c in cells if c[:1] in "=+-@"])

    def test_demo_keeps_visitors_apart_and_limits_them(self):
        # Writes and workspace creation both count towards the per-address rate limit.
        self.start(replace(self.settings, demo=True, max_tickets=2, rate_per_minute=7))
        self.service.store.clock = lambda: 1_800_000_000.0  # one fixed rate-limit minute
        self.assertEqual(self.client.get("/api/threads").status_code, 400)  # no workspace header
        mine = self.new_thread(headers=MINE)  # 1 (create workspace) and 2 (write)
        theirs = self.client.get("/api/threads", headers=THEIRS).json()  # 3: their own seeded copy
        self.assertEqual(theirs["total"], 40)
        self.assertNotIn(mine["thread"]["id"], [t["id"] for t in theirs["threads"]])
        self.assertEqual(self.new_thread(headers=MINE)["thread"]["status"], "needs_reply")  # 4
        full = self.post("/api/messages", {"body": ORDER}, MINE)  # 5: over the 2-message cap
        self.assertEqual(full.status_code, 409)
        self.assertEqual(self.post("/api/reset", {}, MINE).status_code, 200)  # 6
        self.assertEqual(self.client.get("/api/threads", headers=MINE).json()["total"], 40)  # 7: reseeded
        self.assertEqual(self.post("/api/messages", {"body": ORDER}, MINE).status_code, 429)


class Isolation(Base):
    def test_one_workspace_cannot_reach_another(self):
        self.start(replace(self.settings, demo=True))
        detail = self.new_thread("A secret note about Kwesi's cake", headers=MINE)
        thread = detail["thread"]["id"]
        self.assertEqual(self.client.get(f"/api/threads/{thread}", headers=THEIRS).status_code, 404)
        self.assertEqual(self.post(f"/api/threads/{thread}/messages", {"body": "hi"}, THEIRS).status_code, 404)
        self.assertEqual(self.decide(detail, THEIRS, action="reject").status_code, 404)
        self.assertEqual(self.post("/api/messages", {"body": "hi", "customer_id": detail["customer"]["id"]},
                                   THEIRS).status_code, 404)
        listed = self.client.get("/api/threads", params={"q": "secret"}, headers=THEIRS).json()
        self.assertEqual(listed["total"], 0)
        audit = self.client.get("/api/audit", params={"limit": 1000}, headers=THEIRS).json()
        self.assertNotIn(thread, [e["thread_id"] for e in audit])
        self.assertNotIn("Kwesi", self.client.get("/api/audit.csv", headers=THEIRS).text)
        # The owner still sees and can act on it.
        self.assertEqual(self.client.get(f"/api/threads/{thread}", headers=MINE).status_code, 200)
        self.assertEqual(self.decide(detail, MINE, action="reject").status_code, 200)

    def test_same_external_id_in_two_workspaces_is_two_messages(self):
        self.start(replace(self.settings, demo=True))
        a = self.new_thread(headers=MINE, external_id="wa-1")
        b = self.new_thread(headers=THEIRS, external_id="wa-1")
        self.assertNotEqual(a["thread"]["id"], b["thread"]["id"])


class Idempotency(Base):
    def test_repeated_external_id_returns_the_first_message_and_runs_nothing(self):
        self.start()
        first = self.post("/api/messages", {"body": ORDER, "external_id": "wa-42", "channel": "whatsapp"})
        self.assertEqual(first.status_code, 201)
        events = len(self.client.get("/api/audit").json())
        again = self.post("/api/messages", {"body": "different text", "external_id": "wa-42"})
        self.assertEqual(again.status_code, 200)
        self.assertTrue(again.json()["duplicate"])
        self.assertEqual(again.json()["thread"], first.json()["thread"])
        self.assertEqual(len(self.client.get("/api/audit").json()), events)
        thread = first.json()["thread"]["thread"]["id"]
        follow = self.post(f"/api/threads/{thread}/messages", {"body": "Also a cake", "external_id": "wa-43"})
        self.assertEqual(follow.status_code, 201)
        event = self.client.get("/api/audit").json()[1]
        self.assertEqual((event["action"], event["detail"]["channel"]), ("message_received", "whatsapp"))
        repeat = self.post(f"/api/threads/{thread}/messages", {"body": "Also a cake", "external_id": "wa-43"})
        self.assertEqual(repeat.status_code, 200)
        self.assertEqual(len(repeat.json()["thread"]["messages"]), 2)
        self.assertEqual(self.client.get("/api/threads").json()["total"], 1)

    def test_concurrent_duplicate_is_caught_by_the_database(self):
        self.start()
        record = self.service.run(ORDER)
        store = self.service.store
        args = dict(body=ORDER, channel="web", run=record, due_at="2026-11-20T12:00:00+00:00",
                    external_id="wa-7", customer_name="Ama")
        ids, created = store.add_inbound("local", **args)
        again, created_again = store.add_inbound("local", **args)
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(again["message_id"], ids["message_id"])


class ThreadDetail(Base):
    def test_thread_returns_messages_history_orders_and_latest_run(self):
        self.start(seeded=True)
        listed = self.client.get("/api/threads", params={"limit": 200}).json()["threads"]
        counts = {}
        for t in listed:
            counts[t["customer"]["id"]] = counts.get(t["customer"]["id"], 0) + 1
        repeat = next(t for t in listed if counts[t["customer"]["id"]] > 1)
        detail = self.client.get(f"/api/threads/{repeat['id']}").json()
        self.assertGreaterEqual(len(detail["messages"]), 3)
        self.assertTrue(detail["history"])
        self.assertTrue(all(h["id"] != repeat["id"] for h in detail["history"]))
        self.assertTrue(detail["orders"])
        self.assertTrue(all(o["customer_id"] == detail["customer"]["id"] for o in detail["orders"]))
        run = detail["latest_run"]
        self.assertEqual(run["engine"], "offline")
        self.assertTrue(run["prompt_version"].startswith("p-"))
        self.assertTrue(run["knowledge_version"].startswith("k-"))
        self.assertTrue(run["draft"])
        self.assertIsInstance(run["passages"], list)
        self.assertIn("intent", run["triage"])

    def test_filters_and_open_threads_sorted_by_due_time(self):
        self.start(seeded=True)
        opened = self.client.get("/api/threads", params={"status": "open", "limit": 200}).json()["threads"]
        self.assertTrue(opened)
        self.assertEqual([t["due_at"] for t in opened], sorted(t["due_at"] for t in opened))
        handoff = self.client.get("/api/threads", params={"status": "handoff"}).json()["threads"]
        self.assertTrue(handoff and all(t["handoff_reasons"] for t in handoff))
        whatsapp = self.client.get("/api/threads", params={"channel": "whatsapp", "limit": 200}).json()
        self.assertTrue(all(t["channel"] == "whatsapp" for t in whatsapp["threads"]))
        self.assertEqual(self.client.get("/api/threads", params={"status": "bogus"}).status_code, 400)
        self.assertEqual(self.client.get("/api/threads", params={"limit": 0}).status_code, 400)


class Decisions(Base):
    def test_handoff_approval_needs_explicit_acknowledgement(self):
        self.start()
        detail = self.new_thread(RISKY)
        self.assertEqual(detail["thread"]["status"], "handoff")
        self.assertIn("complaint", detail["latest_run"]["handoff_reasons"])
        refused = self.decide(detail, action="approve")
        self.assertEqual(refused.status_code, 400)
        self.assertIn("complaint", refused.json()["error"])
        self.assertEqual(self.decide(detail, action="approve", acknowledged="true").status_code, 400)
        self.assertEqual(self.decide(detail, action="approve", acknowledged=1).status_code, 400)
        self.assertEqual(self.decide(detail, action="edit", final_text="Sorry!").status_code, 400)
        done = self.decide(detail, action="approve", acknowledged=True)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertTrue(done.json()["decision"]["acknowledged"])
        event = self.client.get("/api/audit").json()[0]
        self.assertEqual(event["action"], "decision_approve")
        self.assertTrue(event["detail"]["acknowledged"])

    def test_rejecting_a_handoff_needs_no_acknowledgement_and_sends_nothing(self):
        self.start()
        detail = self.new_thread(RISKY)
        done = self.decide(detail, action="reject", reason="Called the customer")
        self.assertEqual(done.status_code, 200)
        self.assertEqual(done.json()["thread"]["thread"]["status"], "rejected")
        self.assertEqual([m["direction"] for m in done.json()["thread"]["messages"]], ["in"])

    def test_edit_records_final_text_and_word_distance(self):
        self.start()
        detail = self.new_thread()
        self.assertEqual(self.decide(detail, action="edit").status_code, 400)  # no text
        same = self.decide(detail, action="edit", final_text=detail["latest_run"]["draft"])
        self.assertEqual(same.status_code, 400)
        final = detail["latest_run"]["draft"] + " See you soon."
        done = self.decide(detail, action="edit", final_text=final).json()
        self.assertEqual(done["decision"]["edit_distance"], 3)
        self.assertEqual(done["thread"]["messages"][-1], {**done["thread"]["messages"][-1],
                                                          "direction": "out", "body": final})
        self.assertEqual(done["thread"]["latest_run"]["decision"]["action"], "edit")

    def test_a_newer_message_makes_the_old_draft_stale(self):
        self.start()
        old = self.new_thread()
        newer = self.post(f"/api/threads/{old['thread']['id']}/messages", {"body": "Make it 3 cakes"}).json()
        self.assertEqual(self.decide(old, action="approve").status_code, 409)
        self.assertEqual(self.decide(newer["thread"], action="approve", acknowledged=True).status_code, 200)


class Protections(Base):
    def test_body_size_limit(self):
        self.start()
        response = self.post("/api/messages", {"body": "x" * (MAX_BODY + 10)})
        self.assertEqual(response.status_code, 413)
        self.assertIn("error", response.json())

    def test_long_message_is_refused(self):
        self.start()
        self.assertEqual(self.post("/api/messages", {"body": "x" * 4001}).status_code, 400)

    def test_demo_purge_deletes_old_workspaces_and_reseeds_on_return(self):
        self.start(replace(self.settings, demo=True, ttl_hours=24))
        self.service.purge_every = 0  # purge on every request, for the test
        first = self.client.get("/api/threads", headers=MINE).json()["threads"][0]["id"]
        with self.service.store._db() as db:
            db.execute("UPDATE workspaces SET created_at=?", ("2020-01-01T00:00:00+00:00",))
        again = self.client.get("/api/threads", headers=MINE).json()
        self.assertEqual(again["total"], 40)
        self.assertNotIn(first, [t["id"] for t in again["threads"]])
        self.assertEqual(self.client.get(f"/api/threads/{first}", headers=MINE).status_code, 404)

    def test_local_reset_is_refused(self):
        self.start()
        self.assertEqual(self.post("/api/reset", {}).status_code, 400)


class SeedData(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = Settings(db_path=str(Path(tmp.name) / "v1.db"))
        self.service = InboxService(settings, db_path=str(Path(tmp.name) / "inbox.db"))

    def build(self):
        bundle = seed.build(self.service.run, ANCHOR)
        for thread in bundle["threads"]:
            for message in thread["messages"]:
                if message.get("run"):
                    message["run"]["latency_ms"] = 0
        return bundle

    def test_deterministic_and_the_right_size(self):
        bundle = self.build()
        self.assertEqual(bundle, self.build())
        self.assertEqual(len(bundle["customers"]), 30)
        self.assertEqual(len(bundle["threads"]), 40)
        self.assertTrue(all(len(t["messages"]) >= 3 for t in bundle["threads"]))
        statuses = {t["status"] for t in bundle["threads"]}
        self.assertEqual(statuses, {"needs_reply", "handoff", "replied", "rejected"})

    def test_clearly_fictional(self):
        bundle = self.build()
        for customer in bundle["customers"]:
            self.assertTrue(customer["email"].endswith("@example.com"), customer["email"])
            self.assertTrue(customer["phone"].startswith("+233 00 "), customer["phone"])
        for thread in bundle["threads"]:
            for message in thread["messages"]:
                self.assertEqual(guardrails.mask_pii(message["body"]), message["body"])

    def test_orders_match_customers_and_menu_prices(self):
        bundle = self.build()
        by_reference = {o["reference"]: o for o in bundle["orders"]}
        for order in bundle["orders"]:
            self.assertEqual(order["total_ghs"],
                             sum(i["quantity"] * i["unit_price_ghs"] for i in order["items"]))
        for thread in bundle["threads"]:
            for message in thread["messages"]:
                for reference in re.findall(r"SC-\d+", message["body"]):
                    self.assertEqual(by_reference[reference]["customer"], thread["customer"])

    def test_referenced_orders_agree_with_the_message(self):
        bundle = self.build()
        by_reference = {o["reference"]: o for o in bundle["orders"]}
        checked = 0
        for thread in bundle["threads"]:
            text = thread["messages"][-1 if thread["status"] in ("needs_reply", "handoff") else -2]["body"]
            for reference in re.findall(r"SC-\d+", text):
                order = by_reference[reference]
                due = datetime.fromisoformat(order["due_at"])
                for day in re.findall(r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday", text):
                    self.assertEqual(day, due.strftime("%A"), text)
                if "cupcakes" in text:
                    self.assertIn("cupcakes", order["items"][0]["product"])
                if "cake was smashed" in text or "the cake for order" in text:
                    self.assertIn("celebration cake", order["items"][0]["product"])
                if "arrived" in text or "lovely" in text:
                    self.assertEqual(order["status"], "delivered")
                    self.assertLess(due, datetime.fromisoformat(thread["last_customer_message_at"]))
                checked += 1
        self.assertGreaterEqual(checked, 10)

    def test_seeding_twice_is_refused(self):
        self.assertTrue(self.service.seed("local", ANCHOR, only_if_new=True))
        self.assertFalse(self.service.seed("local", ANCHOR, only_if_new=True))


if __name__ == "__main__":
    unittest.main()
