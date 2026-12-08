"""Validate concrete source-backed decisions and case-specific degradation."""
from service.domain import decisions
from tests.test_cycle import EvidenceCase


class SharedDecisionTests(EvidenceCase):
    def test_validation_rejects_bad_fixture_document(self):
        with self.assertRaises(ValueError):
            decisions.validate(self.sample["initial"]["rows"][-1]["record"])

    def test_foreign_question_fields_are_rejected(self):
        with self.assertRaises(ValueError):
            decisions.query(self.sample["request"]["query"] | {"secret": "not-a-question"})

    def test_issued_quotes_are_exact_indexed_text(self):
        self.seed()
        result = self.find()
        originals = {entry["document"]: entry["record"] for entry in self.sample["initial"]["rows"]}
        self.assertEqual(result["decision"], self.sample["first"])
        self.assertTrue(result["citations"])
        for citation in result["citations"]:
            with self.subTest(document=citation["document"]):
                self.assertEqual(citation["quotation"], originals[citation["document"]]["quotation"])
                self.assertEqual(len(citation["reference"]), 64)
                self.assertEqual(citation["edition"], "morning-edition")

    def test_business_constraints_cannot_be_replaced_with_keywords(self):
        self.seed()
        value = self.find(words="unrelated lexical wording")
        self.assertEqual(value["decision"], self.sample["first"])
        self.action("stage", self.sample["revised"])
        self.publish(self.sample["revised"])
        current = self.find(words="unrelated lexical wording")
        self.assertEqual(current["decision"], self.sample["second"])

    def test_first_query_and_follow_up_differ_after_refinement(self):
        self.seed()
        request = self.sample["request"]
        result = self.call("compare-evidence-questions", request | {"against": request["query"] | self.sample["changes"]})
        self.assertNotEqual(result["first"], result["second"])


class PrintPlacementTests(EvidenceCase):
    def test_clip_review_is_limited_to_existing_license_geometry(self):
        self.seed()
        found = self.find(placement={"left": 80, "top": 40, "width": 60, "height": 60})
        self.assertEqual(found["decision"]["state"], "requested_layout_uncovered")
        self.assertEqual(found["decision"]["review_box"], {"left": 100, "top": 50, "width": 40, "height": 50})

    def test_issue_date_at_upper_bound_cannot_authorize(self):
        self.seed()
        self.assertTrue(self.find(print_day=34)["decision"]["issuable"])
        self.assertEqual(self.find(print_day=35)["decision"]["state"], "evidence_unavailable")

    def test_partially_crossing_withdrawal_blocks_full_photo(self):
        self.seed()
        self.amend("partial-withdraw", {"kind": "withdrawal", "placement": {"left": 105, "top": 100, "width": 20, "height": 20}})
        self.assertEqual(self.find()["decision"]["state"], "placement_withdrawn")

    def test_conflicting_credit_is_not_silently_merged(self):
        self.seed()
        self.amend("alternate-credit", {"credit": "档案室试署名"}, source_index=1)
        current = self.find()
        self.assertEqual(current["decision"]["state"], "credit_review_required")
        self.assertIn("alternate-credit", {row["document"] for row in current["citations"]})
