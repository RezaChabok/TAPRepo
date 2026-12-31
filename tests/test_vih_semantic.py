import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations/mcp-server"))
from vih_semantic import _has_semantic_evidence


class SemanticEvidenceTests(unittest.TestCase):
    def test_partial_match_does_not_corroborate_four_keyword_query(self):
        terms = {"garden", "pruning", "lemon", "winter"}
        self.assertFalse(_has_semantic_evidence(
            0.63, clear_leader=False, query_terms=terms, passage="Lemon in a garden."
        ))
        self.assertTrue(_has_semantic_evidence(
            0.63, clear_leader=False, query_terms=terms, passage="Pruning a lemon in winter."
        ))

    def test_weak_semantic_match_requires_clear_lead_and_minimum_score(self):
        args = {"query_terms": {"garden", "winter"}, "passage": "درخت لیمو"}
        self.assertFalse(_has_semantic_evidence(0.45, clear_leader=False, **args))
        self.assertFalse(_has_semantic_evidence(0.41, clear_leader=True, **args))
        self.assertTrue(_has_semantic_evidence(0.45, clear_leader=True, **args))
        self.assertTrue(_has_semantic_evidence(0.65, clear_leader=False, **args))

    def test_term_corroboration_normalizes_persian_text(self):
        self.assertTrue(_has_semantic_evidence(
            0.49, clear_leader=False, query_terms={"کاربر", "ایمیل"},
            passage="تغییر ايميل كاربر"
        ))
