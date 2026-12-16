import unittest

from piggybank_nlu.view_rules import is_explicit_budget_lookup
from piggybank_nlu.view_router import ExplicitBudgetViewRouter


class FakeMessage:
    def __init__(self, text):
        self.data = {
            "text": text,
            "intent": {"name": "request_budget_view", "confidence": 0.5833384990692139},
            "intent_ranking": [{"name": "request_budget_view", "confidence": 0.5833384990692139}],
        }

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, add_to_output=False):
        self.data[key] = value


class BudgetViewRouterTests(unittest.TestCase):
    def test_explicit_views(self):
        for text in (
            "can you tell me my rent?",
            "Can you show me my income amount?",
            "show me my budge",
            "and now my split please",
            "what is my monthly income?",
            "what are my unexpected expenses?",
            "show rent",
            "please show me my whole budget!",
            "could you display my savings?",
            "can I see my entire budget?",
            "how much do i spend on groceries?",
            "inspect my expenses",
        ):
            with self.subTest(text=text):
                self.assertTrue(is_explicit_budget_lookup(text))

    def test_excludes_ambiguous_and_write_requests(self):
        for text in (
            "rent",
            "my rent",
            "savings 100",
            "yes",
            "tes",
            "nevermind",
            "can you update my rent to 350?",
            "add more for unexpected expenses",
            "prioritize savings and then unexpected expenses",
            "show my budget and change rent to 350",
            "can you tell me my rent and delete my budget?",
            "don't show my budget",
            "how much more should I put in savings?",
            "what can you help me with?",
            "show my budget then cancel it",
            "/request_budget_create",
        ):
            with self.subTest(text=text):
                self.assertFalse(is_explicit_budget_lookup(text))

    def test_router_overrides_low_confidence_only_for_clear_view(self):
        explicit = FakeMessage("can you tell me my rent?")
        adjustment = FakeMessage("add more for unexpected expenses")
        adjustment.data["intent"] = {"name": "other_budget_message", "confidence": 0.97}
        before = dict(adjustment.data)
        output = ExplicitBudgetViewRouter().process([explicit, adjustment])
        self.assertEqual(explicit.get("intent"), {"name": "request_budget_view", "confidence": 1.0})
        self.assertEqual(explicit.get("intent_ranking"), [{"name": "request_budget_view", "confidence": 1.0}])
        self.assertEqual(adjustment.data, before)
        self.assertEqual(output, [explicit, adjustment])


if __name__ == "__main__":
    unittest.main()
