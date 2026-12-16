import unittest
from actions import actions as a


class Tracker:
    def __init__(self, slots=None, text=""):
        self.slots = dict(slots or {})
        self.latest_message = {"text": text}

    def get_slot(self, key):
        return self.slots.get(key)


class Dispatcher:
    def __init__(self):
        self.messages = []

    def utter_message(self, **kwargs):
        self.messages.append(kwargs)


def run(action, slots, text=""):
    dispatcher = Dispatcher()
    events = action().run(dispatcher, Tracker(slots, text), {})
    out = dict(slots)
    for event in events:
        out[event["name"]] = event["value"]
    return out, dispatcher.messages


class BudgetTests(unittest.TestCase):
    def test_equal_amounts(self):
        slots, _ = run(a.ActionBeginBudget, {})
        for input_text in ("1600", "160", "160", "160"):
            slots["budget_input"] = input_text
            slots, _ = run(a.ActionStoreBudgetInput, slots)
        self.assertEqual(slots["budget_question"], "done")
        self.assertEqual(a.budget_totals(a.get_budget_amounts(Tracker(slots))), (48000, 112000))

    def test_correction_does_not_consume_current_question(self):
        slots = {"budget_stage": "collecting", "budget_question": "insurance",
                 "rent": "380", "edit_budget_field": "rent", "edit_budget_amount": "400"}
        new, _ = run(a.ActionApplyBudgetEdit, slots)
        self.assertEqual(new["rent"], "400")
        self.assertEqual(new["budget_question"], "insurance")
        self.assertIsNone(new.get("budget_input"))

    def test_review_keep_and_adjust(self):
        slots = {"review_phase": "review", "remaining_budget": 320, "budget_review_reply": "keep"}
        new, _ = run(a.ActionInterpretReviewReply, slots, "yes keep it")
        self.assertEqual(new["review_result"], "save")
        new, _ = run(a.ActionInterpretReviewReply, dict(slots, budget_review_reply="social_activities=more"),
                     "I want more money for social activities")
        self.assertEqual(new["review_result"], "adjust")
        self.assertEqual(new["budget_adjustment_request"], "social_activities=more")

    def test_confirmation_requires_recognizable_user_reply(self):
        new, _ = run(a.ActionInterpretReviewReply,
                     {"review_phase": "review", "budget_review_reply": "save", "remaining_budget": 320},
                     "Actually no, change this.")
        self.assertEqual(new["review_result"], "retry")

    def test_review_edit_releases_original_question(self):
        new, _ = run(a.ActionApplyBudgetEdit,
                     {"budget_stage": "reviewing", "edit_budget_field": "rent", "edit_budget_amount": "400"})
        self.assertEqual(new["budget_review_reply"], "restart")
        new, _ = run(a.ActionInterpretReviewReply, new)
        self.assertEqual(new["review_result"], "restart")

    def test_saved_snapshot_restored_by_discard(self):
        original = {"monthly_income": "1000", "rent": "400", "insurance": "40",
                    "groceries": "240", "total_expenses": 680, "remaining_budget": 320}
        saved, _ = run(a.ActionSaveBudget, original)
        draft, _ = run(a.ActionBeginBudget, saved)
        self.assertIsNone(draft["rent"])
        restored, _ = run(a.ActionDiscardBudget, draft, "nevermind")
        self.assertEqual(restored["rent"], "400")
        self.assertTrue(restored["budget_saved"])

    def test_view_partial_income(self):
        new, messages = run(a.ActionViewBudget, {"monthly_income": "500", "budget_view_request": "income"})
        self.assertEqual(messages[0]["text"], "Your monthly income is €500.00.")
        self.assertIsNone(new["budget_view_request"])

    def test_zero_without_apostrophe(self):
        for text in ("i dont pay for insurance", "i don't pay for insurance", "nothing", "zero"):
            new, _ = run(a.ActionStoreBudgetInput, {"budget_question": "insurance", "budget_input": text}, text)
            self.assertEqual(new["insurance"], "0")
            self.assertEqual(new["budget_question"], "groceries")

    def test_cancel_draft_by_short_reply(self):
        saved, _ = run(a.ActionSaveBudget, {"monthly_income": "1000", "rent": "300"})
        draft, _ = run(a.ActionBeginBudget, saved)
        draft.update(monthly_income="5000", budget_question="rent", budget_input="nevermind")
        draft, _ = run(a.ActionStoreBudgetInput, draft, "nevermind")
        self.assertEqual(draft["budget_question"], "cancelled")
        restored, _ = run(a.ActionDiscardBudget, draft, "nevermind")
        self.assertEqual(restored["monthly_income"], "1000")
        self.assertEqual(restored["rent"], "300")
        self.assertIsNone(restored["budget_stage"])
        self.assertTrue(restored["budget_saved"])

    def test_view_direct_and_whole_budget(self):
        cases = {"can you tell me my rent?": "rent", "and now my split please": "split",
                 "show me my budget.": "all", "can you show me my income amount?": "income",
                 "i want to inspect my expenses": "expenses"}
        for text, expected in cases.items():
            new, _ = run(a.ActionPrepareBudgetView, {}, text)
            self.assertEqual(new["budget_view_request"], expected)
        self.assertIsNone(a.direct_view_request("change my rent to 470"))
        _, messages = run(a.ActionViewBudget, {"rent": "300"}, "can you tell me my rent?")
        self.assertEqual(messages[0]["text"], "Your rent is €300.00.")

    def test_rounding_edit_prefills_field_and_amount(self):
        new, _ = run(a.ActionPrepareBudgetEdit, {}, "Actually round my rent to 470 euros")
        self.assertEqual(new["edit_budget_field"], "rent")
        self.assertEqual(new["edit_budget_amount"], "470")

    def test_natural_confirmation(self):
        new, _ = run(a.ActionInterpretReviewReply,
                     {"review_phase": "review", "budget_review_reply": "save", "remaining_budget": 450},
                     "it looks ok")
        self.assertEqual(new["review_result"], "save")
        new, _ = run(a.ActionInterpretReviewReply,
                     {"review_phase": "review", "budget_review_reply": "save", "remaining_budget": 450},
                     "it looks ok but don't save")
        self.assertNotEqual(new["review_result"], "save")

    def test_typo_cannot_discard_even_if_model_predicts_cancel(self):
        slots = {"budget_stage": "reviewing", "review_phase": "review",
                 "monthly_income": "1000", "rent": "470", "remaining_budget": 300,
                 "budget_review_reply": "cancel", "savings": 100}
        interpreted, _ = run(a.ActionInterpretReviewReply, slots, "tes")
        self.assertEqual(interpreted["review_result"], "retry")
        permitted, _ = run(a.ActionAuthorizeCancellation, slots, "tes")
        self.assertFalse(permitted["cancel_authorized"])
        denied, _ = run(a.ActionDiscardBudget, slots, "tes")
        self.assertEqual(denied, slots)
        permitted, _ = run(a.ActionAuthorizeCancellation, slots, "nevermind")
        self.assertTrue(permitted["cancel_authorized"])

    def test_more_natural_confirmation(self):
        slots = {"review_phase": "review", "budget_review_reply": "cancel", "remaining_budget": 300}
        for words in ("it looks right", "ok it looks right"):
            new, _ = run(a.ActionInterpretReviewReply, slots, words)
            self.assertEqual(new["review_result"], "save")

    def test_misrouted_adjustment_never_becomes_view(self):
        slots = {"budget_stage": "reviewing", "review_phase": "review", "remaining_budget": 300}
        for words in ("and also add more for unexpected expenses", "add more for unexpected expenses",
                      "change unexpected expenses to more money"):
            self.assertIsNone(a.direct_view_request(words))
            result, _ = run(a.ActionPrepareBudgetView, slots, words)
            self.assertTrue(result["adjustment_redirect"])
            self.assertEqual(result["budget_review_reply"], "unexpected_expenses=more")
            result, _ = run(a.ActionInterpretReviewReply, result, words)
            self.assertEqual(result["review_result"], "adjust")

    def test_consecutive_preferences_preserve_previous_increase(self):
        slots = {"remaining_budget": 300, "social_activities": 120,
                 "unexpected_expenses": 105, "savings": 75,
                 "budget_adjustment_request": "savings=more"}
        first, _ = run(a.ActionAdjustBudget, slots)
        self.assertGreater(first["savings"], 75)
        first["budget_adjustment_request"] = "unexpected_expenses=more"
        second, _ = run(a.ActionAdjustBudget, first)
        self.assertEqual(second["savings"], first["savings"])
        self.assertGreater(second["unexpected_expenses"], first["unexpected_expenses"])
        self.assertLess(second["social_activities"], first["social_activities"])
        self.assertEqual(sum(a.to_cents(second[key]) for key in a.CATEGORIES), 30000)

    def test_ranked_priorities_and_exact_locks(self):
        self.assertEqual(a.direct_adjustment_request("No but now it's too little for savings again. Prioritize savings and then unexpected expenses"),
                         "rank:savings>unexpected_expenses")
        slots = {"remaining_budget": 300, "social_activities": 74,
                 "unexpected_expenses": 121, "savings": 105,
                 "budget_adjustment_request": "rank:savings>unexpected_expenses"}
        ranked, _ = run(a.ActionAdjustBudget, slots)
        self.assertEqual((ranked["savings"], ranked["unexpected_expenses"], ranked["social_activities"]), (135, 105, 60))
        ranked["budget_adjustment_request"] = "unexpected_expenses=more"
        changed, _ = run(a.ActionAdjustBudget, ranked)
        self.assertEqual(changed["savings"], 135)
        self.assertGreater(changed["unexpected_expenses"], 105)
        self.assertLess(changed["unexpected_expenses"], changed["savings"])
        self.assertEqual(sum(a.to_cents(changed[key]) for key in a.CATEGORIES), 30000)
        self.assertEqual(a.direct_view_request("show me my budge"), "all")

    def test_lowest_category_and_rank_conflict(self):
        self.assertEqual(a.direct_adjustment_request("ummm, maybe a little more for unexpected expenses. So keep social activities the lowest"),
                         "unexpected_expenses=more_small|social_activities=lowest")
        slots = {"remaining_budget": 300, "social_activities": 104,
                 "unexpected_expenses": 91, "savings": 105,
                 "budget_preferences": ["savings"],
                 "budget_adjustment_request": "unexpected_expenses=more|social_activities=lowest"}
        updated, _ = run(a.ActionAdjustBudget, slots)
        # A soft preference is not an exact lock: one euro can move to
        # savings to satisfy the newly requested lowest-category ranking.
        self.assertGreaterEqual(updated["savings"], 105)
        self.assertGreater(updated["unexpected_expenses"], 91)
        self.assertLessEqual(updated["social_activities"], updated["unexpected_expenses"])
        self.assertEqual(sum(a.to_cents(updated[key]) for key in a.CATEGORIES), 30000)



if __name__ == "__main__":
    unittest.main()
