import unittest
from actions import actions as a
from piggybank_nlu.budget_rules import confirmation, explicit_split_request, zero_edit, generic_edit
from piggybank_nlu.view_rules import is_explicit_budget_lookup
from test_budget_runtime import run
from test_budget_view_router import FakeMessage, ExplicitBudgetViewRouter


class BudgetPolishTests(unittest.TestCase):
    def test_zero_correction_during_collection(self):
        slots = {"budget_question": "groceries", "insurance": "15", "budget_input": "0"}
        updated, _ = run(a.ActionStoreBudgetInput, slots, "i dont pay insurance")
        self.assertEqual(updated["insurance"], "0")
        self.assertEqual(updated["budget_question"], "groceries")
        self.assertIsNone(updated["budget_input"])

    def test_zero_edit_review(self):
        for text in ("i dont pay insurance, can you change it?",
                     "update insurance because i dont pay anything for it"):
            self.assertEqual(zero_edit(text), "insurance")
            updated, _ = run(a.ActionPrepareBudgetEdit, {"budget_stage": "reviewing"}, text)
            self.assertEqual(updated["edit_budget_field"], "insurance")
            self.assertEqual(updated["edit_budget_amount"], "0")

    def test_confirmation_with_politeness_not_negation(self):
        for text in ("it looks fine to me", "thank you, it looks right", "Okay, that looks good"):
            self.assertTrue(confirmation(text))
            updated, _ = run(a.ActionInterpretReviewReply, {"review_phase": "review", "budget_review_reply": "invalid"}, text)
            self.assertEqual(updated["review_result"], "save")
        for text in ("it looks good but don't save", "not sure", "okay, that looks good except the rent", "don't save it yet"):
            self.assertFalse(confirmation(text))
            updated, _ = run(a.ActionInterpretReviewReply, {"review_phase": "review", "budget_review_reply": "save"}, text)
            self.assertNotEqual(updated["review_result"], "save")

    def test_exact_amount_with_actual_prefix(self):
        for text in ("Actually, put exactly 200 euros into savings", "can you put 200 for savings?", "make savings 200"):
            self.assertEqual(explicit_split_request(text), "savings=200")
            updated, _ = run(a.ActionInterpretReviewReply, {"review_phase": "review", "remaining_budget": 385}, text)
            self.assertEqual(updated["budget_adjustment_request"], "savings=200")

    def test_impossible_amount_explains_available_money(self):
        slots = {"remaining_budget": 385, "savings": 173.25, "social_activities": 77,
                 "unexpected_expenses": 134.75, "budget_preferences": ["savings", "unexpected_expenses"],
                 "budget_priority_order": ["savings", "unexpected_expenses"],
                 "budget_adjustment_request": "release_all|savings=400"}
        new, messages = run(a.ActionAdjustBudget, slots)
        self.assertEqual(new, slots)
        self.assertIn("€385.00", messages[0]["text"])
        self.assertIn("€400.00", messages[0]["text"])

    def test_release_then_rank(self):
        request = explicit_split_request("forget the 200 euros for savings, just prioritize it above the rest")
        self.assertEqual(request, "savings=flexible|rank:savings")
        slots = {"remaining_budget": 1185, "savings": 200, "fixed_savings": 200,
                 "social_activities": 267.54, "unexpected_expenses": 717.46,
                 "budget_preferences": ["savings", "unexpected_expenses"],
                 "budget_priority_order": ["savings", "unexpected_expenses"],
                 "budget_adjustment_request": request}
        new, _ = run(a.ActionAdjustBudget, slots)
        self.assertIsNone(new["fixed_savings"])
        self.assertGreater(new["savings"], new["unexpected_expenses"])
        self.assertGreater(new["savings"], new["social_activities"])
        self.assertEqual(sum(a.to_cents(new[k]) for k in a.CATEGORIES), 118500)

    def test_release_all_and_set(self):
        self.assertEqual(explicit_split_request("make them all flexible and put 300 euros into savings"), "release_all|savings=300")
        updated, fixed, _, _ = a.adjust_with_preferences(
            38500, dict(savings=20000, social_activities=5025, unexpected_expenses=13475),
            "release_all|savings=300", {"savings": 20000, "unexpected_expenses": 13475}, [], [])
        self.assertEqual(fixed, {"savings": 30000})
        self.assertEqual(sum(updated.values()), 38500)

    def test_feasible_rank_near_exact_boundary(self):
        ordered = ["savings", "unexpected_expenses", "social_activities"]
        result = a.ranked_allocation(100000, ordered, {"social_activities": 32000},
                                     {"savings": 30000, "unexpected_expenses": 38000, "social_activities": 32000})
        self.assertEqual(result["social_activities"], 32000)
        self.assertEqual(sum(result.values()), 100000)
        self.assertTrue(a.rank_satisfied(result, ordered))

    def test_edit_saved_budget(self):
        slots = dict(monthly_income="1000", rent="400", insurance="15", groceries="200",
                     budget_saved=True, remaining_budget=385)
        for text in ("can i change my budget?", "modify budget"):
            self.assertTrue(generic_edit(text))
            new, _ = run(a.ActionPrepareBudgetEdit, slots, text)
            self.assertEqual(new["budget_edit_outcome"], "open_review")
        new, _ = run(a.ActionPrepareBudgetEdit, slots, "can you put 230 for savings?")
        self.assertEqual(new["budget_edit_outcome"], "adjust_start")
        self.assertEqual(new["budget_adjustment_request"], "savings=230")
        self.assertEqual(new["budget_stage"], "reviewing")

    def test_overwrite_requires_positive_user_text(self):
        original = {"budget_saved": True, "monthly_income": "1000", "rent": "300"}
        for text, expected in (("tes", "retry"), ("no", "keep"), ("yes", "replace"),
                               ("yes but don't replace", "retry"), ("nevermind", "keep")):
            new, _ = run(a.ActionCheckReplaceBudget, original, text)
            self.assertEqual(new["replace_budget_decision"], expected)
            self.assertEqual(new["monthly_income"], "1000")
            self.assertTrue(new["budget_saved"])

    def test_followup_view_rules(self):
        for text, expected in (("and my income?", "income"), ("and my split", "split"),
                               ("how much am i saving?", "savings"), ("what are my savings exactly?", "savings")):
            self.assertTrue(is_explicit_budget_lookup(text))
            self.assertEqual(a.direct_view_request(text), expected)
        for text in ("can i change my budget?", "can you put 230 for savings?", "actually round my insurance to 15"):
            msg = FakeMessage(text)
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("intent")["name"], "request_budget_edit")

    def test_no_allocations_when_budget_negative(self):
        slots = dict(monthly_income="10", rent="300", insurance="100", groceries="300",
                     remaining_budget=-690, budget_view_request="savings")
        _, messages = run(a.ActionViewBudget, slots, "what are my savings exactly?")
        self.assertIn("€0.00", messages[0]["text"])
        self.assertIn("no money available", messages[0]["text"])
        updated, messages = run(a.ActionInterpretReviewReply, dict(slots, review_phase="adjust"), "make savings 300")
        self.assertEqual(updated["review_result"], "retry")
        self.assertIn("no remaining money", messages[0]["text"])

    def test_actual_zero_correction_word_order_variants(self):
        for text in ("i dont pay insurance actually", "i don't pay insurance actually",
                     "i actually don't pay for insurance", "actually, i do not pay for insurance"):
            with self.subTest(text=text):
                self.assertEqual(zero_edit(text), "insurance")
                message = FakeMessage(text)
                ExplicitBudgetViewRouter().process([message])
                self.assertEqual(message.get("intent")["name"], "request_budget_edit")
                slots = {"budget_stage": "collecting", "budget_question": "groceries", "insurance": "20"}
                prepared, _ = run(a.ActionPrepareBudgetEdit, slots, text)
                updated, _ = run(a.ActionApplyBudgetEdit, prepared, text)
                self.assertEqual(updated["insurance"], "0")
                self.assertEqual(updated["budget_question"], "groceries")
        for text in ("maybe i don't pay insurance", "i don't pay insurance actually i pay 20",
                     "i don't pay insurance yet", "i don't pay 100 for insurance"):
            self.assertIsNone(zero_edit(text))

    def test_create_request_cannot_become_amount_or_review_confirmation(self):
        for text in ("create budget", "I want to create a budget", "create a new budget"):
            msg = FakeMessage(text)
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("intent")["name"], "request_budget_create")
            slots = dict(budget_question="groceries", budget_stage="collecting", budget_input="300", rent="400")
            new, messages = run(a.ActionStoreBudgetInput, slots, text)
            self.assertNotIn("groceries", new)
            self.assertEqual(new["rent"], "400")
            self.assertEqual(messages[0]["response"], "utter_budget_draft_in_progress")
            new, messages = run(a.ActionInterpretReviewReply, dict(budget_stage="reviewing", review_phase="review",
                                     budget_review_reply="save", remaining_budget=700), text)
            self.assertEqual(new["review_result"], "retry")
            self.assertEqual(messages[0]["response"], "utter_budget_draft_in_progress")

    def test_active_draft_guard_precedes_saved_budget_replacement(self):
        import yaml
        from pathlib import Path
        flows = yaml.safe_load((Path(__file__).resolve().parents[1] / "data/flows.yml").read_text())["flows"]
        steps = flows["create_budget"]["steps"]
        self.assertEqual(steps[0]["next"][0]["then"], "draft_in_progress")
        self.assertIn('slots.budget_stage is "reviewing"', steps[0]["next"][0]["if"])
        self.assertEqual(steps[0]["next"][1]["then"], "ask_replace")
        draft_step = next(step for step in steps if step.get("id") == "draft_in_progress")
        self.assertEqual(draft_step["next"], "END")

    def test_unallocated_budget_can_start_split_later(self):
        slots = dict(monthly_income="3000", rent="30", insurance="0", groceries="30",
                     budget_saved=True, remaining_budget=2940)
        _, messages = run(a.ActionViewBudget, slots, "show me my budget")
        self.assertIn("€2,940.00 hasn't been allocated yet", messages[0]["text"])
        self.assertIn("set up my split", messages[0]["text"])
        for text in ("ok let's set them then", "set up my split"):
            msg = FakeMessage(text)
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("intent")["name"], "request_budget_edit")
            new, _ = run(a.ActionPrepareBudgetEdit, slots, text)
            self.assertEqual(new["budget_edit_outcome"], "start")
            self.assertEqual(new["budget_stage"], "reviewing")
            self.assertNotIn("savings", new)
        new, _ = run(a.ActionPrepareBudgetEdit, dict(slots, monthly_income="10"), "ok let's set them then")
        self.assertTrue(new["adjustment_redirect"])
        self.assertNotIn("budget_edit_outcome", new)

    def test_repeated_confirmation_remains_safe(self):
        for text in ("i said keep", "i said keep it", "i said save it"):
            new, _ = run(a.ActionInterpretReviewReply, dict(review_phase="review", budget_review_reply="invalid"), text)
            self.assertEqual(new["review_result"], "save")
        new, _ = run(a.ActionInterpretReviewReply, dict(review_phase="review", budget_review_reply="save"), "i said keep it but don't save")
        self.assertNotEqual(new["review_result"], "save")

    def test_unseen_yes_typos_prompt_but_do_not_commit(self):
        from piggybank_nlu.budget_rules import possible_confirmation_typo
        # The algorithm covers substitutions, insertions, deletions and
        # transpositions, including unseen variants, not a list of typos.
        for text in ("bes", "tes", "ues", "yss", "yse", "yess", "ys", "y es"):
            with self.subTest(text=text):
                self.assertTrue(possible_confirmation_typo(text))
                message = FakeMessage(text)
                ExplicitBudgetViewRouter().process([message])
                self.assertEqual(message.get("intent")["name"], "simple_budget_answer")
                self.assertEqual(message.get("entities")[0]["value"], text)
                for phase in ("suggestion", "review"):
                    new, messages = run(a.ActionInterpretReviewReply, dict(
                        budget_stage="reviewing", review_phase=phase, budget_review_reply="cancel", remaining_budget=550), text)
                    self.assertEqual(new["review_result"], "retry")
                    self.assertIn("Did you mean yes?", messages[0]["text"])
                new, messages = run(a.ActionAuthorizeCancellation, {"budget_stage": "reviewing"}, text)
                self.assertFalse(new["cancel_authorized"])
                self.assertIn("Did you mean yes?", messages[0]["text"])
        for text in ("no", "cancel", "maybe", "yes", "yeah", "yep", "yup", "300", "yes but don't save", "insurance"):
            self.assertFalse(possible_confirmation_typo(text))

    def test_natural_affirmatives_respect_active_question(self):
        for text in ("yeah", "yep", "yup", "yea", "yes"):
            for phase, expected in (("suggestion", "suggest"), ("review", "save"), ("adjust", "save")):
                new, _ = run(a.ActionInterpretReviewReply, dict(
                    budget_stage="reviewing", review_phase=phase, budget_review_reply="invalid", remaining_budget=550), text)
                self.assertEqual(new["review_result"], expected)
            new, _ = run(a.ActionCheckReplaceBudget, {"budget_saved": True}, text)
            self.assertEqual(new["replace_budget_decision"], "replace")
        new, _ = run(a.ActionInterpretReviewReply, dict(review_phase="review", budget_review_reply="save"), "yeah but don't save")
        self.assertNotEqual(new["review_result"], "save")
        new, _ = run(a.ActionInterpretReviewReply, dict(review_phase="review", budget_review_reply="save"), "yes?")
        self.assertNotEqual(new["review_result"], "save")

    def test_cancellation_requires_unambiguous_user_words(self):
        for text in ("cancel the budget", "cancel my draft", "please cancel the budget"):
            new, _ = run(a.ActionAuthorizeCancellation, {"budget_stage": "reviewing"}, text)
            self.assertTrue(new["cancel_authorized"])
        for text in ("don't cancel the budget", "cancel the budget?", "can you cancel later", "bes", "xyz"):
            new, messages = run(a.ActionAuthorizeCancellation, {"budget_stage": "reviewing"}, text)
            self.assertFalse(new["cancel_authorized"])
            self.assertNotIn("cancellation", messages[0]["text"])

    def test_zero_edit_with_third_party_reason(self):
        text = "wait, actually I don't pay for insurance because my parents cover it"
        self.assertEqual(zero_edit(text), "insurance")
        message = FakeMessage(text)
        ExplicitBudgetViewRouter().process([message])
        self.assertEqual(message.get("intent")["name"], "request_budget_edit")
        new, _ = run(a.ActionPrepareBudgetEdit, {"budget_stage": "collecting"}, text)
        self.assertEqual(new["edit_budget_field"], "insurance")
        self.assertEqual(new["edit_budget_amount"], "0")
        for text in ("I don't pay insurance because my parents cover it but I pay 20",
                     "I don't pay insurance yet", "maybe my parents cover it"):
            self.assertIsNone(zero_edit(text))

    def test_zero_amount_when_edit_field_already_selected(self):
        from piggybank_nlu.budget_rules import bare_zero_reply
        for text in ("nothing", "zero", "no cost", "I pay nothing", "I don't pay anything for it"):
            self.assertTrue(bare_zero_reply(text))
            message = FakeMessage(text)
            ExplicitBudgetViewRouter().process([message])
            self.assertIn({"entity": "zero_budget_amount", "value": "0"},
                          [{k:e[k] for k in ("entity","value")} for e in message.get("entities")])
            new, _ = run(a.ActionApplyBudgetEdit, dict(
                budget_stage="collecting", budget_question="groceries",
                edit_budget_field="insurance", edit_budget_amount=text, insurance="20"), text)
            self.assertEqual(new["insurance"], "0")
            self.assertEqual(new["budget_question"], "groceries")

    def test_contextual_split_variants(self):
        from piggybank_nlu.budget_rules import allocation_setup_request
        for text in ("ok then split them", "okay, divide those", "let's set up the split"):
            self.assertTrue(allocation_setup_request(text))
            msg = FakeMessage(text)
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("intent")["name"], "request_budget_edit")
        self.assertIsNone(allocation_setup_request("do not split them"))

    def test_direct_cost_corrections_with_alternate_word_order(self):
        from piggybank_nlu.budget_rules import parse_base_edit
        for text, expected in (
            ("put rent as 250 euros", "250"),
            ("well sometimes i pay rent, so just put it down as 250", "250"),
            ("well sometimes i pay rent, so just put it down as 2500", "2500"),
            ("set my monthly rent at 350", "350"),
        ):
            self.assertEqual(parse_base_edit(text), ("rent", expected))
            msg = FakeMessage(text)
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("intent")["name"], "request_budget_edit")
            new, _ = run(a.ActionPrepareBudgetEdit, {"budget_stage": "reviewing"}, text)
            self.assertEqual(new["edit_budget_field"], "rent")
            self.assertEqual(new["edit_budget_amount"], expected)
        # No guess from an irregular-payment statement.
        self.assertEqual(parse_base_edit("well sometimes i pay rent 250"), ("rent", None))
        for text in ("what is my rent 250", "don't put rent as 250", "change rent to 250 dollars",
                     "change rent to 250 per week"):
            self.assertIsNone(parse_base_edit(text))

    def test_negative_amount_does_not_lose_minus_sign(self):
        for text in ("-3", "−3", "minus 3", "negative 3"):
            msg = FakeMessage(text)
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("entities")[0]["value"], "negative")
            new, messages = run(a.ActionStoreBudgetInput, {"budget_question": "groceries", "budget_input": "3"}, text)
            self.assertNotIn("groceries", new)
            self.assertEqual(messages[0]["response"], "utter_negative_budget_amount")
            new, messages = run(a.ActionApplyBudgetEdit, {"budget_stage": "reviewing", "edit_budget_field": "rent", "edit_budget_amount": "3"}, text)
            self.assertNotIn("rent", new)
            self.assertEqual(messages[0]["response"], "utter_negative_budget_amount")

    def test_split_edit_routes_to_allocation_review(self):
        slots = dict(monthly_income="2000", rent="1300", insurance="0", groceries="300",
                     remaining_budget=400, budget_saved=True, social_activities=160,
                     unexpected_expenses=140, savings=100)
        for text in ("i want to change my split", "I want to change my budget split", "adjust my allocations"):
            msg = FakeMessage(text)
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("intent")["name"], "request_budget_edit")
            new, _ = run(a.ActionPrepareBudgetEdit, slots, text)
            self.assertEqual(new["budget_edit_outcome"], "open_split")
            self.assertEqual(new["budget_stage"], "reviewing")
            self.assertNotIn("edit_budget_amount", new)
        msg = FakeMessage("my split")
        ExplicitBudgetViewRouter().process([msg])
        self.assertEqual(msg.get("entities")[0]["value"], "split")
        new, _ = run(a.ActionOpenSplitEdit, dict(slots, edit_budget_field="split"), "my split")
        self.assertEqual(new["budget_edit_outcome"], "open_split")

    def test_natural_composite_confirmations(self):
        for text in ("yeah, looks good", "sure, that looks right", "I'm happy with this budget",
                     "that's fine", "yes this looks good", "that sounds good"):
            self.assertTrue(confirmation(text))
            msg = FakeMessage(text)
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("intent")["name"], "simple_budget_answer")
            new, _ = run(a.ActionInterpretReviewReply, {"review_phase": "review", "budget_review_reply": "invalid"}, text)
            self.assertEqual(new["review_result"], "save")
            new, _ = run(a.ActionInterpretReviewReply, {"review_phase": "suggestion", "budget_review_reply": "invalid"}, text)
            self.assertEqual(new["review_result"], "suggest")
        for text in ("yeah looks good but don't save", "sounds good if rent changes", "that's fine?"):
            self.assertFalse(confirmation(text))
            new, _ = run(a.ActionInterpretReviewReply, {"review_phase": "review", "budget_review_reply": "save"}, text)
            self.assertNotEqual(new["review_result"], "save")
        _, messages = run(a.ActionAskBudgetReviewReply, {"review_phase": "review", "remaining_budget": 400})
        self.assertEqual(messages[0]["text"], "Would you like to save this budget, or change something first?")

    def test_see_my_split_routes_to_view(self):
        for text in ("i want to see my split", "i want to see my budget split", "i would like to view my split"):
            self.assertTrue(is_explicit_budget_lookup(text))
            self.assertEqual(a.direct_view_request(text), "split")

    def test_foreign_currency_cannot_be_silently_normalized(self):
        for text in ("200 ron", "400 yen", "100 dollars"):
            new, _ = run(a.ActionStoreBudgetInput, {"budget_question": "rent", "budget_input": "200"}, text)
            self.assertNotIn("rent", new)

    def test_complete_amounts_override_wrong_intent_and_raw_entities(self):
        from piggybank_nlu.budget_rules import standalone_amount
        for text, expected in (
            ("around 400 euros", "400"), ("500 i said", "500"),
            ("it is 500 euros", "500"), ("roughly €466,50 monthly", "466.50"),
            ("umm about 400", "400"), ("1800", "1800"), ("2000 ron", "invalid"),
            ("500 per week", "invalid"), ("500 a year", "invalid"), ("-100", "negative"),
        ):
            self.assertEqual(standalone_amount(text), expected)
            msg = FakeMessage(text)
            msg.set("intent", {"name": "request_budget_edit", "confidence": 0.99})
            msg.set("entities", [{"entity":"simple_budget_amount", "value":text}])
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("intent")["name"], "simple_budget_answer")
            self.assertEqual([e["value"] for e in msg.get("entities")], [expected])
        for text in ("put rent as 500 euros", "what is 500 euros?", "500 or 600", "change my split"):
            self.assertIsNone(standalone_amount(text))

    def test_positive_amount_after_negative_in_both_flows(self):
        new, _ = run(a.ActionStoreBudgetInput, {"budget_question":"rent", "budget_input":"negative"}, "Around 400 euros")
        self.assertEqual(new["rent"], "400")
        self.assertEqual(new["budget_question"], "insurance")
        slots = {"budget_stage":"reviewing", "edit_budget_field":"income", "edit_budget_amount":"negative"}
        new, _ = run(a.ActionApplyBudgetEdit, slots, "1800")
        self.assertEqual(new["monthly_income"], "1800")
        new, _ = run(a.ActionApplyBudgetEdit, slots, "2000 ron")
        self.assertNotIn("monthly_income", new)
        new, _ = run(a.ActionPrepareBudgetEdit, {"budget_stage":"collecting", "budget_question":"rent"}, "around 400 euros")
        self.assertTrue(new["adjustment_redirect"])
        self.assertEqual(new["budget_input"], "400")
        self.assertNotIn("edit_budget_field", new)

    def test_explicit_correction_has_field_and_amount_instead_of_wrong_collect(self):
        for text, field, amount in (
            ("actually my income is 1500", "income", "1500"),
            ("Actually my parents pay for my insurance, so i dont pay anything for it", "insurance", "0"),
            ("Sometimes I pay more for rent, so just put it down as 450", "rent", "450"),
            ("put rent as 500 euros", "rent", "500"),
        ):
            msg = FakeMessage(text)
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("intent")["name"], "request_budget_edit")
            entities = {e["entity"]: e["value"] for e in msg.get("entities")}
            self.assertEqual(entities["explicit_edit_field"], field)
            self.assertEqual(entities["explicit_edit_amount"], amount)
            self.assertNotIn("canonical_budget_amount", entities)
            new, _ = run(a.ActionPrepareBudgetEdit, {"budget_stage":"reviewing"}, text)
            self.assertEqual(new["edit_budget_field"], field)
            self.assertEqual(new["edit_budget_amount"], amount)

    def test_contracted_request_prefix(self):
        for text in ("i'd like to change my budget split", "I’d like to adjust my allocations", "I'd like to edit my split"):
            msg = FakeMessage(text)
            ExplicitBudgetViewRouter().process([msg])
            self.assertEqual(msg.get("intent")["name"], "request_budget_edit")
            self.assertEqual(msg.get("entities")[0]["value"], "split")
        self.assertTrue(is_explicit_budget_lookup("I'd like to see my split"))


if __name__ == "__main__":
    unittest.main()
