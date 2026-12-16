import re
from decimal import Decimal
from itertools import permutations
from typing import List, Optional
from rasa_sdk import Action
from rasa_sdk.events import SlotSet
from piggybank_nlu.budget_rules import (
    confirmation, zero_edit, generic_edit, explicit_split_request,
    FOREIGN_OR_PERIOD, create_budget_request, allocation_setup_request,
    affirmative_reply, possible_confirmation_typo, bare_zero_reply,
    parse_base_edit, generic_split_edit, negative_amount_reply, standalone_amount,
)


BUDGET_FIELDS = ("monthly_income", "rent", "insurance", "groceries")
CATEGORIES = ("social_activities", "unexpected_expenses", "savings")
DEFAULT_WEIGHTS = dict(zip(CATEGORIES, (40, 35, 25)))
AMOUNT_PATTERN = re.compile(r"[0-9]+(?:\.[0-9]{1,2})?")

VIEW_ITEMS = {
    "income": ("monthly_income", "Monthly income"),
    "rent": ("rent", "Rent"),
    "insurance": ("insurance", "Insurance"),
    "groceries": ("groceries", "Groceries"),
    "total_expenses": (None, "Total expenses"),
    "remaining": (None, "Remaining budget"),
    "social_activities": ("social_activities", "Social activities"),
    "unexpected_expenses": ("unexpected_expenses", "Unexpected expenses"),
    "savings": ("savings", "Savings"),}
VIEW_GROUPS = {
    "split": list(CATEGORIES),
    "all": list(VIEW_ITEMS),
    "expenses": ["rent", "insurance", "groceries", "total_expenses"],}

def euros(cents):
    whole, fraction = divmod(abs(cents), 100)
    sign = "-" if cents < 0 else ""
    return f"{sign}€{whole:,}.{fraction:02d}"


def to_cents(value):
    return int(Decimal(str(value)) * 100)


def valid_amount(value):
    return isinstance(value, str) and AMOUNT_PATTERN.fullmatch(value) is not None


def get_budget_amounts(tracker):
    return {field: tracker.get_slot(field) for field in BUDGET_FIELDS}


def budget_totals(amounts):
    if not all(valid_amount(value) for value in amounts.values()):
        return None

    expenses = sum(to_cents(amounts[field]) for field in BUDGET_FIELDS[1:])
    remaining = to_cents(amounts["monthly_income"]) - expenses
    return expenses, remaining


def split_by_weight(total, weights):
    weight_total = sum(weights.values())
    if weight_total == 0:
        weights = dict.fromkeys(weights, 1)
        weight_total = len(weights)

    split = {
        category: total * weight // weight_total
        for category, weight in weights.items()
    }
    last_category = next(reversed(split))
    split[last_category] += total - sum(split.values())
    return split


def split_events(split):
    return [SlotSet(category, split[category] / 100) for category in CATEGORIES]


def adjust_allocations(total, current, request, previous_fixed, max_increment=None):

    fixed = previous_fixed.copy()
    increase = []
    seen = set()

    for item in request.split("|"):
        category, _, value = item.partition("=")
        category, value = category.strip(), value.strip()

        if category not in CATEGORIES or category in seen:
            raise ValueError("Please name each category you want to change once.")

        seen.add(category)

        if value == "more":
            fixed.pop(category, None)
            increase.append(category)
        elif value == "flexible":
            fixed.pop(category, None)
        elif valid_amount(value):
            fixed[category] = to_cents(value)
        else:
            raise ValueError(
                "Give an exact amount, ask for more, or say which amount can change."
            )

    flexible = [
        category for category in CATEGORIES
        if category not in fixed and category not in increase
    ]
    available = total - sum(fixed.values()) - sum(current[key] for key in increase)

    if available < len(increase):
        if fixed:
            raise ValueError(
                "There isn't enough room for that change with the current exact "
                "amounts. You can tell me which amount I can change, for example "
                "'forget the fixed amount for savings and put more toward social activities.'"
            )
        raise ValueError(
            "There isn't enough money left for those changes. Try a smaller amount."
        )

    updated = fixed.copy()

    if increase:
        extra = available
        if flexible:
            extra = min(extra, (max_increment if max_increment is not None else max(1, total // 10)) * len(increase))

        increment, leftover = divmod(extra, len(increase))
        for index, category in enumerate(increase):
            updated[category] = current[category] + increment + (index < leftover)
        available -= extra

    if flexible:
        updated.update(
            split_by_weight(available, {category: current[category] for category in flexible})
        )
    elif available:
        raise ValueError(f"The three amounts need to add up to {euros(total)}.")

    return updated, fixed


# Only Python actions write financial amounts. The transient input slot
# can be filled from an exact NLU match or from CALM's LLM interpretation.
FIELD_QUESTIONS = {
    "monthly_income": "utter_ask_monthly_income",
    "rent": "utter_ask_rent",
    "insurance": "utter_ask_insurance",
    "groceries": "utter_ask_groceries",
}
FIELD_RECEIVED = {
    "monthly_income": "utter_budget_income_received",
    "rent": "utter_budget_rent_received",
    "insurance": "utter_budget_insurance_received",
    "groceries": "utter_budget_groceries_received",
}
SNAPSHOT_FIELDS = (*BUDGET_FIELDS, "total_expenses", "remaining_budget",
                   *CATEGORIES, *(f"fixed_{key}" for key in CATEGORIES), "budget_preferences", "budget_priority_order")


CANCEL_REPLIES = {"cancel", "never mind", "nevermind", "forget it", "stop", "cancel this budget",
                  "discard this budget", "discard my draft", "cancel budget", "stop creating this budget",
                  "i want to cancel", "please cancel", "cancel please", "let's cancel",
                  "discard my budget draft", "forget this budget", "cancel the budget",
                  "cancel my budget", "cancel the draft", "cancel this draft",
                  "cancel my draft", "cancel the current budget", "please cancel the budget"}


def explicit_cancel(text):
    # A model prediction never authorizes erasing a draft.
    return normalize_review(text) in CANCEL_REPLIES
ZERO_PATTERN = re.compile(r"(?:zero|nothing|no cost|(?:i )?(?:do not|don'?t) pay(?: (?:anything|for))?(?: for)?(?: (?:my )?(rent|insurance|groceries))?)", re.I)


def normalize_amount(value):
    text = str(value if value is not None else "").strip().lower().rstrip(".!")
    if ZERO_PATTERN.fullmatch(text.rstrip(".!")):
        return "0"
    text = re.sub(r"^(?:about|around|approximately)\s+", "", text)
    text = re.sub(r"^€\s*", "", text)
    text = re.sub(r"\s+max$", "", text)
    text = re.sub(r"\s*(?:euros?|€)$", "", text).strip().replace(",", ".")
    return text if valid_amount(text) else None


def normalize_review(value):
    return re.sub(r"\s+", " ", re.sub(r"[.!]+$", "", str(value or "").strip().lower().replace("’", "'")).strip())


KEEP_REPLIES = {"yes", "yes please", "sure", "keep", "keep it", "keep this split",
                "keep the split", "yes keep it", "yes, keep it",
                "yes keep this split", "yes, keep this split",
                "yes keep the split", "yes, keep the split",
                "looks good", "that's fine", "save", "save it", "save my budget",
                "i want to keep this split", "yes keep this ok", "it looks ok", "it looks okay",
                "looks ok", "looks okay", "it looks good", "that looks good",
                "that works", "that works for me", "works for me", "i'm happy with that",
                "im happy with that", "i am happy with that", "let's keep it like this",
                "lets keep it like this", "yes that's perfect", "yes, that's perfect",
                "i'm fine with these amounts", "i am fine with these amounts",
                "perfect", "sounds good", "keep it like this", "keep this budget",
                "it looks right", "looks right", "ok it looks right", "okay it looks right",
                "ok, it looks right", "okay, it looks right", "yes it looks right",
                "yes, it looks right", "everything looks right", "everything looks good",
                "looks perfect", "that's perfect", "sure go ahead", "yes go ahead",
                "yes, go ahead", "go ahead", "that looks right", "i am happy with it",
                "i'm happy with it", "i said keep", "i said keep it", "i said save it"}
NO_REPLIES = {"no", "no thanks", "change", "actually no", "not now"}


class ActionCheckReplaceBudget(Action):
    def name(self):
        return "action_check_replace_budget"

    def run(self, dispatcher, tracker, domain):
        text = normalize_review(tracker.latest_message.get("text"))
        if explicit_cancel(text) or text in NO_REPLIES or text in {"keep existing", "keep my budget", "keep it"}:
            dispatcher.utter_message(text="No problem. Your existing budget is unchanged.")
            decision = "keep"
        elif affirmative_reply(text) or text in {"yes", "yes please", "sure", "replace it", "start a new budget", "create a new budget", "go ahead", "yes go ahead", "yes, go ahead"}:
            dispatcher.utter_message(text="Let's create a new draft. Your old budget will be kept until you save the new one.")
            decision = "replace"
        else:
            dispatcher.utter_message(text="Please say yes to start a new budget, or no to keep your current budget.")
            decision = "retry"
        return [SlotSet("replace_budget_decision", decision), SlotSet("replace_budget_reply", None)]


class ActionBeginBudget(Action):
    def name(self):
        return "action_begin_budget"

    def run(self, dispatcher, tracker, domain):
        # A new draft never overwrites the last confirmed snapshot.
        old = tracker.get_slot("saved_budget_snapshot")
        if not old and tracker.get_slot("budget_saved"):
            old = {key: tracker.get_slot(key) for key in SNAPSHOT_FIELDS}
        return [
            SlotSet("saved_budget_snapshot", old),
            *[SlotSet(key, None) for key in SNAPSHOT_FIELDS],
            SlotSet("budget_saved", False),
            SlotSet("budget_stage", "collecting"),
            SlotSet("budget_question", "monthly_income"),
            SlotSet("budget_input", None),
            SlotSet("budget_edit_outcome", None),
            SlotSet("review_result", None),
            SlotSet("review_phase", None),
            SlotSet("budget_exists", False),
        ]


class ActionAskBudgetInput(Action):
    def name(self):
        return "action_ask_budget_input"

    def run(self, dispatcher, tracker, domain):
        field = tracker.get_slot("budget_question")
        dispatcher.utter_message(response=FIELD_QUESTIONS.get(field, "utter_ask_monthly_income"))
        return []


class ActionStoreBudgetInput(Action):
    def name(self):
        return "action_store_budget_input"

    def run(self, dispatcher, tracker, domain):
        field = tracker.get_slot("budget_question")
        latest = normalize_review(tracker.latest_message.get("text"))
        if explicit_cancel(latest):
            return [SlotSet("budget_question", "cancelled"), SlotSet("budget_input", None)]
        if create_budget_request(latest):
            dispatcher.utter_message(response="utter_budget_draft_in_progress")
            return [SlotSet("budget_input", None)]
        zero = ZERO_PATTERN.fullmatch(latest)
        zero_field = zero_edit(latest) or (zero.group(1) if zero else None)
        if zero_field and zero_field != field:
            if tracker.get_slot(zero_field) is not None:
                dispatcher.utter_message(text=f"OK, I changed your monthly {zero_field} to €0.00.")
                return [SlotSet(zero_field, "0"), SlotSet("budget_input", None)]
            dispatcher.utter_message(text="Let's finish the current amount first. I'll ask about that expense next.")
            return [SlotSet("budget_input", None)]
        raw_amount = standalone_amount(tracker.latest_message.get("text"))
        if negative_amount_reply(latest) or (raw_amount if raw_amount is not None else tracker.get_slot("budget_input")) == "negative":
            dispatcher.utter_message(response="utter_negative_budget_amount")
            return [SlotSet("budget_input", None)]
        amount = normalize_amount(raw_amount if raw_amount is not None else tracker.get_slot("budget_input"))
        if (zero or zero_field == field) and field in BUDGET_FIELDS[1:]:
            amount = "0"
        if FOREIGN_OR_PERIOD.search(latest):
            amount = None
        if field not in BUDGET_FIELDS or amount is None:
            dispatcher.utter_message(text="Please enter one monthly amount in euros, such as 400 or 400.50.")
            return [SlotSet("budget_input", None)]
        labels = {"monthly_income": "monthly income", "rent": "monthly rent",
                  "insurance": "monthly insurance", "groceries": "monthly groceries"}
        if field == "groceries":
            dispatcher.utter_message(text=f"Got it. You spend {euros(to_cents(amount))} on groceries each month.")
        else:
            dispatcher.utter_message(text=f"Got it. Your {labels[field]} is {euros(to_cents(amount))}.")
        index = BUDGET_FIELDS.index(field) + 1
        next_field = next((key for key in BUDGET_FIELDS[index:]
                           if tracker.get_slot(key) is None), "done")
        return [SlotSet(field, amount), SlotSet("budget_question", next_field),
                SlotSet("budget_input", None)]


class ActionAskBudgetReviewReply(Action):
    def name(self):
        return "action_ask_budget_review_reply"

    def run(self, dispatcher, tracker, domain):
        phase = tracker.get_slot("review_phase")
        if phase == "suggestion":
            dispatcher.utter_message(response="utter_ask_wants_budget_suggestion")
        elif phase == "split_adjust":
            if tracker.get_slot("remaining_budget") is not None and tracker.get_slot("remaining_budget") <= 0:
                dispatcher.utter_message(text="There is no money available to split. Would you like to change your income or essential expenses, or save this budget as it is?")
            else:
                dispatcher.utter_message(text="How would you like to change your split between social activities, unexpected expenses and savings?")
        elif phase == "adjust":
            if tracker.get_slot("remaining_budget") is not None and tracker.get_slot("remaining_budget") <= 0:
                dispatcher.utter_message(text="Which income or essential expense would you like to correct? There is no money available to split. You can also save this budget as a record of your current situation.")
            else:
                dispatcher.utter_message(text="What would you like to change? We can adjust your income, expenses or how you divide your remaining money.")
        elif tracker.get_slot("remaining_budget") is not None and tracker.get_slot("remaining_budget") <= 0:
            dispatcher.utter_message(text="There is no money available to split. Would you like to correct an income or expense, or save this budget as it is?")
        else:
            dispatcher.utter_message(text="Would you like to save this budget, or change something first?")
        return []


class ActionInterpretReviewReply(Action):
    def name(self):
        return "action_interpret_review_reply"

    def run(self, dispatcher, tracker, domain):
        def result(value, phase=None, request=None):
            events = [SlotSet("review_result", value), SlotSet("budget_review_reply", None),
                      SlotSet("budget_adjustment_request", request)]
            if phase:
                events.append(SlotSet("review_phase", phase))
            return events

        if tracker.get_slot("budget_edit_outcome") == "restart":
            return result("restart")

        raw = normalize_review(tracker.get_slot("budget_review_reply"))
        phase = tracker.get_slot("review_phase")
        remaining = tracker.get_slot("remaining_budget")
        # Prefer exact direct text for small commands; otherwise use the
        # normalized CALM reply. Never accept internal restart as a user value.
        latest = normalize_review(tracker.latest_message.get("text"))
        if create_budget_request(latest):
            dispatcher.utter_message(response="utter_budget_draft_in_progress")
            return result("retry", phase)
        if generic_split_edit(latest):
            return result("retry", "split_adjust")
        if negative_amount_reply(latest):
            dispatcher.utter_message(response="utter_negative_budget_amount")
            return result("retry", phase)
        if allocation_setup_request(latest) and remaining is not None and remaining > 0 and not all(tracker.get_slot(key) is not None for key in CATEGORIES):
            return result("suggest", "review")
        recognized_confirmation = latest in KEEP_REPLIES or confirmation(latest) or affirmative_reply(latest)
        if recognized_confirmation:
            raw = "yes" if affirmative_reply(latest) or (phase == "suggestion" and confirmation(latest)) else ("save" if confirmation(latest) else latest)
        elif latest in NO_REPLIES or latest in {"suggest", "cancel"}:
            raw = latest
        if latest in {"don't save it yet", "do not save it yet", "not ready to save yet", "i'm not sure", "im not sure"}:
            dispatcher.utter_message(text="No problem. Your draft is unchanged. We can keep reviewing it.")
            return result("retry", phase)
        if explicit_cancel(latest):
            return result("cancel")
        if possible_confirmation_typo(latest):
            dispatcher.utter_message(text="Did you mean yes? Nothing has changed.")
            return result("retry", phase)
        zero_field = zero_edit(latest)
        if zero_field and tracker.get_slot(zero_field) is not None:
            dispatcher.utter_message(text=f"OK, I changed your monthly {zero_field} to €0.00.")
            return result("restart") + [SlotSet(zero_field, "0")]
        direct_adjustment = direct_adjustment_request(latest)
        if direct_adjustment:
            raw = direct_adjustment
        elif raw in CANCEL_REPLIES:
            dispatcher.utter_message(text="I didn't catch your reply. Nothing has changed. Please confirm or tell me what you would like to do.")
            return result("retry", phase)

        if phase == "suggestion":
            if raw in NO_REPLIES:
                dispatcher.utter_message(text="No problem. We can leave your remaining money unallocated.")
                return result("retry", "review")
            if raw in {"yes", "yes please", "sure", "suggest", "sure go ahead", "yes go ahead", "yes, go ahead", "go ahead"}:
                return result("suggest", "review")
            if raw in KEEP_REPLIES:
                if raw.startswith(("keep", "save", "i said keep", "i said save")):
                    dispatcher.utter_message(text="No problem. We can keep the budget without a suggested split.")
                    return result("retry", "review")
                return result("suggest", "review")
        elif raw in KEEP_REPLIES:
            # Final saving needs an explicit, recognizable confirmation.
            if not recognized_confirmation:
                dispatcher.utter_message(text="I'm not sure you meant to save the budget. Nothing has changed.")
                return result("retry", "review")
            return result("save")
        elif raw in NO_REPLIES:
            return result("retry", "split_adjust" if phase == "split_adjust" else "adjust")

        if raw == "suggest":
            if remaining is None or remaining <= 0:
                dispatcher.utter_message(text="There's no remaining money to divide. You can correct an income or expense, or save the budget as it is.")
                return result("retry", "adjust")
            if all(tracker.get_slot(key) is not None for key in CATEGORIES):
                return result("adjust", "review", "suggest")
            return result("suggest", "review")

        direct = re.fullmatch(r"(?:i want )?more (?:money )?for (savings|social activities|unexpected expenses)", raw)
        if direct:
            raw = direct.group(1).replace(" ", "_") + "=more"
        if valid_adjustment_request(raw):
            if FOREIGN_OR_PERIOD.search(latest):
                dispatcher.utter_message(text="Please specify monthly amounts in euros.")
                return result("retry", phase)
            if remaining is None or remaining <= 0:
                dispatcher.utter_message(text="There's no remaining money to divide. You can correct an income or expense, or save the budget as it is.")
                return result("retry", "adjust")
            return result("adjust", "review", raw)

        dispatcher.utter_message(text="I didn't quite understand. Nothing has changed.")
        return result("retry", phase)


class ActionAuthorizeCancellation(Action):
    def name(self):
        return "action_authorize_cancellation"

    def run(self, dispatcher, tracker, domain):
        allowed = explicit_cancel(tracker.latest_message.get("text"))
        if not allowed:
            if tracker.get_slot("budget_stage") == "reviewing":
                if possible_confirmation_typo(tracker.latest_message.get("text")):
                    dispatcher.utter_message(text="Did you mean yes? Nothing has changed.")
                else:
                    dispatcher.utter_message(text="I didn't catch your reply. Nothing has changed. Please confirm or tell me what you would like to do.")
            else:
                dispatcher.utter_message(text="I didn't catch your reply. Your information is unchanged. Please tell me what you would like to do.")
        return [SlotSet("cancel_authorized", allowed)]


class ActionDiscardBudget(Action):
    def name(self):
        return "action_discard_budget"

    def run(self, dispatcher, tracker, domain):
        if not explicit_cancel(tracker.latest_message.get("text")):
            dispatcher.utter_message(text="I haven't discarded your budget. Please say cancel if you really want to discard your draft.")
            return []
        saved = tracker.get_slot("saved_budget_snapshot")
        dispatcher.utter_message(text="I've discarded your draft budget." if not saved else "I've discarded your changes and kept your last saved budget.")
        return [*[SlotSet(key, saved.get(key) if saved else None) for key in SNAPSHOT_FIELDS],
                SlotSet("budget_saved", bool(saved)), SlotSet("budget_stage", None),
                SlotSet("budget_question", None), SlotSet("review_phase", None),
                SlotSet("budget_input", None), SlotSet("budget_review_reply", None),
                SlotSet("budget_edit_outcome", None), SlotSet("budget_adjustment_request", None),
                SlotSet("review_result", None), SlotSet("budget_exists", bool(saved))]


class ActionCalculateBudget(Action):
    def name(self):
        return "action_calculate_budget"

    def run(self, dispatcher, tracker, domain):
        totals = budget_totals(get_budget_amounts(tracker))
        if totals is None:
            dispatcher.utter_message(
                text="I need a valid amount for each item to calculate your budget."
            )
            return [
                SlotSet("total_expenses", None),
                SlotSet("remaining_budget", None),
            ]

        expenses, remaining = totals

        if remaining <= 0:
            result = (
                "These expenses use all of your monthly income."
                if remaining == 0
                else f"That's {euros(-remaining)} more than your monthly income."
            )
            dispatcher.utter_message(
                text=f"Your monthly expenses are {euros(expenses)}. {result}"
            )

        events = [SlotSet("total_expenses", expenses / 100),
                  SlotSet("remaining_budget", remaining / 100), SlotSet("budget_saved", False)]
        prior = {key: tracker.get_slot(key) for key in CATEGORIES}
        fixed = {key: to_cents(tracker.get_slot(f"fixed_{key}")) for key in CATEGORIES
                 if tracker.get_slot(f"fixed_{key}") is not None}
        flexible = [key for key in CATEGORIES if key not in fixed]
        if remaining > 0 and all(value is not None for value in prior.values()):
            available = remaining - sum(fixed.values())
            if available >= 0 and (flexible or available == 0):
                updated = fixed.copy()
                if flexible:
                    updated.update(split_by_weight(available, {key: to_cents(prior[key]) for key in flexible}))
                order = read_preferences(tracker, "budget_priority_order")
                if order and not rank_satisfied(updated, order):
                    try:
                        updated = ranked_allocation(remaining, order, fixed, {key: to_cents(prior[key]) for key in CATEGORIES})
                    except ValueError:
                        dispatcher.utter_message(text="Your exact allocations and the smaller or larger available budget no longer fit your chosen priority order. I kept the exact amounts; please review the split.")
                dispatcher.utter_message(text="I've recalculated your split while keeping your exact priorities where possible: " +
                    ", ".join(f"{euros(updated[key])} for {key.replace('_', ' ')}" for key in CATEGORIES) + ".")
                return events + split_events(updated) + [SlotSet("review_phase", "review")]
        if fixed:
            dispatcher.utter_message(text="Your previous exact allocations no longer fit the new budget. We'll need to choose a new split.")
        return events + [*[SlotSet(key, None) for key in CATEGORIES],
                         *[SlotSet(f"fixed_{key}", None) for key in CATEGORIES],
                         SlotSet("budget_preferences", None), SlotSet("budget_priority_order", None)]


class ActionApplyBudgetEdit(Action):
    def name(self):
        return "action_apply_budget_edit"

    def run(self, dispatcher, tracker, domain):
        field = tracker.get_slot("edit_budget_field")
        amount = tracker.get_slot("edit_budget_amount")
        slot_name = "monthly_income" if field == "income" else field
        user_text = tracker.latest_message.get("text")
        parsed_amount = standalone_amount(user_text)
        if parsed_amount is not None:
            amount = parsed_amount
        if bare_zero_reply(user_text) or (bare_zero_reply(amount) and zero_edit(user_text) == field):
            amount = "0"

        if negative_amount_reply(user_text) or amount == "negative":
            dispatcher.utter_message(response="utter_negative_budget_amount")
            return [SlotSet("budget_edit_outcome", None)]
        if slot_name not in BUDGET_FIELDS or not valid_amount(amount) or FOREIGN_OR_PERIOD.search(str(tracker.latest_message.get("text") or "")):
            dispatcher.utter_message(response="utter_incorrect_amount")
            return [SlotSet("budget_edit_outcome", None)]

        stage = tracker.get_slot("budget_stage")
        if not stage and budget_totals(get_budget_amounts(tracker)) is None:
            dispatcher.utter_message(text="You don't have a complete budget to change yet. Let's create a budget first.")
            return [SlotSet("budget_edit_outcome", None)]
        dispatcher.utter_message(
            text=f"OK, I changed your monthly {field} to {euros(to_cents(amount))}."
        )

        events = [SlotSet(slot_name, amount)]
        stage = tracker.get_slot("budget_stage")

        if stage == "reviewing":
            return events + [SlotSet("budget_edit_outcome", "restart"),
                             SlotSet("budget_review_reply", "restart")]

        if stage == "collecting":
            if tracker.get_slot("budget_question") == slot_name:
                return events + [SlotSet("budget_input", amount)]
            return events + [SlotSet("budget_edit_outcome", None)]

        amounts = get_budget_amounts(tracker)
        amounts[slot_name] = amount
        if budget_totals(amounts) is not None:
            return events + [SlotSet("budget_edit_outcome", "start")]

        return events + [SlotSet("budget_edit_outcome", None)]


class ActionSuggestBudget(Action):
    def name(self):
        return "action_suggest_budget"

    def run(self, dispatcher, tracker, domain):
        remaining = tracker.get_slot("remaining_budget")
        if remaining is None or remaining <= 0:
            return []

        return split_events(split_by_weight(to_cents(remaining), DEFAULT_WEIGHTS)) + [SlotSet("budget_preferences", None), SlotSet("budget_priority_order", None)]


class ActionAdjustBudget(Action):
    def name(self):
        return "action_adjust_budget"

    def run(self, dispatcher, tracker, domain):
        request = tracker.get_slot("budget_adjustment_request")
        remaining = tracker.get_slot("remaining_budget")

        if remaining is None or remaining <= 0:
            dispatcher.utter_message(text="There is no money available to allocate to savings or other categories because your essential expenses use all or more than your income. You can update an income or expense.")
            return []

        if not request or request == "invalid":
            dispatcher.utter_message(
                text="Which categories should change, and by how much?"
            )
            return []

        total = to_cents(remaining)
        current = {
            category: to_cents(tracker.get_slot(category) or 0)
            for category in CATEGORIES
        }

        if sum(current.values()) != total:
            current = split_by_weight(total, DEFAULT_WEIGHTS)

        previous_fixed = {}
        for category in CATEGORIES:
            amount = tracker.get_slot(f"fixed_{category}")
            if amount is not None:
                previous_fixed[category] = to_cents(amount)

        preview = request == "suggest"
        if preview:
            flexible = [
                category for category in CATEGORIES
                if category not in previous_fixed
            ]
            if len(flexible) < 2:
                dispatcher.utter_message(
                    text="To suggest a different split, I need to change one "
                         "of the exact amounts you set. Which one can change?"
                )
                return []

            category = min(flexible, key=current.get)
            request = f"{category}=more"

        try:
            if not valid_adjustment_request(request):
                raise ValueError("Please tell me which allocation you want to change.")
            updated, fixed, preferred, order = adjust_with_preferences(
                total, current, request, previous_fixed,
                read_preferences(tracker, "budget_preferences"),
                read_preferences(tracker, "budget_priority_order")
            )
        except ValueError as error:
            dispatcher.utter_message(text=str(error))
            return []

        split = ", ".join(
            f"{euros(updated[key])} for {key.replace('_', ' ')}"
            for key in CATEGORIES
        )

        dispatcher.utter_message(text=f"Here's {'another suggested' if preview else 'your updated'} split: {split}.")
        return split_events(updated) + [SlotSet("budget_preferences", preferred), SlotSet("budget_priority_order", order)] + [
            SlotSet(
                f"fixed_{category}",
                fixed[category] / 100 if category in fixed else None,
            )
            for category in CATEGORIES
        ]


class ActionSaveBudget(Action):
    def name(self):
        return "action_save_budget"

    def run(self, dispatcher, tracker, domain):
        # The flow calls this action after an explicit confirmation.
        snapshot = {key: tracker.get_slot(key) for key in SNAPSHOT_FIELDS}
        return [SlotSet("saved_budget_snapshot", snapshot), SlotSet("budget_saved", True),
                SlotSet("budget_stage", None), SlotSet("budget_question", None),
                SlotSet("budget_edit_outcome", None), SlotSet("review_phase", None),
                SlotSet("budget_input", None), SlotSet("budget_review_reply", None),
                SlotSet("budget_adjustment_request", None),
                SlotSet("review_result", None), SlotSet("budget_exists", True)]

VIEW_ALIASES = {
    "income": r"\b(?:income|salary|earnings)\b",
    "rent": r"\brent\b",
    "insurance": r"\binsurance\b",
    "groceries": r"\b(?:groceries|grocery|food)\b",
    "remaining": r"\b(?:remaining|left over|leftover|money left)\b",
    "total_expenses": r"\b(?:total expenses|total spending)\b",
    "social_activities": r"\b(?:social activities|social spending|parties)\b",
    "unexpected_expenses": r"\b(?:unexpected expenses|emergency expenses)\b",
    "savings": r"\b(?:savings|saving amount|saving)\b",
    "split": r"\b(?:split|allocation|breakdown of remaining money)\b",
}


ADJUST_CATEGORY_PATTERN = r"(?:social activities|social spending|parties|unexpected expenses|emergency expenses|savings)"
ADJUST_CATEGORY = {"social activities": "social_activities", "social spending": "social_activities",
                   "parties": "social_activities", "unexpected expenses": "unexpected_expenses",
                   "emergency expenses": "unexpected_expenses", "savings": "savings"}


def mentioned_categories(text):
    return list(dict.fromkeys(ADJUST_CATEGORY[m.group()] for m in re.finditer(r"\b" + ADJUST_CATEGORY_PATTERN + r"\b", text)))


def adjustment_like(text):
    text = normalize_review(text)
    return bool(explicit_split_request(text) or (mentioned_categories(text) and
                (re.search(r"\b(?:more|less|prioriti[sz]e|priority|lowest|highest|increase|decrease|add|change|adjust|allocate|too little|too much|rather|reduce|put|set)\b", text)
                 or re.search(r"\d", text))))


def direct_adjustment_request(text):
    text = normalize_review(text).rstrip("?")
    explicit = explicit_split_request(text)
    if explicit:
        return explicit
    if not text or re.search(r"\b(?:don't|do not|never)\s+(?:change|increase|add|prioriti[sz]e|reduce|set)\b", text):
        return None
    if re.search(r"\b(?:show|tell me|how much|what is|what are|display|view)\b", text) and not re.search(r"\b(?:prioriti[sz]e|increase|decrease|add more|change|adjust)\b", text):
        return None
    ranked = re.search(r"\bprioriti[sz]e\s+(" + ADJUST_CATEGORY_PATTERN + r")(.*)$", text)
    if ranked:
        first = ADJUST_CATEGORY[ranked.group(1)]
        tail = ranked.group(2)
        ordered = [first]
        if re.search(r"\b(?:then|followed by|second)\b", tail):
            ordered += [key for key in mentioned_categories(tail) if key != first]
        return "rank:" + ">".join(ordered)
    keys = mentioned_categories(text)
    pieces = []
    lowest = re.search(r"\b(" + ADJUST_CATEGORY_PATTERN + r")\s+(?:the\s+)?lowest\b", text)
    if lowest:
        low = ADJUST_CATEGORY[lowest.group(1)]
        pieces.append(low + "=lowest")
        # Remove lowest clause so it is not also interpreted as a request for more.
        text = text[:lowest.start()] + text[lowest.end():]
        keys = mentioned_categories(text)
    if re.search(r"\b(?:more|too little|increase|add)\b", text) and not re.search(r"\b(?:less|too much|decrease|reduce)\b", text):
        pieces = [key + "=more" for key in keys] + pieces
    elif len(keys) == 1 and not re.search(r"\b(?:more|less|too little|too much)\b", text):
        # Only one category and one literal replacement amount; no currency conversion.
        if not re.search(r"\b(?:dollars?|usd|pounds?|gbp|weekly|yearly)\b|[$£]", text):
            exact = re.fullmatch(r"(?:(?:set|change|put|allocate)\s+)?(?:" + ADJUST_CATEGORY_PATTERN + r")\s+(?:to\s+)?(?:€\s*)?([0-9]+(?:[.,][0-9]{1,2})?)(?:\s*(?:euros?|€))?", text)
            if exact:
                pieces.append(keys[0] + "=" + exact.group(1).replace(",", "."))
    return "|".join(pieces) if pieces else None


def valid_adjustment_request(raw):
    category = r"(?:social_activities|unexpected_expenses|savings)"
    if not isinstance(raw, str) or not raw:
        return False
    parts = raw.split("|")
    if parts[0] == "release_all":
        parts = parts[1:]
        if not parts:
            return True
    ranks = [part for part in parts if part.startswith("rank:")]
    if len(ranks) > 1:
        return False
    if ranks:
        rank = ranks[0][5:].split(">")
        if len(rank) != len(set(rank)) or any(key not in CATEGORIES for key in rank):
            return False
    edits = [part for part in parts if not part.startswith("rank:")]
    return bool(parts) and all(re.fullmatch(category + r"=(?:[0-9]+(?:\.[0-9]{1,2})?|more|flexible|lowest)", part) for part in edits)


def read_preferences(tracker, slot):
    value = tracker.get_slot(slot)
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(x for x in value if isinstance(x, str) and x in CATEGORIES))


def rank_satisfied(split, order):
    if not order:
        return True
    pairs = list(zip(order, order[1:]))
    pairs.extend((order[-1], category) for category in CATEGORIES if category not in order)
    return all(split[a] > split[b] for a, b in pairs)


def ranked_allocation(total, order, fixed, current):
    ordered = order + sorted((key for key in CATEGORIES if key not in order), key=lambda key: -current[key])
    weights = dict(zip(ordered, (45, 35, 20)))
    left = total - sum(fixed.values())
    flexible = {key: weights[key] for key in ordered if key not in fixed}
    if left < 0 or (not flexible and left):
        raise ValueError("Your exact amounts don't fit this budget. Which amount can change?")
    updated = dict(fixed)
    if flexible:
        updated.update(split_by_weight(left, flexible))
    if not rank_satisfied(updated, order):
        # The weighted suggestion may violate a feasible order when an
        # exact amount is fixed near a boundary. Try a feasible integer-cent
        # allocation first rather than reporting a false conflict.
        tail = [key for key in ordered if key not in order]
        for suffix in permutations(tail):
            full_order = list(order) + list(suffix)
            candidate = {}
            floor = 0
            feasible = True
            for key in reversed(full_order):
                value = fixed.get(key, floor)
                if value < floor:
                    feasible = False
                    break
                candidate[key] = value
                floor = value + 1
            if not feasible or sum(candidate.values()) > total:
                continue
            extra = total - sum(candidate.values())
            for index, key in enumerate(full_order):
                if key in fixed:
                    continue
                capacity = extra if index == 0 else max(0, candidate[full_order[index - 1]] - 1 - candidate[key])
                added = min(extra, capacity)
                candidate[key] += added
                extra -= added
            if not extra and rank_satisfied(candidate, order):
                return candidate
        exacts = ", ".join(f"{key.replace('_', ' ')}: {euros(value)}" for key, value in fixed.items())
        if fixed:
            raise ValueError(f"I couldn't maintain that priority order with the current exact amounts ({exacts}). You can make one of those amounts flexible and tell me the priority order again.")
        raise ValueError("There isn't enough money to give each category a strictly different amount in that order.")
    return updated


def adjust_with_preferences(total, current, request, fixed, preferred, order):
    preferred, order, fixed = list(preferred), list(order), dict(fixed)
    parts = request.split("|")
    if parts[0] == "release_all":
        fixed, preferred = {}, []
        parts.pop(0)
        if not parts:
            return current.copy(), fixed, preferred, order
    ranks = [part for part in parts if part.startswith("rank:")]
    if ranks:
        order = ranks[0][5:].split(">")
        for part in parts:
            if part == ranks[0]:
                continue
            key, value = part.split("=", 1)
            if value == "flexible":
                fixed.pop(key, None)
                preferred = [item for item in preferred if item != key]
            elif valid_amount(value):
                fixed[key] = to_cents(value)
            else:
                raise ValueError("Please set the priority order separately from relative changes.")
        if sum(fixed.values()) > total:
            raise ValueError(f"You only have {euros(total)} available to divide after essential expenses.")

        updated = ranked_allocation(total, order, fixed, current)
        return updated, fixed, order.copy() if len(order) < 3 else order[:-1], order.copy()

    pieces = [part.split("=", 1) for part in parts]
    for key, value in pieces:
        if valid_amount(value) and to_cents(value) > total:
            raise ValueError(f"You only have {euros(total)} available after essential expenses, so {euros(to_cents(value))} for {key.replace('_', ' ')} is not possible. Choose a smaller amount or update your income or expenses.")
    proposed_fixed = dict(fixed)
    for key, value in pieces:
        if valid_amount(value):
            proposed_fixed[key] = to_cents(value)
        elif value in {"flexible", "more"}:
            proposed_fixed.pop(key, None)
    if sum(proposed_fixed.values()) > total:
        raise ValueError(f"Your exact allocations add up to {euros(sum(proposed_fixed.values()))}, but you only have {euros(total)} available. Which exact amount can change?")
    changed = {key for key, _ in pieces}
    low = [key for key, value in pieces if value == "lowest"]
    if len(low) > 1:
        raise ValueError("Please choose just one lowest-priority category.")
    if low:
        lowest = low[0]
        ranked = [key for key in order + preferred if key != lowest]
        ranked += sorted((key for key in CATEGORIES if key != lowest and key not in ranked), key=lambda key: -current[key])
        order = list(dict.fromkeys(ranked)) + [lowest]
        preferred = [key for key in preferred if key != lowest]
    edits = [(key, value) for key, value in pieces if value != "lowest"]
    if not edits:
        return ranked_allocation(total, order, fixed, current), fixed, preferred, order
    if len({key for key, _ in edits}) != len(edits):
        raise ValueError("Please name each category you want to change once.")

    # Soft priorities protect previous allocations, but are not recorded as exact locks.
    temporary_fixed = dict(fixed)
    for key in preferred:
        if key not in changed and key not in temporary_fixed:
            temporary_fixed[key] = current[key]
    # An explicit release removes a priority constraint before evaluating the new split.
    for key, value in edits:
        if value == "flexible" and key in order:
            order = []
    core = "|".join(key + "=" + value for key, value in edits)
    has_more = any(value == "more" for _, value in edits)
    limit = max(1, total // 10)
    while True:
        try:
            updated, _ = adjust_allocations(total, current, core, temporary_fixed, limit)
            if not rank_satisfied(updated, order):
                if has_more and limit > 1:
                    limit = max(1, limit // 2)
                    continue
                raise ValueError("That change conflicts with your priority order. Which priority should I change?")
            break
        except ValueError as error:
            if any(key not in fixed for key in temporary_fixed):
                raise ValueError("I can't make that change without reducing an earlier priority. Which category would you like to reduce or make flexible?") from error
            raise

    for key, value in edits:
        if value == "more":
            fixed.pop(key, None)
            if key not in preferred:
                preferred.append(key)
        elif value == "flexible":
            fixed.pop(key, None)
            preferred = [item for item in preferred if item != key]
            if key in order:
                order = []
        else:
            fixed[key] = to_cents(value)
    return updated, fixed, preferred, order


def direct_view_request(text):
    text = normalize_review(text).rstrip("?")
    if adjustment_like(text) or re.search(r"\b(?:change|update|edit|round|increase|decrease|not|don'?t|cancel|create)\b", text):
        return None
    # Match the entire budget before individual fields only for explicit full-budget language.
    if re.search(r"\b(?:whole|entire|full|complete) (?:monthly )?budget\b", text):
        return "all"
    keys = [key for key, pattern in VIEW_ALIASES.items() if re.search(pattern, text)]
    if keys:
        return ",".join(keys)
    if re.search(r"\b(?:expenses|spending|outgoings)\b", text):
        return "expenses"
    if re.search(r"\b(?:budget|budge|budegt)\b", text):
        return "all"
    return None


class ActionPrepareBudgetView(Action):
    def name(self):
        return "action_prepare_budget_view"

    def run(self, dispatcher, tracker, domain):
        text = tracker.latest_message.get("text")
        if tracker.get_slot("budget_stage") == "reviewing" and adjustment_like(text):
            return [SlotSet("budget_review_reply", direct_adjustment_request(text) or "invalid"),
                    SlotSet("budget_view_request", None), SlotSet("adjustment_redirect", True)]
        direct = direct_view_request(text)
        if direct:
            return [SlotSet("budget_view_request", direct), SlotSet("adjustment_redirect", False)]
        return [SlotSet("adjustment_redirect", False)]


def prepare_split_edit(dispatcher, tracker):
    """Open or resume the split review, never the essential-expense collector."""
    stage = tracker.get_slot("budget_stage")
    totals = budget_totals(get_budget_amounts(tracker))
    if stage == "collecting":
        dispatcher.utter_message(text="Let's finish entering your income and expenses before changing the split.")
        return [SlotSet("adjustment_redirect", True)]
    if totals is None:
        dispatcher.utter_message(text="Let's create your budget first, so I know how much is available to divide.")
        return [SlotSet("adjustment_redirect", True)]
    if totals[1] <= 0:
        dispatcher.utter_message(text="There is no money available to divide. You can change your income or expenses first.")
        return [SlotSet("adjustment_redirect", True)]
    if stage == "reviewing":
        return [SlotSet("budget_review_reply", "change"), SlotSet("review_phase", "split_adjust"), SlotSet("adjustment_redirect", True)]
    unallocated = not all(tracker.get_slot(key) is not None for key in CATEGORIES)
    return [SlotSet("budget_edit_outcome", "start" if unallocated else "open_split"),
            SlotSet("budget_stage", "reviewing")]


class ActionOpenSplitEdit(Action):
    def name(self):
        return "action_open_split_edit"

    def run(self, dispatcher, tracker, domain):
        return prepare_split_edit(dispatcher, tracker)


class ActionPrepareBudgetEdit(Action):
    def name(self):
        return "action_prepare_budget_edit"

    def run(self, dispatcher, tracker, domain):
        text = normalize_review(tracker.latest_message.get("text")).rstrip("?")
        stage = tracker.get_slot("budget_stage")
        amount = standalone_amount(tracker.latest_message.get("text"))
        if amount is not None:
            # Even if CALM incorrectly starts an edit, an isolated amount
            # has no named target of its own.
            if stage == "collecting":
                return [SlotSet("budget_input", amount), SlotSet("adjustment_redirect", True)]
            dispatcher.utter_message(text="Which amount would you like to change? Please include the category.")
            return [SlotSet("adjustment_redirect", True)]
        if generic_split_edit(text):
            return prepare_split_edit(dispatcher, tracker)
        base_edit = parse_base_edit(text)
        if base_edit:
            field, amount = base_edit
            return [SlotSet("edit_budget_field", field),
                    SlotSet("edit_budget_amount", "negative" if amount and amount.startswith("-") else amount)]
        direct = direct_adjustment_request(text)
        setup = allocation_setup_request(text)
        if setup:
            totals = budget_totals(get_budget_amounts(tracker))
            if stage == "collecting":
                dispatcher.utter_message(text="Let's finish entering your income and expenses before setting up the split.")
                return [SlotSet("adjustment_redirect", True)]
            if totals is None:
                dispatcher.utter_message(text="Let's create your budget first, so I know how much money is available to divide.")
                return [SlotSet("adjustment_redirect", True)]
            if totals[1] <= 0:
                dispatcher.utter_message(text="There is no money available to divide. You can update your income or essential expenses first.")
                return [SlotSet("adjustment_redirect", True)]
            unallocated = not all(tracker.get_slot(key) is not None for key in CATEGORIES)
            if setup == "followup" and not unallocated:
                dispatcher.utter_message(text="Your split is already set. Say 'change my budget' to review or adjust it.")
                return [SlotSet("adjustment_redirect", True)]
            if stage == "reviewing":
                return [SlotSet("budget_review_reply", "suggest" if unallocated else "change"), SlotSet("adjustment_redirect", True)]
            # Re-enter the existing review/suggestion flow. No allocations are
            # committed until the user actually chooses and saves a split.
            return [SlotSet("budget_edit_outcome", "start" if unallocated else "open_review"),
                    SlotSet("budget_stage", "reviewing")]
        if adjustment_like(text) or generic_edit(text):
            if stage == "reviewing":
                return [SlotSet("budget_review_reply", direct or ("change" if generic_edit(text) else "invalid")),
                        SlotSet("adjustment_redirect", True)]
            if stage == "collecting":
                if not generic_edit(text):
                    dispatcher.utter_message(text="Let's finish entering your income and expenses before dividing the remaining money.")
                    return [SlotSet("adjustment_redirect", True)]
            elif budget_totals(get_budget_amounts(tracker)) is not None:
                if direct:
                    return [SlotSet("budget_adjustment_request", direct), SlotSet("budget_edit_outcome", "adjust_start"), SlotSet("budget_stage", "reviewing")]
                return [SlotSet("budget_edit_outcome", "open_review"), SlotSet("budget_stage", "reviewing")]
            else:
                dispatcher.utter_message(text="You don't have a complete budget to change yet. Let's create one first.")
                return [SlotSet("adjustment_redirect", True)]
        zero_field = zero_edit(text)
        if zero_field:
            return [SlotSet("edit_budget_field", zero_field), SlotSet("edit_budget_amount", "0")]
        if not re.search(r"\b(?:change|update|edit|round|correct|adjust|actually|set)\b", text):
            return []
        if re.search(r"\b(?:not|don'?t|never|instead of)\b", text):
            return []
        fields = [key for key in ("income", "rent", "insurance", "groceries")
                  if re.search(VIEW_ALIASES[key], text)]
        if len(fields) != 1:
            return []
        events = [SlotSet("edit_budget_field", fields[0])]
        # Only one explicitly named replacement, never a bare number or a foreign currency.
        match = re.search(r"\b(?:to|is|pay|earn)\s+(?:about\s+)?(€?\s*[0-9]+(?:[.,][0-9]{1,2})?(?:\s*(?:euros?|€))?)\s*$", text)
        if not match:
            match = re.search(r"\b(?:pay|spend)\s+(€?\s*[0-9]+(?:[.,][0-9]{1,2})?(?:\s*(?:euros?|€))?)\s+for\s+(?:my\s+)?(?:rent|insurance|groceries)\s*$", text)
        if match:
            amount = normalize_amount(match.group(1))
            if amount is not None:
                events.append(SlotSet("edit_budget_amount", amount))
        return events


class ActionShowBudgetSummary(Action):
    def name(self):
        return "action_show_budget_summary"

    def run(self, dispatcher, tracker, domain):
        total = tracker.get_slot("total_expenses")
        remaining = tracker.get_slot("remaining_budget")
        if total is not None and remaining is not None:
            dispatcher.utter_message(text=f"Your main monthly expenses are {euros(to_cents(total))}, leaving {euros(to_cents(remaining))}. We can divide that between social activities, unexpected expenses, and savings.")
        return []


class ActionShowBudgetSuggestion(Action):
    def name(self):
        return "action_show_budget_suggestion"

    def run(self, dispatcher, tracker, domain):
        if all(tracker.get_slot(key) is not None for key in CATEGORIES):
            lines = [f"- {VIEW_ITEMS[key][1]}: {euros(to_cents(tracker.get_slot(key)))}" for key in CATEGORIES]
            dispatcher.utter_message(text="Here's my suggested split:\n" + "\n".join(lines))
        return []


def parse_view_request(request):
    keys = []
    for part in re.split(r"[,|]", str(request or "").lower()):
        part = part.strip().replace(" ", "_")
        for key in VIEW_GROUPS.get(part, [part]):
            if key in VIEW_ITEMS and key not in keys:
                keys.append(key)
    return keys


def view_value(tracker, key):
    """Return the value in cents, or None if it isn't known yet."""
    slot, _ = VIEW_ITEMS[key]
    if slot is None:  # derived values
        totals = budget_totals(get_budget_amounts(tracker))
        if totals is None:
            return None
        return totals[0] if key == "total_expenses" else totals[1]

    value = tracker.get_slot(slot)
    if key in CATEGORIES and value is None:
        totals = budget_totals(get_budget_amounts(tracker))
        if totals is not None and totals[1] <= 0:
            return 0
    if value is None:
        return None
    try:
        return to_cents(value)
    except (ArithmeticError, ValueError):
        return None


class ActionViewBudget(Action):
    def name(self):
        return "action_view_budget"

    def run(self, dispatcher, tracker, domain):
        reset = [SlotSet("budget_view_request", None)]
        if adjustment_like(tracker.latest_message.get("text")):
            dispatcher.utter_message(text="That sounds like a request to change your split, not just view it.")
            return reset
        direct = direct_view_request(tracker.latest_message.get("text"))
        keys = parse_view_request(direct or tracker.get_slot("budget_view_request"))

        if not keys:
            dispatcher.utter_message(
                text="I'm not sure which part of your budget you'd like to see. "
                     "You can ask for income, rent, insurance, groceries, "
                     "the split, or the whole budget."
            )
            return reset

        found = {key: view_value(tracker, key) for key in keys}
        known = {key: value for key, value in found.items() if value is not None}
        missing = [VIEW_ITEMS[key][1].lower() for key, value in found.items() if value is None]

        if not known:
            text = "I don't have that information yet. You can provide it while creating your budget."
        elif len(known) == 1:
            key, value = next(iter(known.items()))
            verb = "are" if key in {"groceries", "total_expenses", "unexpected_expenses", "social_activities", "savings"} else "is"
            text = f"Your {VIEW_ITEMS[key][1].lower()} {verb} {euros(value)}."
        else:
            lines = [f"- {VIEW_ITEMS[key][1]}: {euros(value)}" for key, value in known.items()]
            text = "Here's your budget:\n" + "\n".join(lines)

        totals = budget_totals(get_budget_amounts(tracker))
        if totals is not None and totals[1] <= 0 and any(key in CATEGORIES for key in keys):
            text += "\nYour essential expenses use all or more than your income, so there is no money available to allocate to these categories."
        missing_allocations = [key for key in keys if key in CATEGORIES and found[key] is None]
        if totals is not None and totals[1] > 0 and missing_allocations:
            labels = ", ".join(VIEW_ITEMS[key][1].lower() for key in missing_allocations)
            if set(missing_allocations) == set(CATEGORIES):
                note = f"Your remaining {euros(totals[1])} hasn't been allocated yet. Say 'set up my split' if you'd like to divide it between social activities, unexpected expenses and savings."
            else:
                note = f"No amounts have been allocated to {labels} yet. Say 'set up my split' if you'd like to divide your remaining money."
            if not known:
                text = note
            else:
                text += "\n\n" + note
            missing = [label for label in missing if label not in {VIEW_ITEMS[key][1].lower() for key in missing_allocations}]
        if known and missing:
            text += f"\n\nI don't have anything saved yet for: {', '.join(missing)}."

        dispatcher.utter_message(text=text)
        return reset

class ActionCheckBudgetSaved(Action):
    def name(self):
        return "action_check_budget_saved"

    def run(self, dispatcher, tracker, domain):
        has_information = (
            bool(tracker.get_slot("budget_saved"))
            or any(view_value(tracker, key) is not None for key in VIEW_ITEMS)
        )
        if not has_information:
            dispatcher.utter_message(
                text="You haven't entered any budget information yet. Let's create a budget first."
            )
        return [SlotSet("budget_exists", has_information)]

class ValidateAmountBase:
    expense = None
    budget = "monthly_income"
    too_high_response = None

    def run(self, dispatcher, tracker, domain):
        try:
            expense = float(tracker.get_slot(self.expense))
            if expense is None:
                return []
            budget = float(tracker.get_slot(self.budget))
            if expense > budget:
                dispatcher.utter_message(response=self.too_high_response)
                return [SlotSet(self.expense, None)]
        except (ValueError):
            dispatcher.utter_message(response="utter_incorrect_amount")
            return [SlotSet(self.expense, None)]
        except (TypeError):
            return [SlotSet(self.expense, None)]
        return []
class ValidateRent(ValidateAmountBase, Action):
    expense = "rent"
    too_high_response = "utter_rent_more_than_income"
    def name(self): 
        return "validate_rent"
    
class ValidateGroceries(ValidateAmountBase, Action):
    expense = "groceries"
    too_high_response = "utter_groceries_more_than_income"
    def name(self): 
        return "validate_groceries"    

class ValidateInsurance(ValidateAmountBase, Action):
    expense = "insurance"
    too_high_response = "utter_insurance_more_than_income"
    def name(self): 
        return "validate_insurance"

class ValidateAllExpenses(ValidateAmountBase, Action):
    expense = "total_expenses"
    too_high_response = "utter_all_expenses_more_than_income"
    def name(self): 
        return "validate_all_expenses"