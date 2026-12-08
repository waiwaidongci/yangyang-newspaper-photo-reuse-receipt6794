"""Scheduled edition rotation and number-based dossier verification.

Covers the operational story: the archive pre-enters a retraction with a future
effective clock slice; the counter holds a pending dossier before that slice;
the handoff lands afterwards. At the effective slice the old source is gone,
the same question is answered from the new edition and old proofs are not
carried forward; unsigned copies receive a system re-preparation decision;
already issued dossiers stay verifiable by number and retries sign once.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from service.application import Application
from service.domain import releases
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.errors import ServiceError
from service.scenario import load_steps, play
from tests import FIXTURE_DIRECTORY
from tests.test_cycle import EvidenceCase

QUERY = {
    "words": "旧码头 周年",
    "negative": "N48-12",
    "journal": "river-post",
    "edition": "anniversary-65",
    "page": 5,
    "placement": {"left": 120, "top": 80, "width": 100, "height": 80},
    "print_day": 30,
}

CONTAINED_BOX = {"left": 120, "top": 80, "width": 100, "height": 80}
LICENSE_BOX = {"left": 100, "top": 50, "width": 180, "height": 150}
CREDIT = "《河埠报》旧照库 / 郑禾"


def rights_row(document, kind, negative="N48-12", *, quotation=None, heading=None, credit=CREDIT):
    return {
        "operation": "upsert",
        "scope": "published",
        "starts": 10,
        "until": 100,
        "document": document,
        "record": {
            "heading": heading or f"{document} 授权材料",
            "quotation": quotation or f"{negative} 的再刊授权与署名确认。",
            "negative": negative,
            "journal": "river-post",
            "edition": "anniversary-65",
            "pages": [4, 8],
            "placement": dict(LICENSE_BOX),
            "print_days": [25, 35],
            "kind": kind,
            "credit": credit,
        },
    }


class RotationScenarioTests(EvidenceCase):
    def schedule_retraction(self, edition="retraction-edition", effective=20, generation=1):
        revised = self.sample["revised"]
        staged = self.action("stage", revised | {"edition": edition})
        self.assertEqual(staged["accepted"], 1, staged)
        return self.call("schedule-photo-rights-edition", {
            "shelf": self.sample["request"]["shelf"],
            "edition": edition,
            "expected_generation": generation,
            "effective_clock": effective,
        })

    def advance(self, expected, clock):
        return self.call("advance-evidence-clock", {
            "shelf": self.sample["request"]["shelf"], "expected": expected, "clock": clock})

    def open_rotation_file(self, name="rotation-counter-1", actor="lead-reader"):
        return self.call("open-photo-placement-file",
                         self.sample["request"] | {"file": name, "actor": actor})

    def test_rotation_fixture_plays_all_twenty_steps(self):
        result = play(self.app, load_steps(FIXTURE_DIRECTORY / "rotation.json"))
        self.assertEqual(result["passed"], 20)
        self.assertEqual(result["steps"][17]["result"]["error"]["code"], "copy_stale")
        verify = result["steps"][18]["result"]
        self.assertTrue(verify["verified"])
        self.assertEqual(verify["issued_edition"], "morning-edition")
        self.assertEqual(verify["current_edition"], "retraction-edition")
        self.assertTrue(verify["rotated"])
        self.assertEqual(result["steps"][19]["result"]["error"]["code"], "copy_stale")

    def test_cli_runs_rotation_fixture_against_fresh_database(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / "rotation-cli.sqlite3"
            completed = subprocess.run(
                [sys.executable, "-m", "service", "--db", str(db), "demo",
                 "--scenario", str(FIXTURE_DIRECTORY / "rotation.json")],
                check=False, capture_output=True, text=True,
                cwd=str(Path(__file__).resolve().parents[1]),
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertEqual(payload["passed"], 20)

    def test_schedule_is_invisible_before_effect_and_activates_at_slice(self):
        self.seed()
        before = self.find()
        self.assertEqual(before["edition"], "morning-edition")
        self.assertEqual(before["decision"]["state"], "placement_reusable")
        old_proof = before["proof"]

        scheduled = self.schedule_retraction()
        self.assertEqual(scheduled["status"], "scheduled")
        self.assertEqual(scheduled["effective_clock"], 20)
        self.assertEqual(scheduled["generation"], 1)
        # Staging/scheduling a future edition does not move the live pointer.
        self.assertEqual(self.find()["proof"], old_proof)
        listing = self.call("list-scheduled-photo-rights-editions",
                            {"shelf": "reading-room", "status": "scheduled"})
        self.assertEqual([row["edition"] for row in listing["schedules"]], ["retraction-edition"])

        moved = self.advance(10, 15)
        self.assertTrue(moved["changed"])
        self.assertEqual(moved["rotations"], [])
        self.assertEqual(self.find()["edition"], "morning-edition")
        self.assertEqual(self.find()["proof"], old_proof)

        cut = self.advance(15, 20)
        self.assertEqual(cut["rotations"], [{
            "edition": "retraction-edition", "effective_clock": 20, "activated_clock": 20,
            "status": "activated", "generation": 2, "changed": True,
        }])
        with self.app.storage.connection() as conn:
            shelf = conn.execute("SELECT active,generation,clock FROM live_shelf WHERE id='reading-room'").fetchone()
            schedule = conn.execute(
                "SELECT status,activated_clock FROM scheduled_editions WHERE edition='retraction-edition'").fetchone()
        self.assertEqual(tuple(shelf), ("retraction-edition", 2, 20))
        self.assertEqual(tuple(schedule), ("activated", 20))

        after = self.find()
        self.assertEqual(after["edition"], "retraction-edition")
        self.assertEqual(after["generation"], 2)
        self.assertEqual(after["decision"]["state"], "placement_withdrawn")
        self.assertFalse(after["decision"]["issuable"])
        self.assertNotEqual(after["proof"], old_proof)

    def test_pending_copy_for_withdrawn_photo_is_blocked_and_never_issued(self):
        self.seed()
        opened = self.open_rotation_file()
        old_proof = opened["proof"]
        prepared = self.call("prepare-evidence-copy",
                             {"file": "rotation-counter-1", "actor": "lead-reader",
                              "copy": "pending-retraction", "turn": 1})
        self.assertEqual(prepared["status"], "pending")
        self.schedule_retraction()

        cut = self.advance(10, 20)
        blocked = cut["copy_reconciliation"]["blocked"]
        self.assertEqual([item["copy"] for item in blocked], ["pending-retraction"])
        verdict = blocked[0]
        self.assertFalse(verdict["reprepare"])
        self.assertEqual(verdict["reason"], "placement_withdrawn")
        self.assertEqual(verdict["edition"], "retraction-edition")

        report = self.call("reconcile-evidence-copies", {"shelf": "reading-room"})
        self.assertEqual([item["copy"] for item in report["blocked"]], ["pending-retraction"])

        with self.assertRaises(ServiceError) as caught:
            self.call("issue-evidence-copy",
                      {"file": "rotation-counter-1", "actor": "lead-reader", "copy": "pending-retraction"})
        self.assertEqual((caught.exception.status, caught.exception.code), (410, "copy_stale"))
        self.assertFalse(caught.exception.details["reprepare"])
        self.assertEqual(caught.exception.details["reason"], "placement_withdrawn")

        with self.app.storage.connection() as conn:
            row = conn.execute("SELECT status,issuance,reconcile_state,reconcile_reason FROM evidence_copies "
                               "WHERE id='pending-retraction'").fetchone()
            history = conn.execute("SELECT verdict,reason FROM copy_reconciliations "
                                    "WHERE copy='pending-retraction' ORDER BY id").fetchall()
        self.assertEqual(row["status"], "pending")
        self.assertIsNone(row["issuance"])
        self.assertEqual(row["reconcile_state"], "blocked")
        self.assertEqual(row["reconcile_reason"], "placement_withdrawn")
        self.assertTrue(any(item["verdict"] == "blocked" for item in history))
        # The old proof was never carried forward onto the unsigned dossier.
        self.assertEqual(old_proof, opened["proof"])

    def test_issued_copy_verified_by_number_after_rotation_and_keyed_retry_signs_once(self):
        self.seed()
        self.open_rotation_file()
        body = {"file": "rotation-counter-1", "actor": "lead-reader", "copy": "issued-before-effect"}
        self.call("prepare-evidence-copy", body | {"turn": 1})
        first, replayed = self.app.dispatch("issue-evidence-copy", body, "issue-retry-key")
        self.assertFalse(replayed)
        self.assertEqual(first["status"], "issued")
        self.assertEqual(first["edition"], "morning-edition")
        receipt = first["receipt"]

        # A plain retry while the old edition is still live returns the same receipt.
        keyless = self.call("issue-evidence-copy", body)
        self.assertEqual(keyless["receipt"], receipt)

        self.schedule_retraction()
        self.advance(10, 20)

        verified = self.call("verify-evidence-copy", body)
        self.assertEqual(verified["status"], "issued")
        self.assertTrue(verified["verified"])
        self.assertTrue(verified["valid"])
        self.assertEqual(verified["receipt"], receipt)
        self.assertEqual(verified["issued_edition"], "morning-edition")
        self.assertEqual(verified["issued_generation"], 1)
        self.assertTrue(verified["rotated"])
        self.assertEqual(verified["current_edition"], "retraction-edition")
        self.assertEqual(verified["current_generation"], 2)
        self.assertEqual(verified["attestation"]["decision"]["state"], "placement_reusable")
        self.assertTrue(verified["attestation"]["citations"])
        self.assertFalse(verified["current"]["proof_matches"])

        # Transport retry with the same Idempotency-Key replays the original
        # signing response even though the edition has since rotated.
        retried, replayed = self.app.dispatch("issue-evidence-copy", body, "issue-retry-key")
        self.assertTrue(replayed)
        self.assertEqual(retried, first)

        with self.app.storage.connection() as conn:
            copies = conn.execute("SELECT COUNT(*) FROM evidence_copies WHERE id='issued-before-effect'").fetchone()[0]
            issues = conn.execute("SELECT COUNT(*) FROM service_audit WHERE action='issue-evidence-copy'").fetchone()[0]
            receipts = conn.execute("SELECT COUNT(*) FROM service_receipt WHERE request_id='issue-retry-key'").fetchone()[0]
        self.assertEqual(copies, 1)
        self.assertEqual(receipts, 1)
        # One keyed signing plus one keyless domain retry; the keyed replay adds no audit.
        self.assertEqual(issues, 2)

        # The attestation survives a process restart.
        self.reopen()
        reopened = self.call("verify-evidence-copy", body)
        self.assertTrue(reopened["verified"])
        self.assertEqual(reopened["receipt"], receipt)
        self.assertEqual(reopened["issued_edition"], "morning-edition")

    def _correction_shelf(self, shelf, actor, negative, *, change_quotation=False):
        self.call("open-evidence-shelf", {"shelf": shelf, "clock": 10})
        self.call("register-audience", {
            "shelf": shelf, "actor": actor, "expected_epoch": 0, "expires": 80,
            "role": "editor", "channels": ["regional-print"], "scopes": ["published"]})
        self.call("stage-photo-rights-edition", {
            "shelf": shelf, "edition": "morning", "expected_generation": 0,
            "rows": [rights_row("license-doc", "license", negative),
                     rights_row("credit-doc", "credit", negative)]})
        self.call("publish-photo-rights-edition",
                  {"shelf": shelf, "edition": "morning", "expected_generation": 0})
        query = QUERY | {"negative": negative, "words": f"旧码头 {negative}"}
        answer = self.call("check-photo-reuse-placement",
                           {"shelf": shelf, "actor": actor, "channel": "regional-print", "query": query})
        self.assertTrue(answer["decision"]["issuable"], answer["decision"])
        self.call("open-photo-placement-file",
                  {"shelf": shelf, "actor": actor, "channel": "regional-print",
                   "file": f"file-{shelf}", "query": query})
        self.call("prepare-evidence-copy",
                  {"file": f"file-{shelf}", "actor": actor, "copy": f"pending-{shelf}", "turn": 1})
        new_quotation = "更正后的授权原文：裁切范围与署名不变，许可按新版次继承。" if change_quotation else None
        self.call("stage-photo-rights-edition", {
            "shelf": shelf, "edition": "correction", "expected_generation": 1,
            "rows": [rights_row("license-doc", "license", negative, quotation=new_quotation,
                                heading="N77 授权札记（换版更正）")]})
        self.call("schedule-photo-rights-edition", {
            "shelf": shelf, "edition": "correction", "expected_generation": 1, "effective_clock": 20})
        return query

    def test_system_reprepares_still_deliverable_pending_copy_then_issue_succeeds(self):
        self._correction_shelf("room-77", "editor-77", "N77-01")
        cut = self.call("advance-evidence-clock",
                        {"shelf": "room-77", "expected": 10, "clock": 20})
        reprepared = cut["copy_reconciliation"]["reprepared"]
        self.assertEqual([item["copy"] for item in reprepared], ["pending-room-77"])
        self.assertTrue(reprepared[0]["reprepare"])
        self.assertEqual(reprepared[0]["reason"], "placement_reusable")

        issued = self.call("issue-evidence-copy",
                           {"file": "file-room-77", "actor": "editor-77", "copy": "pending-room-77"})
        self.assertEqual(issued["status"], "issued")
        self.assertEqual(issued["edition"], "correction")
        verified = self.call("verify-evidence-copy",
                             {"file": "file-room-77", "actor": "editor-77", "copy": "pending-room-77"})
        self.assertTrue(verified["verified"])
        self.assertEqual(verified["issued_edition"], "correction")
        self.assertFalse(verified["rotated"])

    def test_issue_path_can_reprepare_when_reconciliation_has_not_run(self):
        self._correction_shelf("room-88", "editor-88", "N88-02", change_quotation=True)
        # Move the clock and activate the schedule through the storage layer
        # without invoking the desk reconciliation hook.
        self.call("advance-evidence-clock", {"shelf": "room-88", "expected": 10, "clock": 15})
        with self.app.storage.connection() as conn:
            with self.app.storage.transaction(conn):
                conn.execute("UPDATE live_shelf SET clock=20 WHERE id='room-88'")
                shelf = releases.head(conn, "room-88")
                rotations = releases.activate_due(conn, shelf)
        self.assertEqual(rotations[0]["status"], "activated")
        with self.app.storage.connection() as conn:
            state = conn.execute("SELECT reconcile_state FROM evidence_copies WHERE id='pending-room-88'").fetchone()
        self.assertEqual(state[0], "awaiting")

        issued = self.call("issue-evidence-copy",
                           {"file": "file-room-88", "actor": "editor-88", "copy": "pending-room-88"})
        self.assertEqual(issued["status"], "issued")
        self.assertEqual(issued["edition"], "correction")
        with self.app.storage.connection() as conn:
            row = conn.execute("SELECT status,reconcile_state,reprepare_count FROM evidence_copies "
                               "WHERE id='pending-room-88'").fetchone()
        self.assertEqual(tuple(row), ("issued", "issued", 1))

    def test_tick_action_activates_due_schedules_without_clock_move(self):
        self._correction_shelf("room-99", "editor-99", "N99-03")
        early = self.call("rotate-scheduled-editions", {"shelf": "room-99"})
        self.assertEqual(early["activated"], [])
        self.assertEqual(early["clock"], 10)
        self.call("advance-evidence-clock", {"shelf": "room-99", "expected": 10, "clock": 20})
        tick = self.call("rotate-scheduled-editions", {"shelf": "room-99"})
        self.assertEqual(tick["activated"], [])  # already activated by the clock advance
        self.assertEqual(tick["clock"], 20)
        listing = self.call("list-scheduled-editions", {"shelf": "room-99"})
        self.assertEqual(listing["schedules"][0]["status"], "activated")

    def test_schedule_lifecycle_conflicts_and_alias_publish(self):
        self.seed()
        # Unknown draft.
        with self.assertRaises(ServiceError) as caught:
            self.call("schedule-photo-rights-edition",
                      {"shelf": "reading-room", "edition": "ghost", "expected_generation": 1,
                       "effective_clock": 20})
        self.assertEqual(caught.exception.code, "draft_unknown")
        # Stale generation.
        self.action("stage", self.sample["revised"] | {"edition": "late-edition"})
        with self.assertRaises(ServiceError) as caught:
            self.call("schedule-photo-rights-edition",
                      {"shelf": "reading-room", "edition": "late-edition", "expected_generation": 0,
                       "effective_clock": 20})
        self.assertEqual(caught.exception.code, "draft_stale")
        # Effective slice must be in the future relative to the clock.
        with self.assertRaises(ServiceError) as caught:
            self.call("schedule-photo-rights-edition",
                      {"shelf": "reading-room", "edition": "late-edition", "expected_generation": 1,
                       "effective_clock": 10})
        self.assertEqual((caught.exception.status, caught.exception.code), (422, "invalid_action_input"))
        # Register, replay, then conflict on a different slice.
        body = {"shelf": "reading-room", "edition": "late-edition", "expected_generation": 1,
                "effective_clock": 20}
        first = self.call("schedule-photo-rights-edition", body)
        self.assertFalse(first["replayed"])
        again = self.call("schedule-photo-rights-edition", body)
        self.assertTrue(again["replayed"])
        with self.assertRaises(ServiceError) as caught:
            self.call("schedule-photo-rights-edition", body | {"effective_clock": 21})
        self.assertEqual(caught.exception.code, "schedule_conflict")
        # Cancel is reversible by re-scheduling at a new slice.
        cancelled = self.call("cancel-scheduled-photo-rights-edition",
                              {"shelf": "reading-room", "edition": "late-edition"})
        self.assertTrue(cancelled["changed"])
        self.assertFalse(self.call("cancel-scheduled-photo-rights-edition",
                                   {"shelf": "reading-room", "edition": "late-edition"})["changed"])
        rescheduled = self.call("schedule-photo-rights-edition", body | {"effective_clock": 25})
        self.assertEqual(rescheduled["status"], "scheduled")
        self.assertEqual(rescheduled["effective_clock"], 25)
        # Scheduling an activated edition is rejected.
        self.advance(10, 25)
        with self.assertRaises(ServiceError) as caught:
            self.call("cancel-scheduled-photo-rights-edition",
                      {"shelf": "reading-room", "edition": "late-edition"})
        self.assertEqual(caught.exception.code, "schedule_activated")

    def test_publish_with_effective_clock_alias_schedules_fresh_draft(self):
        self.seed()
        self.action("stage", self.sample["revised"] | {"edition": "alias-edition"})
        result = self.call("publish-photo-rights-edition",
                          {"shelf": "reading-room", "edition": "alias-edition",
                           "expected_generation": 1, "effective_clock": 22})
        self.assertEqual(result["status"], "scheduled")
        self.assertEqual(result["effective_clock"], 22)
        self.assertEqual(result["generation"], 1)
        self.advance(10, 22)
        self.assertEqual(self.find()["edition"], "alias-edition")
        self.assertEqual(self.find()["decision"]["state"], "placement_withdrawn")

    def test_new_actions_are_registered_and_issue_is_replayable(self):
        for name in ("schedule-photo-rights-edition", "cancel-scheduled-photo-rights-edition",
                    "list-scheduled-photo-rights-editions", "rotate-scheduled-editions",
                    "verify-evidence-copy", "reconcile-evidence-copies"):
            self.assertIn(name, ACTIONS)
        self.assertIn("issue-evidence-copy", REPLAY_ACTIONS)


class RotationCliHelpTests(unittest.TestCase):
    def test_help_lists_rotation_actions(self):
        completed = subprocess.run(
            [sys.executable, "-m", "service", "--help"],
            check=True, capture_output=True, text=True,
            cwd=str(Path(__file__).resolve().parents[1]),
        )
        for name in ("schedule-photo-rights-edition", "rotate-scheduled-editions",
                     "verify-evidence-copy", "reconcile-evidence-copies"):
            self.assertIn(name, completed.stdout)


class RotationPersistenceTests(unittest.TestCase):
    def test_schedule_and_reconciliation_survive_reopen(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / "rot.sqlite3"
            app = Application(db, configure, ACTIONS, REPLAY_ACTIONS)
            play(app, load_steps(FIXTURE_DIRECTORY / "rotation.json"))
            reopened = Application(db, configure, ACTIONS, REPLAY_ACTIONS)
            listing = reopened.dispatch("list-scheduled-editions", {"shelf": "rotation-room"})[0]
            statuses = {row["edition"]: row["status"] for row in listing["schedules"]}
            self.assertEqual(statuses["retraction-edition"], "activated")
            verified = reopened.dispatch("verify-evidence-copy", {
                "file": "rotation-counter-1", "actor": "counter-editor",
                "copy": "issued-before-effect"})[0]
            self.assertTrue(verified["verified"])
            report = reopened.dispatch("reconcile-evidence-copies",
                                       {"shelf": "rotation-room"})[0]
            self.assertEqual([item["copy"] for item in report["blocked"]], ["pending-retraction"])
