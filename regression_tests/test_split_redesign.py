"""Regression coverage for the split redesign, without a live LLM."""
import random
import unittest
from actions import actions as a
from actions.split_allocator import (
    CATEGORIES, DEFAULT_WEIGHTS, SplitConflict, adjust_with_preferences,
    split_by_weight, rank_satisfied, valid_adjustment_request,
)
from piggybank_nlu.split_rules import split_request, decline_save, undo_split_reply
from test_budget_runtime import run
from test_budget_view_router import FakeMessage, ExplicitBudgetViewRouter


def initial():
    return dict(monthly_income="1500", rent="450", insurance="0", groceries="0",
                total_expenses=450, remaining_budget=1050, budget_stage="reviewing",
                review_phase="review", social_activities=420, unexpected_expenses=367.5,
                savings=262.5)


def say(state, text, llm_reply="invalid"):
    state, messages = run(a.ActionInterpretReviewReply, dict(state, budget_review_reply=llm_reply), text)
    if state["review_result"] == "adjust":
        state, more = run(a.ActionAdjustBudget, state, text)
        messages += more
    return state, messages


def values(state):
    return tuple(state[k] for k in CATEGORIES)


class SplitRedesignTests(unittest.TestCase):
    def assert_valid(self, state):
        self.assertEqual(sum(a.to_cents(state[k]) for k in CATEGORIES), a.to_cents(state["remaining_budget"]))
        for key in CATEGORIES:
            self.assertGreaterEqual(state[key], 0)
            if state.get("fixed_" + key) is not None:
                self.assertEqual(state[key], state["fixed_" + key])

    def test_priority_second_preserves_first(self):
        state, _ = say(initial(), "prioritize savings please")
        self.assertEqual(state["savings"], 472.5)
        state, _ = say(state, "and prioritize unexpected expenses on the 2nd place")
        self.assertEqual(values(state), (210, 367.5, 472.5))
        self.assertEqual(state["budget_priority_order"], ["savings", "unexpected_expenses", "social_activities"])
        self.assert_valid(state)

    def test_repeated_relative_changes_keep_lock_and_do_not_starve_social(self):
        state, _ = say(initial(), "prioritize savings please")
        state, _ = say(state, "and prioritize unexpected expenses on the 2nd place")
        state, _ = say(state, "Put exactly 400 euros into savings")
        self.assertEqual(state["fixed_savings"], 400)
        state, _ = say(state, "Add more for unexpected expenses")
        self.assertEqual(state["savings"], 400)
        before = state["social_activities"]
        state, _ = say(state, "a little more for social activities, it's too little")
        self.assertAlmostEqual(state["social_activities"] - before, 21)
        before = state["social_activities"]
        state, _ = say(state, "i mean just a little more, not more than unexpected expenses")
        self.assertGreater(state["social_activities"], before)
        self.assertLessEqual(state["social_activities"], state["unexpected_expenses"])
        self.assertEqual(state["savings"], 400)
        self.assert_valid(state)

    def test_priorities_are_not_fixed(self):
        state = dict(initial(), social_activities=72.5, unexpected_expenses=577.5,
                     savings=400, fixed_savings=400,
                     budget_preferences=["unexpected_expenses", "savings"])
        state, _ = say(state, "a little more for social activities")
        self.assertEqual(values(state), (93.5, 556.5, 400))
        self.assertIsNone(state["fixed_unexpected_expenses"])
        self.assert_valid(state)

    def test_decrease_by_versus_set_to_and_transfer(self):
        state, _ = say(initial(), "increase savings by 50")
        self.assertEqual(state["savings"], 312.5)
        state, _ = say(state, "reduce savings by 20 euros")
        self.assertEqual(state["savings"], 292.5)
        state, _ = say(state, "reduce savings to 250")
        self.assertEqual(state["savings"], 250)
        self.assertEqual(state["fixed_savings"], 250)
        before = values(state)
        state, _ = say(state, "move 20 euros from unexpected expenses to social activities")
        self.assertEqual(values(state), (before[0]+20, before[1]-20, before[2]))
        self.assert_valid(state)

    def test_confirm_rank_proposal_is_not_save_and_declining_is_safe(self):
        state, _ = say(initial(), "prioritize savings and then unexpected expenses")
        state, _ = say(state, "put exactly 400 euros into savings")
        before = values(state)
        state, _ = say(state, "change social activities to 500")
        self.assertEqual(values(state), before)
        self.assertEqual(state["pending_split_change"]["kind"], "rank")
        declined, _ = say(state, "no, dont save this shit")
        self.assertEqual(values(declined), before)
        self.assertIsNone(declined["pending_split_change"])
        self.assertNotEqual(declined["review_result"], "save")
        confirmed, _ = say(state, "yes", "save")
        self.assertEqual(confirmed["review_result"], "adjust")
        self.assertEqual(values(confirmed), (500,150,400))
        self.assertIsNone(confirmed["pending_split_change"])
        self.assert_valid(confirmed)

    def test_followup_donor_resolves_original_request(self):
        state, _ = say(initial(), "prioritize savings and then unexpected expenses")
        state, _ = say(state, "put exactly 400 euros into savings")
        state, _ = say(state, "change social activities to 500")
        state, _ = say(state, "reduce unexpected expenses")
        self.assertEqual(values(state), (500,150,400))
        self.assertIsNone(state["pending_split_change"])
        self.assert_valid(state)

    def test_locked_conflict_then_category_reply(self):
        state = dict(initial(), social_activities=100, unexpected_expenses=550, savings=400,
                     fixed_unexpected_expenses=550, fixed_savings=400)
        state, _ = say(state, "put exactly 500 euros into social activities")
        self.assertEqual(values(state), (100,550,400))
        self.assertEqual(state["pending_split_change"]["kind"], "release")
        state, _ = say(state, "unexpected expenses")
        self.assertEqual(values(state), (500,150,400))
        self.assertIsNone(state["fixed_unexpected_expenses"])
        self.assertEqual(state["fixed_savings"], 400)
        self.assert_valid(state)

    def test_release_all_and_undo_restore_preferences(self):
        state = dict(initial(), social_activities=500, unexpected_expenses=150, savings=400,
                     fixed_savings=400, fixed_social_activities=500)
        state, _ = say(state, "forget the fixed amount for everything and put more in social activities")
        self.assertGreater(state["social_activities"], 500)
        self.assertTrue(all(state["fixed_" + key] is None for key in CATEGORIES))
        state, _ = say(state, "undo that")
        self.assertEqual(values(state), (500,150,400))
        self.assertEqual(state["fixed_social_activities"], 500)
        self.assertEqual(state["fixed_savings"], 400)
        self.assert_valid(state)

    def test_reset_priority_and_split_independently(self):
        state, _ = say(initial(), "prioritize savings")
        state, _ = say(state, "put exactly 400 euros into savings")
        before = values(state)
        state, _ = say(state, "forget my priorities")
        self.assertEqual(values(state), before)
        self.assertEqual(state["budget_priority_order"], [])
        self.assertEqual(state["fixed_savings"], 400)
        state, _ = say(state, "reset my split")
        self.assertEqual(values(state), (420,367.5,262.5))
        self.assertIsNone(state["fixed_savings"])
        self.assert_valid(state)

    def test_save_cancellation_and_recalculation_isolate_draft_history(self):
        state, _ = say(initial(), "put exactly 400 euros into savings")
        saved, _ = run(a.ActionSaveBudget, state)
        self.assertIsNone(saved["split_history"])
        edited, _ = say(dict(saved, budget_stage="reviewing", review_phase="review"), "more for social activities")
        restored, _ = run(a.ActionDiscardBudget, edited, "cancel")
        self.assertEqual(values(restored), values(saved))
        self.assertEqual(restored["fixed_savings"], 400)
        self.assertIsNone(restored["split_history"])
        changed, _ = run(a.ActionCalculateBudget, dict(edited, monthly_income="1800"))
        self.assertEqual(changed["savings"], 400)
        self.assertIsNone(changed["split_history"])
        self.assertIsNone(changed["pending_split_change"])
        self.assert_valid(changed)

    def test_missing_context_and_untrusted_commands_cannot_reset(self):
        for text, reply in (("uhm not sure", "reset_split"), ("maybe later", "release_all"),
                            ("more", "invalid")):
            state, _ = say(initial(), text, reply)
            self.assertEqual(values(state), values(initial()))
            self.assertNotEqual(state["review_result"], "save")

    def test_invalid_requests_preserve_values(self):
        for text in ("put exactly 2000 euros into savings", "increase savings by 2000",
                     "reduce savings by 300", "put 100 dollars into savings"):
            state, _ = say(initial(), text)
            self.assertEqual(values(state), values(initial()))

    def test_language_rules_and_routing(self):
        for text, command in (
            ("and prioritize unexpected expenses on the 2nd place", "rankpos:2:unexpected_expenses"),
            ("unexpected expenses should be second", "rankpos:2:unexpected_expenses"),
            ("a tiny bit more for savings", "savings=more_tiny"),
            ("much more for savings", "savings=more_large"),
            ("add 50 euros to savings", "savings=more:50"),
            ("take 25 euros from savings", "savings=less:25"),
            ("a little more for social activities, not more than unexpected expenses",
             "social_activities=more_small|below:social_activities>unexpected_expenses"),
            ("forget the fixed amount for everything and put more in social activities", "release_all|social_activities=more"),
        ):
            self.assertEqual(split_request(text), command)
            self.assertTrue(valid_adjustment_request(command))
            msg = FakeMessage(text)
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("intent")["name"], "request_budget_edit")
        msg = FakeMessage("I'd like to change my budget split actually")
        ExplicitBudgetViewRouter().process([msg])
        self.assertEqual(msg.get("intent")["name"], "request_budget_edit")
        self.assertTrue(decline_save("no, dont save this shit"))

    def test_concise_normal_adjustment_and_deliberate_priority_change(self):
        state, messages = say(initial(), "prioritize savings please")
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["text"], "Here's your updated split:\n- Social activities: €367.50\n- Unexpected expenses: €210.00\n- Savings: €472.50")
        state, messages = say(state, "and prioritize unexpected expenses on the 2nd place")
        self.assertEqual(len(messages), 1)
        self.assertNotIn("conflict", messages[0]["text"])
        state, messages = say(state, "put exactly 400 euros into savings")
        self.assertEqual(len(messages), 1)
        state, messages = say(state, "a little more for social activities")
        self.assertEqual(len(messages), 1)
        self.assertNotIn("Fixed amounts", messages[0]["text"])
        self.assertNotIn("Changes:", messages[0]["text"])
        self.assertEqual(state["savings"], 400)
        _, prompt = run(a.ActionAskBudgetReviewReply, state)
        self.assertEqual(prompt[0]["text"], "Would you like to save this budget, or change something first?")

    def test_warn_only_about_actual_unintended_priority_conflict(self):
        state, _ = say(initial(), "prioritize savings and then unexpected expenses")
        state, _ = say(state, "put exactly 400 euros into savings")
        state, messages = say(state, "add more for unexpected expenses")
        self.assertEqual(len(messages), 1)
        self.assertIn("This conflicts with your earlier priorities.", messages[0]["text"])
        state, messages = say(state, "change social activities to 500")
        self.assertIn("This would conflict with your earlier priorities.", messages[0]["text"])
        self.assertEqual(state["pending_split_change"]["kind"], "rank")
        _, prompt = run(a.ActionAskBudgetReviewReply, state)
        self.assertEqual(prompt[0]["text"], "Apply this proposed split? You can also name a category to reduce.")
        state, messages = say(state, "reduce unexpected expenses")
        self.assertEqual(values(state), (500,150,400))
        self.assertEqual(len(messages), 1)
        self.assertNotIn("conflict", messages[0]["text"])
        self.assertIsNone(state["pending_split_change"])

    def test_undo_shows_only_restored_split(self):
        state, _ = say(initial(), "put exactly 400 euros into savings")
        state, messages = say(state, "undo that")
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["text"], "Here's your previous split:\n- Social activities: €420.00\n- Unexpected expenses: €367.50\n- Savings: €262.50")
        self.assertEqual(values(state), values(initial()))

    def test_undo_variants_route_as_review_replies_and_restore_the_complete_split(self):
        before = dict(initial(), social_activities=500, unexpected_expenses=150, savings=400,
                      fixed_social_activities=500, fixed_savings=400,
                      budget_preferences=["savings"],
                      budget_priority_order=["social_activities", "savings"])
        pending, _ = say(before, "add more to savings from social activities")
        self.assertEqual(pending["pending_split_change"]["kind"], "release")
        adjusted, _ = say(pending, "Okay sure")
        self.assertEqual(values(adjusted), (447.5, 150, 452.5))
        for text in (
            "Wait, undo it", "undo it", "undo that", "undo", "Undo this please",
            "Actually, undo my last change", "Wait a second, please undo that",
            "Hold on, revert the last adjustment", "Could you undo the last split edit?",
            "Go back one step", "Go back to the previous split",
            "Please undo what you just did", "I want to undo the previous change",
            "I mean undo the last change", "I would rather undo it",
            "Reverse the last adjustment", "Restore the previous split",
        ):
            with self.subTest(text=text):
                self.assertTrue(undo_split_reply(text))
                self.assertEqual(split_request(text), "undo")
                msg = FakeMessage(text)
                ExplicitBudgetViewRouter().process([msg])
                self.assertEqual(msg.get("intent")["name"], "simple_budget_answer")
                self.assertIn(("simple_budget_review", "undo"),
                              [(e["entity"], e["value"]) for e in msg.get("entities")])
                self.assertFalse(any(e["entity"] == "canonical_budget_amount" for e in msg.get("entities")))
                # The local action must work even when the LLM misclassifies
                # the user's genuine words or fails to normalize them.
                for llm in ("invalid", "save", "undo"):
                    restored, messages = say(adjusted, text, llm)
                    self.assertEqual(restored["review_result"], "adjust")
                    self.assertEqual(values(restored), values(before))
                    for key in ("fixed_social_activities", "fixed_savings", "budget_preferences",
                                "budget_priority_order"):
                        self.assertEqual(restored[key], before[key])
                    self.assertIsNone(restored["pending_split_change"])
                    self.assertEqual(len(restored["split_history"]), 0)
                    self.assertEqual(len(messages), 1)
                    self.assertIn("Here's your previous split:", messages[0]["text"])
                    self.assert_valid(restored)

    def test_undo_mentions_and_model_guesses_cannot_change_the_budget(self):
        adjusted, _ = say(initial(), "put exactly 400 euros into savings")
        for text in (
            "don't undo it", "do not undo that", "what if I undo it",
            "what does undo mean?", "should I undo it?", "undo my rent",
            "undo that and save it", "undo everything", "I did not ask you to undo",
            "undo the last change if you think it is better",
        ):
            with self.subTest(text=text):
                self.assertFalse(undo_split_reply(text))
                restored, _ = say(adjusted, text, "undo")
                self.assertEqual(values(restored), values(adjusted))
                self.assertEqual(restored["split_history"], adjusted["split_history"])
                self.assertNotIn(restored["review_result"], ("adjust", "save", "cancel"))

    def test_undo_with_no_applied_adjustment_preserves_draft(self):
        restored, messages = say(initial(), "Wait, undo it")
        self.assertEqual(values(restored), values(initial()))
        self.assertTrue(any("earlier split adjustment" in m.get("text", "") for m in messages))

    def test_single_fixed_source_permission_resumes_original_transfer(self):
        state = dict(initial(), social_activities=500, unexpected_expenses=150, savings=400,
                     fixed_social_activities=500, fixed_savings=400,
                     budget_priority_order=["social_activities", "savings", "unexpected_expenses"])
        pending, messages = say(state, "add more to savings from social activities")
        self.assertEqual(values(pending), values(state))
        self.assertEqual(messages, [])
        self.assertEqual(pending["pending_split_change"]["eligible"], ["social_activities"])
        _, messages = run(a.ActionAskBudgetReviewReply, pending)
        self.assertEqual(messages[0]["text"], "May I change the fixed amount for social activities to make this adjustment?")
        for reply in ("yes", "yes you may change the amount", "Sure, change it",
                      "yes, you can adjust that amount", "social activities"):
            with self.subTest(reply=reply):
                updated, messages = say(pending, reply, "save")
                self.assertEqual(values(updated), (447.5,150,452.5))
                self.assertEqual(updated["fixed_social_activities"], 447.5)
                self.assertEqual(updated["fixed_savings"], 452.5)
                self.assertIsNone(updated["pending_split_change"])
                self.assertEqual(updated["review_result"], "adjust")
                self.assertEqual(len(messages), 1)
                self.assertIn("This conflicts with your earlier priorities.", messages[0]["text"])
                self.assert_valid(updated)

    def test_single_fixed_source_permission_does_not_save_or_change_unapproved_amounts(self):
        state = dict(initial(), social_activities=500, unexpected_expenses=150, savings=400,
                     fixed_social_activities=500, fixed_savings=400)
        pending, _ = say(state, "add more to savings from social activities")
        declined, _ = say(pending, "no")
        self.assertEqual(values(declined), values(state))
        self.assertIsNone(declined["pending_split_change"])
        unapproved, _ = say(pending, "save it")
        self.assertEqual(values(unapproved), values(state))
        self.assertNotEqual(unapproved["review_result"], "save")
        unrelated, _ = say(state, "yes you may change the amount", "save")
        self.assertEqual(values(unrelated), values(state))
        self.assertNotEqual(unrelated["review_result"], "save")

    def test_third_party_paying_named_expense_fills_only_that_expense(self):
        from piggybank_nlu.budget_rules import zero_edit
        for reply in ("My parents pay for my insurance", "My father covers my insurance",
                      "My parents pay for my insurance, so nothing"):
            with self.subTest(reply=reply):
                self.assertEqual(zero_edit(reply), "insurance")
                message = FakeMessage(reply)
                message.set("intent", {"name": "request_budget_view", "confidence": 0.99})
                ExplicitBudgetViewRouter().process([message])
                # Depending on whether it is an explicit correction, route
                # to the edit flow or the current amount collection.
                intent = message.get("intent")["name"]
                self.assertIn(intent, ("simple_budget_answer", "request_budget_edit"))
                if intent == "simple_budget_answer":
                    self.assertTrue(any(e["entity"] == "simple_budget_amount" and e["value"] == "0"
                                        for e in message.get("entities")))
                state, _ = run(a.ActionStoreBudgetInput, {
                    "budget_question": "insurance", "budget_input": "0",
                    "monthly_income": "1500", "rent": "450"}, reply)
                self.assertEqual(state["insurance"], "0")
                self.assertEqual(state["rent"], "450")
                self.assertEqual(state["budget_question"], "groceries")

        state, _ = run(a.ActionStoreBudgetInput, {
            "budget_question": "groceries", "budget_input": "0",
            "monthly_income": "1500", "rent": "450", "insurance": "30"},
            "My parents pay for my insurance")
        self.assertEqual(state["insurance"], "0")
        self.assertEqual(state["budget_question"], "groceries")
        self.assertNotIn("groceries", state)
        for reply in ("My parents pay part of my insurance", "My parents sometimes pay for my insurance",
                      "My parents pay for my insurance but I pay 30",
                      "My parents pay for my insurance?", "Maybe my parents pay for my insurance"):
            self.assertIsNone(zero_edit(reply))

    def test_named_zero_expense_language_handles_personal_payment_and_passive_coverage(self):
        from piggybank_nlu.budget_rules import zero_edit
        for reply, field in (
            ("I don't personally pay anything for insurance", "insurance"),
            ("I personally don't pay anything for my insurance", "insurance"),
            ("I do not personally have to pay for insurance", "insurance"),
            ("I pay nothing for my insurance", "insurance"),
            ("Insurance is entirely covered by my family", "insurance"),
            ("My monthly insurance is fully paid for by my partner", "insurance"),
            ("My employer completely covers my insurance", "insurance"),
            ("Rent is completely paid by my parents", "rent"),
            ("I personally don't pay for groceries", "groceries"),
        ):
            with self.subTest(reply=reply):
                self.assertEqual(zero_edit(reply), field)
                msg = FakeMessage(reply)
                msg.set("intent", {"name": "request_budget_edit", "confidence": 0.99})
                ExplicitBudgetViewRouter().process([msg])
                self.assertEqual(msg.get("intent")["name"], "simple_budget_answer")
                self.assertIn(("simple_budget_amount", "0"),
                              [(e["entity"], e["value"]) for e in msg.get("entities")])
                # The original named expense overrides a model-generated
                # amount, but cannot zero a different currently asked field.
                state, _ = run(a.ActionStoreBudgetInput, {
                    "budget_question": field, "budget_input": "900",
                    "monthly_income": "1500"}, reply)
                self.assertEqual(state[field], "0")
                self.assertEqual(state["monthly_income"], "1500")
                other_field = "rent" if field != "rent" else "insurance"
                state, _ = run(a.ActionStoreBudgetInput, {
                    "budget_question": other_field, "budget_input": "0",
                    "monthly_income": "1500", field: "50"}, reply)
                self.assertEqual(state[field], "0")
                self.assertEqual(state["budget_question"], other_field)
                self.assertNotIn(other_field, state)
        for reply in (
            "Insurance is partially covered by my family",
            "Insurance is covered by my family except for my contribution",
            "My parents cover some of my insurance",
            "Insurance is sometimes paid by my family",
            "Insurance may be covered by my family",
            "Is my insurance entirely covered by my family?",
            "I don't personally pay anything for insurance?",
            "I don't personally pay anything for insurance if my parents help",
            "My family pays for my insurance but I pay 30 euros",
            "I personally pay 20 for insurance",
        ):
            with self.subTest(reply=reply):
                self.assertIsNone(zero_edit(reply))
                msg = FakeMessage(reply)
                ExplicitBudgetViewRouter().process([msg])
                self.assertFalse(any(e["entity"] == "simple_budget_amount" and e["value"] == "0"
                                     for e in msg.get("entities") or []))

    def test_duplicated_expense_character_is_safe_in_explicit_zero_statement(self):
        from piggybank_nlu.budget_rules import zero_edit
        for reply, field in (
            ("i dont pay insurancee", "insurance"),
            ("I don't personally pay for insurrance", "insurance"),
            ("I don't pay rennt", "rent"),
            ("I pay nothing for grocceries", "groceries"),
            ("My family covers insurancee", "insurance"),
            ("Insurancee is entirely covered by my family", "insurance"),
            ("I don't pay insurancee, can you change it?", "insurance"),
        ):
            with self.subTest(reply=reply):
                self.assertEqual(zero_edit(reply), field)
                msg = FakeMessage(reply)
                ExplicitBudgetViewRouter().process([msg])
                entities = [(e["entity"], e["value"]) for e in msg.get("entities")]
                if msg.get("intent")["name"] == "simple_budget_answer":
                    self.assertIn(("simple_budget_amount", "0"), entities)
                else:
                    self.assertEqual(msg.get("intent")["name"], "request_budget_edit")
                    self.assertIn(("explicit_edit_field", field), entities)
                    self.assertIn(("explicit_edit_amount", "0"), entities)
                state, _ = run(a.ActionStoreBudgetInput, {
                    "budget_question": field, "budget_input": "0",
                    "monthly_income": "1500"}, reply)
                self.assertEqual(state[field], "0")
                other = "groceries" if field != "groceries" else "insurance"
                updated, _ = run(a.ActionStoreBudgetInput, {
                    "budget_question": other, "budget_input": "0",
                    "monthly_income": "1500", field: "50"}, reply)
                self.assertNotIn(other, updated)
                self.assertEqual(updated["budget_question"], other)
                self.assertEqual(updated[field], "0")
        for reply in (
            "insurancee", "I pay insurancee", "I pay 30 for insurancee",
            "I don't pay for insurancee?", "Maybe I don't pay insurancee",
            "My family partially covers insurancee", "I don't pay lent",
            "I don't pay other bills", "I don't pay insuranceee",
            "I don't pay insurancee but I pay 30 euros",
        ):
            with self.subTest(reply=reply):
                self.assertIsNone(zero_edit(reply))
                msg = FakeMessage(reply)
                ExplicitBudgetViewRouter().process([msg])
                self.assertNotIn(("simple_budget_amount", "0"),
                                 [(e["entity"], e["value"]) for e in msg.get("entities") or []])

    def test_cancel_changes_routes_to_review_and_restores_full_saved_snapshot(self):
        from piggybank_nlu.budget_rules import explicit_cancel
        original = dict(initial(), social_activities=447.5, unexpected_expenses=150, savings=452.5,
                        fixed_social_activities=447.5, fixed_savings=452.5,
                        budget_priority_order=["social_activities", "savings", "unexpected_expenses"])
        saved, _ = run(a.ActionSaveBudget, original)
        draft = dict(saved, monthly_income="1800", remaining_budget=1350,
                     unexpected_expenses=450, budget_stage="reviewing", review_phase="review",
                     budget_saved=False, budget_priority_order=None)
        unsaved, _ = say(draft, "Looks good but don't save it yet", "change")
        self.assertEqual(unsaved["review_result"], "retry")
        self.assertEqual(unsaved["review_phase"], "review")
        self.assertEqual(unsaved["monthly_income"], "1800")
        self.assertEqual(unsaved["saved_budget_snapshot"], saved["saved_budget_snapshot"])
        typo, _ = say(unsaved, "tes", "cancel")
        self.assertEqual(typo["review_result"], "retry")
        for reply in ("Actually, cancel the changes", "Cancel", "Please discard my changes",
                      "wait, cancel this draft", "nevermind"):
            with self.subTest(reply=reply):
                self.assertTrue(explicit_cancel(reply))
                message = FakeMessage(reply)
                message.set("intent", {"name": "request_budget_edit", "confidence": 0.99})
                ExplicitBudgetViewRouter().process([message])
                self.assertEqual(message.get("intent")["name"], "simple_budget_answer")
                entities = {e["entity"]: e["value"] for e in message.get("entities")}
                self.assertEqual(entities["simple_budget_review"], "cancel")
                self.assertEqual(entities["simple_budget_amount"], "cancel")
                redirected, _ = run(a.ActionPrepareBudgetEdit, typo, reply)
                self.assertEqual(redirected["budget_review_reply"], "cancel")
                self.assertTrue(redirected["adjustment_redirect"])
                interpreted, _ = say(typo, reply, "change")
                self.assertEqual(interpreted["review_result"], "cancel")
                restored, _ = run(a.ActionDiscardBudget, interpreted, reply)
                for key in a.SNAPSHOT_FIELDS:
                    self.assertEqual(restored.get(key), saved.get(key))
                self.assertTrue(restored["budget_saved"])
                self.assertIsNone(restored["budget_stage"])
                self.assertIsNone(restored["pending_split_change"])
        for reply in ("don't cancel the changes", "should I cancel the changes?",
                      "cancel my insurance", "cancel if my income changes", "tes",
                      "no, leave it as it is", "looks good but don't save it yet"):
            self.assertFalse(explicit_cancel(reply))
            state, _ = say(draft, reply, "cancel")
            self.assertNotEqual(state["review_result"], "cancel")
        # A misrouted cancel-pattern request can carry an explicit draft
        # cancellation back to a paused review, not start a new edit.
        guarded, _ = run(a.ActionAuthorizeCancellation, draft, "Actually, cancel the changes")
        self.assertTrue(guarded["cancel_authorized"])
        self.assertEqual(guarded["budget_review_reply"], "cancel")

    def test_whole_remaining_money_language_is_not_a_numeric_guess(self):
        for phrase, target in (
            ("put everything into savings", "savings"),
            ("put all the money to savings", "savings"),
            ("all the money go to savings", "savings"),
            ("put all the remaining budget into savings", "savings"),
            ("allocate 100% of my remaining budget to savings", "savings"),
            ("I want everything to go into savings", "savings"),
            ("my savings should get everything", "savings"),
            ("put all my available money into unexpected expenses", "unexpected_expenses"),
            ("move everything to social activities", "social_activities"),
        ):
            with self.subTest(phrase=phrase):
                self.assertEqual(split_request(phrase), target + "=all")
                self.assertTrue(valid_adjustment_request(target + "=all"))
                msg = FakeMessage(phrase)
                ExplicitBudgetViewRouter().process([msg])
                self.assertEqual(msg.get("intent")["name"], "request_budget_edit")
                # A non-round balance proves the target comes from the
                # current remaining amount, not the language model or a constant.
                start = dict(initial(), monthly_income="1500.13", remaining_budget=1050.13,
                             savings=262.63)
                changed, _ = say(start, phrase, "invalid")
                self.assertEqual(changed[target], 1050.13)
                self.assertEqual(changed["fixed_" + target], 1050.13)
                self.assertEqual(changed["monthly_income"], "1500.13")
                self.assertEqual(changed["rent"], "450")
                self.assertTrue(all(changed[key] == 0 for key in CATEGORIES if key != target))
                self.assertIsNone(changed["pending_split_change"])
                self.assert_valid(changed)

    def test_whole_allocation_proposes_all_conflicts_once_and_undoes_atomically(self):
        start = dict(initial(), social_activities=447.5, unexpected_expenses=150, savings=452.5,
                     fixed_social_activities=447.5, fixed_unexpected_expenses=150, fixed_savings=452.5,
                     budget_priority_order=["social_activities", "savings", "unexpected_expenses"])
        for request in ("put all the money into savings", "put 1050 into savings"):
            with self.subTest(request=request):
                pending, messages = say(start, request)
                self.assertEqual(values(pending), values(start))
                self.assertEqual(pending["fixed_social_activities"], 447.5)
                self.assertEqual(pending["fixed_unexpected_expenses"], 150)
                proposal = pending["pending_split_change"]
                self.assertEqual(proposal["kind"], "rank")
                self.assertEqual(proposal["whole_target"], "savings")
                self.assertEqual(proposal["proposal"]["current"], dict(zip(CATEGORIES, (0, 0, 105000))))
                self.assertIn("fixed amounts", messages[0]["text"])
                self.assertIn("earlier priorities", messages[0]["text"])
                _, prompt = run(a.ActionAskBudgetReviewReply, pending)
                self.assertEqual(prompt[0]["text"], "Apply this proposed split?")
                # Naming an already-zero category is not consent to zero
                # every fixed category; retain the proposal and explain.
                clarified, messages = say(pending, "reduce social activities")
                self.assertEqual(values(clarified), values(start))
                self.assertEqual(clarified["pending_split_change"], proposal)
                self.assertIn("already puts €0.00", messages[0]["text"])
                self.assertNotIn("does not have enough", messages[0]["text"])
                declined, _ = say(clarified, "absolutely not", "save")
                self.assertEqual(values(declined), values(start))
                self.assertIsNone(declined["pending_split_change"])
                unapproved, _ = say(clarified, "sure keep it")
                self.assertEqual(values(unapproved), values(start))
                self.assertNotEqual(unapproved["review_result"], "save")
                for approval in ("Okay sure", "Yeah, go ahead", "yes", "Absolutely",
                                 "Sure, apply the proposed split", "I accept the proposed split"):
                    applied, _ = say(clarified, approval, "invalid")
                    self.assertEqual(values(applied), (0, 0, 1050))
                    self.assertEqual(applied["fixed_social_activities"], 0)
                    self.assertEqual(applied["fixed_unexpected_expenses"], 0)
                    self.assertEqual(applied["fixed_savings"], 1050)
                    self.assertEqual(applied["budget_priority_order"], ["savings"])
                    self.assertEqual(applied["review_result"], "adjust")
                    self.assertIsNone(applied["pending_split_change"])
                    self.assert_valid(applied)
                    restored, _ = say(applied, "undo that")
                    self.assertEqual(values(restored), values(start))
                    for key in ("fixed_social_activities", "fixed_savings",
                                "fixed_unexpected_expenses", "budget_priority_order"):
                        self.assertEqual(restored[key], start[key])

    def test_whole_allocation_does_not_override_an_ambiguous_request_or_infeasible_budget(self):
        for phrase in ("what if all my money went to savings", "don't put everything into savings",
                       "move all the money from social activities to savings",
                       "what is all my money in savings", "put all my salary into savings",
                       "put everything into savings except 100 for parties"):
            with self.subTest(phrase=phrase):
                self.assertNotEqual(split_request(phrase), "savings=all")
                changed, _ = say(initial(), phrase, "savings=all")
                self.assertNotEqual(changed["savings"], 1050)
        self.assertFalse(valid_adjustment_request("savings=all|social_activities=all"))
        self.assertFalse(valid_adjustment_request("savings=all|from:social_activities"))
        state = dict(initial(), remaining_budget=0, social_activities=0, savings=0, unexpected_expenses=0)
        changed, _ = say(state, "put everything into savings")
        self.assertEqual(values(changed), (0, 0, 0))
        self.assertIsNone(changed.get("pending_split_change"))

    def test_composed_permission_accepts_first_reply_without_saving(self):
        start = dict(initial(), social_activities=500, unexpected_expenses=150, savings=400,
                     fixed_social_activities=500, fixed_savings=400)
        pending, _ = say(start, "add more to savings from social activities")
        self.assertEqual(pending["pending_split_change"]["kind"], "release")
        for reply in ("Okay sure", "Yeah, go ahead", "Absolutely, go ahead",
                      "yes please", "Sure thing", "Sure, you can change it",
                      "Okay sure, you can change the amount"):
            with self.subTest(reply=reply):
                updated, _ = say(pending, reply, "save")
                self.assertEqual(values(updated), (447.5, 150, 452.5))
                self.assertEqual(updated["review_result"], "adjust")
                self.assertIsNone(updated["pending_split_change"])
        for reply in ("absolutely not", "no, leave it as it is", "definitely not"):
            updated, _ = say(pending, reply, "save")
            self.assertEqual(values(updated), values(start))
            self.assertIsNone(updated["pending_split_change"])
        for reply in ("sure keep it", "yeah, if you change rent", "sure?", "tes"):
            updated, _ = say(pending, reply, "yes")
            self.assertEqual(values(updated), values(start))
            self.assertNotEqual(updated["review_result"], "save")

    def test_composed_positive_replies_save_without_relying_on_model_prediction(self):
        from piggybank_nlu.budget_rules import confirmation, save_confirmation
        for reply in ("sure keep it", "Sure, keep it!", "Okay let's save this budget",
                      "yes, please keep the current split", "looks good, save it please",
                      "absolutely, keep it as it is", "yeah, that looks fine",
                      "of course", "sure thing", "okay, go for it", "yes please",
                      "I'm happy with these amounts"):
            with self.subTest(reply=reply):
                self.assertTrue(confirmation(reply) or save_confirmation(reply))
                message = FakeMessage(reply)
                message.set("intent", {"name": "request_budget_edit", "confidence": 0.99})
                ExplicitBudgetViewRouter().process([message])
                self.assertEqual(message.get("intent")["name"], "simple_budget_answer")
                self.assertTrue(any(e["entity"] == "simple_budget_review" for e in message.get("entities")))
                for prediction in ("invalid", "cancel", "change"):
                    state, _ = say(initial(), reply, prediction)
                    self.assertEqual(state["review_result"], "save")
                    self.assertEqual(values(state), values(initial()))
                redirected, _ = run(a.ActionPrepareBudgetEdit, initial(), reply)
                self.assertTrue(redirected["adjustment_redirect"])

    def test_composed_assessments_and_save_intent_are_context_specific(self):
        from piggybank_nlu.budget_rules import confirmation, save_confirmation
        for reply, explicit in (
            ("This works for me, thanks", False),
            ("It works for me", False),
            ("Those amounts work for me, thank you", False),
            ("I'm comfortable with the proposed split", False),
            ("That's exactly what I wanted, keep the budget as it is", True),
            ("This is just what I wanted; save the plan please", True),
            ("I'm comfortable with those amounts and would like to save the plan", True),
            ("I'm happy with the current budget and want to keep it", True),
        ):
            with self.subTest(reply=reply):
                self.assertEqual(save_confirmation(reply), explicit)
                self.assertTrue(confirmation(reply) or save_confirmation(reply))
                msg = FakeMessage(reply)
                msg.set("intent", {"name": "request_budget_edit", "confidence": 0.99})
                ExplicitBudgetViewRouter().process([msg])
                self.assertEqual(msg.get("intent")["name"], "simple_budget_answer")
                self.assertTrue(any(e["entity"] == "simple_budget_review" for e in msg.get("entities")))
                for prediction in ("invalid", "cancel", "change"):
                    state, _ = say(initial(), reply, prediction)
                    self.assertEqual(state["review_result"], "save")
                    self.assertEqual(values(state), values(initial()))
                locked = dict(initial(), social_activities=500, unexpected_expenses=150, savings=400,
                              fixed_social_activities=500, fixed_savings=400)
                pending, _ = say(locked, "add more to savings from social activities")
                state, _ = say(pending, reply, "save")
                self.assertNotEqual(state["review_result"], "save")
                if explicit:
                    self.assertEqual(values(state), values(locked))
                    self.assertIsNotNone(state["pending_split_change"])
                else:
                    self.assertEqual(values(state), (447.5, 150, 452.5))
                    self.assertIsNone(state["pending_split_change"])
        for reply in (
            "This works for me if you reduce rent",
            "That's exactly what I wanted but don't save it",
            "I'm not comfortable with those amounts",
            "I'm comfortable with those amounts but not ready to save",
            "I'm comfortable with those amounts and would like to save the plan if my rent goes down",
            "That's exactly what I wanted, keep the budget as it is?",
            "Maybe this works for me",
        ):
            with self.subTest(reply=reply):
                self.assertFalse(confirmation(reply))
                self.assertFalse(save_confirmation(reply))
                state, _ = say(initial(), reply, "save")
                self.assertNotEqual(state["review_result"], "save")
                self.assertEqual(values(state), values(initial()))

    def test_mixed_uncertain_or_negative_replies_never_save(self):
        from piggybank_nlu.budget_rules import confirmation, save_confirmation
        for reply in ("sure keep it but change rent to 500", "yes, don't save it",
                      "sure, save it if my income changes", "keep it?",
                      "sure?", "I might keep it", "no, keep it", "sure, change it",
                      "sure keep it except for savings", "tes", "thanks"):
            with self.subTest(reply=reply):
                self.assertFalse(confirmation(reply))
                self.assertFalse(save_confirmation(reply))
                state, _ = say(initial(), reply, "save")
                self.assertNotEqual(state["review_result"], "save")

    def test_positive_review_replies_respect_suggestion_and_pending_context(self):
        for reply in ("sure keep it", "okay, let's save the budget", "sure, keep this split"):
            state, _ = say(dict(initial(), review_phase="suggestion"), reply)
            self.assertEqual(state["review_result"], "retry")
            self.assertEqual(state["review_phase"], "review")
        for reply in ("sure, go ahead", "yes please", "absolutely", "okay, go for it"):
            state, _ = say(dict(initial(), review_phase="suggestion"), reply)
            self.assertEqual(state["review_result"], "suggest")
        locked = dict(initial(), social_activities=500, unexpected_expenses=150, savings=400,
                      fixed_social_activities=500, fixed_savings=400)
        pending, _ = say(locked, "add more to savings from social activities")
        for kind in ("release", "rank"):
            proposal = dict(pending, pending_split_change=dict(pending["pending_split_change"], kind=kind))
            for reply in ("sure keep it", "okay, let's save this budget", "looks good, save it please"):
                with self.subTest(kind=kind, reply=reply):
                    state, _ = say(proposal, reply, "yes")
                    self.assertEqual(state["review_result"], "retry")
                    self.assertEqual(values(state), values(locked))
                    self.assertEqual(state["pending_split_change"], proposal["pending_split_change"])

    def test_natural_refusal_closes_pending_question_and_preserves_every_amount(self):
        state = dict(initial(), social_activities=500, unexpected_expenses=150, savings=400,
                     fixed_social_activities=500, fixed_savings=400,
                     budget_priority_order=["social_activities", "savings", "unexpected_expenses"])
        pending, _ = say(state, "add more to savings from social activities")
        self.assertIsNotNone(pending["pending_split_change"])
        # Try both kinds of pending proposal and deliberately incorrect model predictions.
        for kind in ("release", "rank"):
            proposal = dict(pending, pending_split_change=dict(pending["pending_split_change"], kind=kind))
            for reply in ("No, leave it as it is", "no thanks",
                          "No, keep the current split", "Please don't change it",
                          "Nope, leave the amount unchanged"):
                with self.subTest(kind=kind, reply=reply):
                    declined, messages = say(proposal, reply, "save")
                    self.assertEqual(values(declined), values(state))
                    self.assertEqual(declined["fixed_social_activities"], 500)
                    self.assertEqual(declined["fixed_savings"], 400)
                    self.assertEqual(declined["budget_priority_order"], state["budget_priority_order"])
                    self.assertIsNone(declined["pending_split_change"])
                    self.assertEqual(declined["review_result"], "retry")
                    self.assertEqual(declined["review_phase"], "review")
                    self.assertEqual(messages[0]["text"], "No problem. Your split is unchanged.")
                    _, questions = run(a.ActionAskBudgetReviewReply, declined)
                    self.assertEqual(questions[0]["text"], "Would you like to save this budget, or change something first?")
                    again, _ = say(declined, "add more to savings from social activities")
                    self.assertEqual(again["pending_split_change"]["eligible"], ["social_activities"])
                    updated, _ = say(again, "sure, change it")
                    self.assertEqual(values(updated), (447.5, 150, 452.5))

    def test_coordinated_refusals_close_only_pending_adjustments(self):
        from piggybank_nlu.split_rules import decline_pending_change
        locked = dict(initial(), social_activities=500, unexpected_expenses=150, savings=400,
                      fixed_social_activities=500, fixed_savings=400,
                      budget_priority_order=["social_activities", "savings"])
        release, _ = say(locked, "add more to savings from social activities")
        ranked, _ = say(initial(), "prioritize savings and then unexpected expenses")
        ranked, _ = say(ranked, "put exactly 400 euros into savings")
        rank, _ = say(ranked, "change social activities to 500")
        self.assertEqual(release["pending_split_change"]["kind"], "release")
        self.assertEqual(rank["pending_split_change"]["kind"], "rank")
        for reply in (
            "Don't touch the fixed amount; leave the split unchanged",
            "Please don't alter that amount, and keep the current split as it is",
            "Do not modify the exact amount. Leave it alone",
            "I'd prefer you left that amount alone",
            "I would rather keep the split unchanged",
            "Leave the current split unchanged",
            "No, don't apply the change",
        ):
            with self.subTest(reply=reply):
                self.assertTrue(decline_pending_change(reply))
                msg = FakeMessage(reply)
                msg.set("intent", {"name": "request_budget_edit", "confidence": 0.99})
                ExplicitBudgetViewRouter().process([msg])
                self.assertEqual(msg.get("intent")["name"], "simple_budget_answer")
                self.assertTrue(any(e["entity"] == "simple_budget_review" for e in msg.get("entities")))
                for pending, before in ((release, locked), (rank, ranked)):
                    for prediction in ("invalid", "yes", "save"):
                        state, messages = say(pending, reply, prediction)
                        self.assertEqual(state["review_result"], "retry")
                        self.assertEqual(state["review_phase"], "review")
                        self.assertIsNone(state["pending_split_change"])
                        self.assertEqual(values(state), values(before))
                        for category in CATEGORIES:
                            self.assertEqual(state.get("fixed_" + category), before.get("fixed_" + category))
                        self.assertEqual(state.get("budget_priority_order"), before.get("budget_priority_order"))
                        self.assertIn("Your split is unchanged", messages[0]["text"])
        for reply in (
            "don't touch the fixed amount; add more for savings",
            "leave the split unchanged and save the budget",
            "leave the proposed split unchanged",
            "don't touch the fixed amount?",
            "keep it", "save it", "yes, change it", "cancel the budget",
        ):
            with self.subTest(reply=reply):
                self.assertFalse(decline_pending_change(reply))

    def test_calm_normalized_refusal_does_not_override_a_new_adjustment(self):
        state = dict(initial(), social_activities=500, unexpected_expenses=150, savings=400,
                     fixed_social_activities=500, fixed_savings=400)
        pending, _ = say(state, "add more to savings from social activities")
        declined, _ = say(pending, "I'd rather leave that amount alone", "no")
        self.assertIsNone(declined["pending_split_change"])
        self.assertEqual(values(declined), values(state))
        changed, _ = say(pending, "put exactly 300 euros into savings", "no")
        self.assertEqual(changed["savings"], 300)
        self.assertEqual(changed["review_result"], "adjust")

    def test_refusal_routing_and_cancellation_guard(self):
        from piggybank_nlu.split_rules import decline_pending_change
        for reply in ("no, leave it as it is", "no, keep the current split", "please don't change it"):
            self.assertTrue(decline_pending_change(reply))
            msg = FakeMessage(reply)
            msg.set("intent", {"name": "request_budget_edit", "confidence": 0.99})
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("intent")["name"], "simple_budget_answer")
            self.assertTrue(any(e["entity"] == "simple_budget_review" for e in msg.get("entities")))
            pending = dict(initial(), pending_split_change={"kind": "release"})
            redirected, _ = run(a.ActionPrepareBudgetEdit, pending, reply)
            self.assertTrue(redirected["adjustment_redirect"])
            guarded, _ = run(a.ActionAuthorizeCancellation, pending, reply)
            self.assertFalse(guarded["cancel_authorized"])
            self.assertIsNone(guarded["pending_split_change"])
            self.assertEqual(guarded["review_phase"], "review")
            self.assertEqual(values(guarded), values(pending))
        for reply in ("no, change rent to 500", "no, add more for savings",
                      "yes, change it", "keep it", "cancel the budget",
                      "no, leave it as it is and change rent"):
            self.assertFalse(decline_pending_change(reply))

    def test_permission_requires_named_category_when_more_than_one_lock_is_eligible(self):
        state = dict(initial(), social_activities=100, unexpected_expenses=550, savings=400,
                     fixed_unexpected_expenses=550, fixed_savings=400)
        pending, _ = say(state, "put exactly 500 euros into social activities")
        self.assertEqual(len(pending["pending_split_change"]["eligible"]), 2)
        unchanged, _ = say(pending, "yes you may change the amount")
        self.assertEqual(values(unchanged), values(state))
        self.assertEqual(unchanged["review_result"], "retry")
        self.assertIsNotNone(unchanged["pending_split_change"])

    def test_permission_never_applies_a_stale_transfer(self):
        state = dict(initial(), social_activities=500, unexpected_expenses=150, savings=400,
                     fixed_social_activities=500, fixed_savings=400)
        pending, _ = say(state, "add more to savings from social activities")
        changed = dict(pending, social_activities=490, unexpected_expenses=160, fixed_social_activities=490)
        updated, _ = say(changed, "yes")
        self.assertEqual(values(updated), values(changed))
        self.assertIsNone(updated["pending_split_change"])

    def test_permission_routing_and_complete_ordinal_priority_request(self):
        from piggybank_nlu.split_rules import permission_reply
        self.assertEqual(split_request("prioritize social activities first and savings second"),
                         "rank:social_activities>savings")
        for text in ("yes you may change the amount", "sure, change it", "you can adjust that amount"):
            self.assertTrue(permission_reply(text))
            msg = FakeMessage(text)
            msg.set("intent", {"name": "request_budget_edit", "confidence": 0.99})
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("intent")["name"], "simple_budget_answer")
            self.assertTrue(any(e["entity"] == "simple_budget_review" for e in msg.get("entities")))
            state, _ = run(a.ActionPrepareBudgetEdit, {"budget_stage": "reviewing", "pending_split_change": {"kind": "release"}}, text)
            self.assertTrue(state["adjustment_redirect"])
        for text in ("no, don't change it", "yes but change rent to 500", "can you change it?"):
            self.assertFalse(permission_reply(text))

    def test_comparison_cannot_increase_the_wrong_category(self):
        state = dict(initial(), social_activities=320, unexpected_expenses=330, savings=400, fixed_savings=400)
        state, _ = say(state, "more for social activities, not more than unexpected expenses")
        self.assertGreater(state["social_activities"], 320)
        self.assertLessEqual(state["social_activities"], state["unexpected_expenses"])
        self.assertEqual(state["savings"], 400)
        self.assert_valid(state)

    def test_randomized_invariants(self):
        rng = random.Random(18)
        successes = 0
        for _ in range(1000):
            total = rng.randint(1, 200000)
            a1 = rng.randint(0, total)
            a2 = rng.randint(0, total - a1)
            current = dict(zip(CATEGORIES, (a1, a2, total-a1-a2)))
            fixed = {key: current[key] for key in CATEGORIES if rng.random() < 0.4}
            order = rng.sample(list(CATEGORIES), rng.randint(0, 3))
            key = rng.choice(CATEGORIES)
            cmd = rng.choice([f"{key}=more_small", f"{key}=less", f"{key}=more_large",
                              f"{key}={rng.randint(0,total)//100}", f"rank:{key}", "release_all",
                              f"release_all|{key}=more", f"rankpos:2:{key}"])
            try:
                result, locks, _, rank = adjust_with_preferences(total, current, cmd, fixed, [], order)
            except ValueError:
                continue
            successes += 1
            self.assertEqual(sum(result.values()), total)
            self.assertTrue(all(v >= 0 and isinstance(v, int) for v in result.values()))
            self.assertTrue(all(result[k] == v for k,v in locks.items()))
            self.assertTrue(all(result[k] == v for k,v in fixed.items()
                                if k != key and "release_all" not in cmd))
        self.assertGreater(successes, 500)
