#!/usr/bin/env python3
"""Black-box, state-aware acceptance tests for My PiggyBank's running Rasa bot.

No third-party packages, model mocks, or project imports are required. Run from
the Codespace with the Rasa and action servers running. Each scenario uses a
new synthetic sender ID. No real user's tracker is read or modified.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import time
import unittest
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

CATEGORIES = ("social_activities", "unexpected_expenses", "savings")
BASE = ("monthly_income", "rent", "insurance", "groceries")
MONEY = set(BASE + CATEGORIES + ("total_expenses", "remaining_budget")
            + tuple(f"fixed_{key}" for key in CATEGORIES))
SNAPSHOT = BASE + ("total_expenses", "remaining_budget") + CATEGORIES + tuple(
    f"fixed_{key}" for key in CATEGORIES
) + ("budget_preferences", "budget_priority_order")

# Match the purpose of the question, not the bot's entire text or punctuation.
INCOME = r"(?:what|how much)[^?\n]*\bmonthly income\b[^?\n]*\?"
RENT = r"how much[^?\n]*\brent\b[^?\n]*\?"
INSURANCE = r"how much[^?\n]*\binsurance\b[^?\n]*\?"
GROCERIES = r"how much[^?\n]*\bgroceries\b[^?\n]*\?"
SUGGEST = r"would you like[^?\n]*suggest[^?\n]*(?:divide|split)[^?\n]*\?"
REVIEW = r"(?:would you like[^?\n]*save[^?\n]*(?:change|correct)[^?\n]*\?|would you like[^?\n]*(?:change|correct)[^?\n]*save[^?\n]*\?)"
MENU = r"what would you like help with\?"
SAVED = r"(?:you have your monthly budget plan|budget (?:has been |is )?saved)"
REPLACEMENT = r"already have a saved budget[^\n]*create a new one\?"
SPLIT_EDIT = r"how would you like to change your split[^?\n]*\?"
PERMISSION = r"may i change the fixed amount[^?\n]*\?"
EDIT_FIELD = r"(?:which|what) would you like to change:[^?\n]*\?"
EDIT_AMOUNT = r"what is the new monthly amount[^?\n]*\?"
CLARIFY = r"(?:did you mean|didn't (?:catch|quite understand)|not sure|please clarify|please (?:say|confirm|tell))"
DISCARDED = r"(?:discarded your changes|kept your last saved budget|restored your (?:previous|last) saved budget)"
NO_SAVE = r"(?:nothing has been saved|draft is unchanged|nothing has changed|didn't quite understand)"
DEFICIT = r"(?:more than your monthly income|no money available to split)"
NEGATIVE = r"(?:cannot be negative|zero or a positive amount)"
INVALID = r"(?:please enter one monthly amount in euros|incorrect amount format|specify monthly amounts in euros)"
LEAK = r"\b(?:monthly_income|budget_confirmed|budget_review_reply|budget_edit_outcome|budget_stage|pending_split_change|saved_budget_snapshot|fixed_social_activities|action_[a-z_]+|utter_[a-z_]+)\b"
TECH_ERROR = r"(?:network error|error processing your request|encountered an error|didn't receive a proper response|traceback \(most recent call last\))"


@dataclass(frozen=True)
class Step:
    message: str
    expects: tuple[str, ...] = ()
    slots: dict[str, Any] = field(default_factory=dict)
    forbids: tuple[str, ...] = ()
    capture: bool = False
    restored: bool = False
    pending: str | None = None  # "release", "rank", "none"; omitted = no assertion
    note: str = ""


@dataclass(frozen=True)
class Scenario:
    name: str
    steps: tuple[Step, ...]
    group: str


def step(message: str, *expects: str, slots=None, forbids=(), capture=False,
         restored=False, pending=None, note="") -> Step:
    return Step(message, tuple(expects), slots or {}, tuple(forbids),
                capture, restored, pending, note)


def money(value: str | int | float) -> str:
    return "€" + f"{Decimal(str(value)):,.2f}"


def amount_line(label: str, value: str | int | float) -> str:
    # Works for the multiline budget view and single-field read replies.
    return r"\b" + re.escape(label) + r"[^\n€]{0,45}" + re.escape(money(value))


def allocations(social, emergency, savings) -> dict[str, Any]:
    return dict(zip(CATEGORIES, (social, emergency, savings)))


def create_steps(*, income="1500", rent="450", insurance="0", groceries="0",
                 insurance_reply=None, start=True) -> list[Step]:
    steps = [step("create budget", INCOME, slots={"budget_stage": "collecting"})] if start else []
    expenses = sum(Decimal(str(value)) for value in (rent, insurance, groceries))
    remaining = Decimal(str(income)) - expenses
    steps += [
        step(str(income), RENT, slots={"monthly_income": income, "budget_question": "rent"}),
        step(str(rent), INSURANCE, slots={"rent": rent, "budget_question": "insurance"}),
        step(insurance_reply or str(insurance), GROCERIES,
             slots={"insurance": insurance, "budget_question": "groceries"}),
        step(str(groceries), SUGGEST,
             slots={"groceries": groceries, "budget_stage": "reviewing",
                    "review_phase": "suggestion", "budget_saved": False,
                    "total_expenses": str(expenses), "remaining_budget": str(remaining)}),
    ]
    return steps


def save_step(reply="keep it") -> Step:
    return step(reply, SAVED, MENU,
                slots={"budget_saved": True, "budget_stage": None},
                forbids=(REVIEW, SUGGEST, PERMISSION, EDIT_FIELD, EDIT_AMOUNT),
                capture=True, pending="none")


def fixed_setup(*, insurance_reply=None) -> list[Step]:
    return create_steps(insurance_reply=insurance_reply) + [
        step("yes", REVIEW, slots=allocations(420, 367.5, 262.5)),
        step("Put exactly 400 euros into savings", REVIEW,
             slots={"savings": 400, "fixed_savings": 400}),
        step("Put 500 euros into social activities", REVIEW,
             slots={**allocations(500, 150, 400), "fixed_social_activities": 500}),
        step("Prioritize social activities first and savings second", REVIEW,
             slots={**allocations(500, 150, 400),
                    "budget_priority_order": ["social_activities", "savings"]}),
        save_step("Sure, keep it"),
    ]


def ordinary_saved(*, insurance_reply=None) -> list[Step]:
    return create_steps(insurance_reply=insurance_reply) + [
        step("yes", REVIEW, slots=allocations(420, 367.5, 262.5)),
        save_step(),
    ]


def income_view(value=1500, *, idle=True) -> Step:
    return step("Can you tell me my income?", amount_line("income", value),
                slots={"monthly_income": value, **({"budget_stage": None} if idle else {})},
                forbids=(REVIEW, EDIT_FIELD, EDIT_AMOUNT, PERMISSION) if idle else ())


def cancel_step(reply) -> Step:
    return step(reply, DISCARDED, MENU,
                slots={"budget_stage": None, "budget_saved": True,
                       "pending_split_change": None},
                forbids=(REVIEW, SUGGEST, PERMISSION, EDIT_AMOUNT, EDIT_FIELD, RENT),
                restored=True, pending="none")


def smoke_scenarios() -> list[Scenario]:
    fixed = fixed_setup(insurance_reply="My parents pay for my insurance")
    exact = fixed + [
        step("I'd like to change my budget split", SPLIT_EDIT,
             slots={"budget_stage": "reviewing"}),
        step("Add more to savings from social activities", PERMISSION, pending="release",
             slots=allocations(500, 150, 400)),
        step("No, leave it as it is", REVIEW, pending="none",
             slots=allocations(500, 150, 400), forbids=(PERMISSION,)),
        step("Show me my split", amount_line("Social activities", 500),
             amount_line("Unexpected expenses", 150), amount_line("Savings", 400), REVIEW),
        step("Add more to savings from social activities", PERMISSION, pending="release"),
        step("Sure, you can change it", REVIEW, pending="none",
             slots={**allocations(447.5, 150, 452.5), "fixed_social_activities": 447.5,
                    "fixed_savings": 452.5}),
        step("Wait, undo it", REVIEW, slots=allocations(500, 150, 400), pending="none"),
        step("Add more to savings from social activities", PERMISSION, pending="release"),
        step("Yes, go ahead", REVIEW, slots=allocations(447.5, 150, 452.5), pending="none"),
        save_step("Looks good, save it please"),
        step("Show me my whole budget", amount_line("Monthly income", 1500),
             amount_line("Rent", 450), amount_line("Social activities", 447.5),
             amount_line("Unexpected expenses", 150), amount_line("Savings", 452.5)),
        step("Change my income to 1800", REVIEW,
             slots={"monthly_income": "1800", "remaining_budget": 1350,
                    **allocations(447.5, 450, 452.5)}),
        step("Looks good but don't save it yet", REVIEW,
             slots={"monthly_income": "1800", "budget_stage": "reviewing", "budget_saved": False},
             forbids=(SAVED, EDIT_FIELD, EDIT_AMOUNT)),
        step("tes", CLARIFY, REVIEW, slots={"monthly_income": "1800", "budget_stage": "reviewing"},
             forbids=(SAVED, DISCARDED)),
        cancel_step("Actually, cancel the changes"),
        income_view(),
    ]
    amount_corrections = [
        step("I want to make a budget", INCOME),
        step("-1000", NEGATIVE, INCOME, slots={"monthly_income": None}),
        step("1000 dollars", INVALID, INCOME, slots={"monthly_income": None}),
        step("1000 euros", RENT, slots={"monthly_income": "1000"}),
        step("Actually my income is 1500", RENT,
             slots={"monthly_income": "1500", "rent": None}),
        step("around 400 euros", INSURANCE, slots={"rent": "400"}),
        step("30", GROCERIES, slots={"insurance": "30"}),
        step("My parents pay for my insurance", GROCERIES,
             slots={"insurance": "0", "groceries": None}),
        step("What is my monthly income?", amount_line("income", 1500), GROCERIES,
             slots={"monthly_income": "1500", "groceries": None}),
        step("230", SUGGEST, slots={"groceries": "230", "remaining_budget": 870}),
        step("Yeah, go for it", REVIEW),
        save_step("Absolutely, keep it"),
        income_view(),
    ]
    unallocated = create_steps() + [
        step("no", REVIEW, slots={key: None for key in CATEGORIES}),
        save_step("Sure keep it"),
        step("show my split", r"(?:hasn't been allocated|unallocated|not.*allocated)"),
        step("okay then split them", SUGGEST, slots={"budget_stage": "reviewing"}),
        step("yes", REVIEW, slots=allocations(420, 367.5, 262.5)),
        save_step("yeah, looks good"),
    ]
    replace = ordinary_saved() + [
        step("create budget", REPLACEMENT),
        step("no", slots={"budget_saved": True}, restored=True),
        income_view(),
        step("create budget", REPLACEMENT),
        step("yes", INCOME),
        step("5000", RENT, slots={"monthly_income": "5000"}),
        cancel_step("nevermind"),
        income_view(),
    ]
    deficit = create_steps() + [
        step("yes", REVIEW),
        save_step(),
        step("change my income to 10", DEFICIT,
             slots={"monthly_income": "10", "remaining_budget": -440}),
        save_step("save it"),
        # Zero can be derived for display when stored allocations are null.
        step("show my budget split", r"(?:no money available|no.*money.*allocate)",
             amount_line("Social activities", 0), amount_line("Unexpected expenses", 0),
             amount_line("Savings", 0)),
        step("show my income", amount_line("income", 10)),
    ]
    fresh_cancel = [
        step("create budget", INCOME),
        step("1500", RENT, slots={"monthly_income": "1500"}),
        step("cancel the budget", r"discarded your draft budget", MENU,
             slots={"budget_saved": False, "budget_stage": None, "monthly_income": None,
                    "saved_budget_snapshot": None}, forbids=(RENT, REVIEW, PERMISSION)),
        step("show my income", r"(?:haven't entered any budget information|don't have.*information|create a budget first)"),
        step("create budget", INCOME),
    ]
    whole = fixed_setup() + [
        step("I'd like to change my budget split", SPLIT_EDIT),
        step("Add more to savings from social activities", PERMISSION, pending="release"),
        step("Okay sure", REVIEW, slots=allocations(447.5, 150, 452.5), pending="none",
             forbids=(PERMISSION, SAVED)),
        step("Wait, undo it", REVIEW, slots=allocations(500, 150, 400)),
        step("Add more to savings from social activities", PERMISSION, pending="release"),
        step("Yeah, go ahead", REVIEW, slots=allocations(447.5, 150, 452.5), pending="none",
             forbids=(PERMISSION, SAVED)),
        save_step("Looks good, save it please"),
        step("i want to change my split", SPLIT_EDIT),
        step("put everything into savings", r"apply this proposed split\?",
             amount_line("Social activities", 0), amount_line("Unexpected expenses", 0),
             amount_line("Savings", 1050), slots=allocations(447.5, 150, 452.5),
             pending="rank", forbids=(PERMISSION,)),
        step("reduce social activities", r"proposed split already puts €0\.00",
             r"apply this proposed split\?", slots=allocations(447.5, 150, 452.5),
             pending="rank", forbids=(r"does not have enough money", SAVED)),
        step("absolutely not", REVIEW, slots=allocations(447.5, 150, 452.5), pending="none"),
        step("put all the money to savings", r"apply this proposed split\?",
             slots=allocations(447.5, 150, 452.5), pending="rank", forbids=(PERMISSION,)),
        step("No, leave it as it is", REVIEW, pending="none"),
        step("all the money go to savings", r"apply this proposed split\?",
             slots=allocations(447.5, 150, 452.5), pending="rank", forbids=(PERMISSION,)),
        step("no", REVIEW, pending="none"),
        step("put 1050 into savings", r"apply this proposed split\?",
             slots=allocations(447.5, 150, 452.5), pending="rank", forbids=(PERMISSION,)),
        step("No, leave it as it is", REVIEW, pending="none"),
        step("put all the remaining budget into savings", r"apply this proposed split\?",
             amount_line("Savings", 1050), slots=allocations(447.5, 150, 452.5), pending="rank"),
        step("Yeah, go ahead", REVIEW,
             slots={**allocations(0, 0, 1050), "fixed_social_activities": 0, "fixed_savings": 1050,
                    "budget_priority_order": ["savings"], "budget_saved": False},
             pending="none", forbids=(PERMISSION, r"apply this proposed split", SAVED)),
        step("undo that", REVIEW, slots={**allocations(447.5, 150, 452.5),
             "fixed_social_activities": 447.5, "fixed_savings": 452.5}, pending="none"),
        step("put everything into savings", r"apply this proposed split\?",
             slots=allocations(447.5, 150, 452.5), pending="rank"),
        step("Sure, apply the proposed split", REVIEW, slots=allocations(0, 0, 1050),
             pending="none", forbids=(PERMISSION, r"apply this proposed split")),
        save_step("Sure keep it"),
        step("show me my whole budget", amount_line("Monthly income", 1500),
             amount_line("Rent", 450), amount_line("Social activities", 0),
             amount_line("Unexpected expenses", 0), amount_line("Savings", 1050)),
    ]
    return [
        Scenario("transcript-regression", tuple(exact), "smoke"),
        Scenario("amount-corrections-and-interruptions", tuple(amount_corrections), "smoke"),
        Scenario("unallocated-split-setup", tuple(unallocated), "smoke"),
        Scenario("replace-and-cancel", tuple(replace), "smoke"),
        Scenario("deficit-budget", tuple(deficit), "smoke"),
        Scenario("fresh-draft-cancel", tuple(fresh_cancel), "smoke"),
        Scenario("whole-allocation-conflicts", tuple(whole), "smoke"),
    ]


CANCEL_VARIANTS = (
    "Actually, cancel the changes",
    "Please discard my changes",
    "Cancel this draft",
    "Discard my budget draft",
    "I want to cancel the budget",
    "Please cancel the edits",
    "Forget this budget",
    "Discard everything I've changed since saving the budget",
    "Cancel this draft and go back to my last saved budget",
    "I want to abandon this draft and keep my old budget",
)


def cancellation_scenarios() -> list[Scenario]:
    """Ten explicit whole-draft refusals in five different conversation states."""
    cases = []
    for context in ("collecting", "suggested_split", "saved_budget_edit", "permission", "expense_edit"):
        for i, reply in enumerate(CANCEL_VARIANTS, 1):
            if context in {"collecting", "suggested_split"}:
                setup = ordinary_saved() + [
                    step("create budget", REPLACEMENT),
                    step("yes", INCOME),
                ]
                if context == "collecting":
                    setup += [step("1800", RENT, slots={"monthly_income": "1800"})]
                else:
                    setup += create_steps(income="1800", start=False) + [step("yes", REVIEW)]
            elif context == "permission":
                setup = fixed_setup() + [
                    step("change my split", SPLIT_EDIT),
                    step("Add more to savings from social activities", PERMISSION, pending="release"),
                ]
            else:
                setup = ordinary_saved() + [
                    step("change my income to 1800", REVIEW, slots={"monthly_income": "1800"}),
                ]
                if context == "expense_edit":
                    setup += [step("change my rent", EDIT_AMOUNT)]
            steps = setup + [cancel_step(reply), income_view()]
            cases.append(Scenario(f"cancel-{context}-{i:02}", tuple(steps), "cancellation"))
    return cases


def language_scenarios() -> list[Scenario]:
    cases = []
    for i, reply in enumerate((
        "Sure keep it", "Yeah, save that please", "I'm happy with these amounts",
        "Absolutely, let's keep this budget", "Looks good, go ahead and save it",
        "That sounds fine to me", "Yes please", "I'm satisfied with this budget",
        "This works for me, thanks", "Great, let's save it",
        "That's exactly what I wanted, keep the budget as it is",
        "I'm comfortable with those amounts and would like to save the plan",
    ), 1):
        steps = create_steps() + [step("yes", REVIEW), save_step(reply), income_view()]
        cases.append(Scenario(f"affirmative-{i:02}", tuple(steps), "language"))
    for i, reply in enumerate((
        "tes", "bes", "yss", "yse", "maybe", "yes?",
        "Looks good but don't save it yet", "yes, don't save it",
        "Keep it if my rent goes down", "I'm not ready to save",
    ), 1):
        steps = create_steps() + [
            step("yes", REVIEW),
            step(reply, slots={"budget_stage": "reviewing", "budget_saved": False},
                 forbids=(SAVED, DISCARDED), pending="none"),
            save_step("Sure keep it"),
            income_view(),
        ]
        cases.append(Scenario(f"uncertain-{i:02}", tuple(steps), "language"))
    for i, reply in enumerate((
        "My parents pay for my insurance", "My father covers my insurance",
        "I don't personally pay anything for insurance",
        "Insurance is entirely covered by my family", "Nothing",
        "i dont pay insurancee",
    ), 1):
        steps = create_steps(insurance_reply=reply) + [step("yes", REVIEW), save_step()]
        cases.append(Scenario(f"zero-insurance-{i:02}", tuple(steps), "language"))
    for i, reply in enumerate((
        "No, leave it as it is", "No, keep the current split", "Please don't change it",
        "No thanks", "I'd prefer you left that amount alone",
        "Don't touch the fixed amount; leave the split unchanged",
    ), 1):
        steps = fixed_setup() + [
            step("change my split", SPLIT_EDIT),
            step("Add more to savings from social activities", PERMISSION, pending="release"),
            step(reply, REVIEW, slots=allocations(500, 150, 400), pending="none",
                 forbids=(PERMISSION, SAVED)),
            save_step(),
        ]
        cases.append(Scenario(f"permission-refusal-{i:02}", tuple(steps), "language"))
    priority_steps = create_steps() + [
        step("yes", REVIEW, slots=allocations(420, 367.5, 262.5)),
        step("prioritize savings please", REVIEW, slots={"savings": 472.5}),
        step("and prioritize unexpected expenses on the 2nd place", REVIEW,
             slots={**allocations(210, 367.5, 472.5),
                    "budget_priority_order": ["savings", "unexpected_expenses", "social_activities"]}),
        step("put exactly 400 euros into savings", REVIEW,
             slots={**allocations(250.01, 399.99, 400), "fixed_savings": 400}),
        step("a little more for social activities", REVIEW,
             slots={**allocations(271.01, 378.99, 400), "fixed_savings": 400}),
        step("change social activities to 500", r"apply this proposed split", pending="rank",
             slots=allocations(271.01, 378.99, 400)),
        step("No, keep the current split", REVIEW, pending="none",
             slots=allocations(271.01, 378.99, 400), forbids=(r"apply this proposed split",)),
        save_step("I'm happy with this"),
    ]
    cases.append(Scenario("ranked-priorities-and-unapproved-proposal", tuple(priority_steps), "language"))
    for message, target in (
        ("allocate 100% of my remaining budget to savings", "savings"),
        ("move everything to social activities", "social_activities"),
        ("put all my available money into unexpected expenses", "unexpected_expenses"),
    ):
        steps = create_steps() + [
            step("yes", REVIEW),
            step(message, REVIEW, slots={**{key: 1050 if key == target else 0 for key in CATEGORIES},
                                         "fixed_" + target: 1050},
                 pending="none", forbids=(PERMISSION, r"apply this proposed split")),
            save_step("sure keep it"),
        ]
        cases.append(Scenario("whole-allocation-" + target, tuple(steps), "language"))
    return cases


def selected_cases(suite: str, filters: list[str]) -> list[Scenario]:
    smoke = smoke_scenarios()
    all_cases = {"quick": smoke[:1], "smoke": smoke,
                 "cancellation": cancellation_scenarios(),
                 "language": language_scenarios()}
    all_cases["full"] = smoke + all_cases["cancellation"] + all_cases["language"]
    return [c for c in all_cases[suite]
            if not filters or any(f.lower() in c.name.lower() for f in filters)]


class Failure(Exception):
    """An assertion about the actual bot failed."""


def matches(pattern: str, text: str) -> bool:
    return bool(re.search(pattern, text, flags=re.IGNORECASE))


def numeric(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        raise InvalidOperation
    number = Decimal(str(value))
    if not number.is_finite():
        raise InvalidOperation
    return number


def slot_equal(key: str, got: Any, expected: Any) -> bool:
    if got is None or expected is None:
        return got is expected
    if key in MONEY:
        try:
            return numeric(got) == numeric(expected)
        except (InvalidOperation, ValueError):
            return False
    if isinstance(expected, bool):
        return got is expected
    return got == expected


def require_slots(actual: dict, expected: dict) -> None:
    for key, value in expected.items():
        if not slot_equal(key, actual.get(key), value):
            raise Failure(f"Slot {key}: expected {value!r}, got {actual.get(key)!r}")


def verify_invariants(slots: dict) -> None:
    # During partial entry the totals may be absent. At a completed review
    # or after saving they must agree with the base expenses and allocation.
    if slots.get("budget_stage") != "reviewing" and not slots.get("budget_saved"):
        return
    if any(slots.get(k) is None for k in BASE + ("total_expenses", "remaining_budget")):
        raise Failure("Reviewing or saved budget is missing income, an expense, or a required total")
    else:
        try:
            income, rent, insurance, groceries = (numeric(slots[k]) for k in BASE)
            total = numeric(slots["total_expenses"])
            available = numeric(slots["remaining_budget"])
        except (InvalidOperation, ValueError) as exc:
            raise Failure("Non-numeric financial state") from exc
        if any(v < 0 for v in (income, rent, insurance, groceries)):
            raise Failure("A monthly amount became negative")
        if total != rent + insurance + groceries or available != income - total:
            raise Failure("Expenses/remaining budget do not agree with the financial inputs")
        parts = [slots.get(k) for k in CATEGORIES]
        if all(v is not None for v in parts):
            try:
                amounts = [numeric(v) for v in parts]
                if any(v < 0 for v in amounts) or sum(amounts) != max(Decimal(0), available):
                    raise Failure("The three allocations are negative or do not sum to available money")
                for key, value in zip(CATEGORIES, amounts):
                    lock = slots.get(f"fixed_{key}")
                    if lock is not None and numeric(lock) != value:
                        raise Failure(f"Exact allocation for {key} was silently changed")
            except (InvalidOperation, ValueError) as exc:
                raise Failure("Invalid allocation number") from exc
        elif any(v is not None for v in parts):
            raise Failure("Only some categories were allocated")


def assert_response(s: Step, messages: list[str], slots: dict, checkpoint: dict | None) -> dict | None:
    text = "\n".join(messages)
    if not text.strip():
        raise Failure("No text response from the chatbot")
    if matches(TECH_ERROR, text):
        raise Failure("The bot returned a technical/network error")
    if matches(LEAK, text):
        raise Failure("An internal variable/action name appeared in a user-facing reply")
    # Duplicate prompts within the same response are never useful.
    questions = [re.sub(r"\s+", " ", q.lower()).strip() for q in re.findall(r"[^?\n]+\?", text)]
    if len(questions) != len(set(questions)) or any(
        len(re.findall(pattern, text, flags=re.IGNORECASE)) > 1
        for pattern in (INCOME, RENT, INSURANCE, GROCERIES, MENU, REVIEW, SUGGEST,
                        PERMISSION, EDIT_FIELD, EDIT_AMOUNT, SPLIT_EDIT)
    ):
        raise Failure("The bot repeated a question within one turn")
    for pattern in s.expects:
        if not matches(pattern, text):
            raise Failure(f"Expected response matching {pattern!r} was absent")
    for pattern in s.forbids:
        if matches(pattern, text):
            raise Failure(f"Unexpected response matching {pattern!r}")
    require_slots(slots, s.slots)
    if s.pending is not None:
        pending = slots.get("pending_split_change")
        actual_kind = pending.get("kind") if isinstance(pending, dict) else "none" if pending is None else "invalid"
        if actual_kind != s.pending:
            raise Failure(f"Expected pending adjustment {s.pending!r}, got {actual_kind!r}")
    verify_invariants(slots)
    current_saved = slots.get("saved_budget_snapshot")
    if s.capture:
        if not isinstance(current_saved, dict):
            raise Failure("Bot claimed to save but no saved budget snapshot exists")
        if slots.get("budget_saved") is not True:
            raise Failure("Saved budget flag is not true")
        require_slots(slots, {k: current_saved.get(k) for k in SNAPSHOT})
        return copy.deepcopy(current_saved)
    if checkpoint is not None and current_saved != checkpoint:
        raise Failure("Previously saved budget changed without an expected save confirmation")
    if s.restored:
        if checkpoint is None:
            raise Failure("Test definition error: restoration without saved checkpoint")
        require_slots(slots, {k: checkpoint.get(k) for k in SNAPSHOT})
        require_slots(slots, {"budget_saved": True, "budget_stage": None})
    return checkpoint


class RasaClient:
    def __init__(self, base: str, timeout: float, token: str | None = None):
        parsed = urlsplit(base)
        if parsed.scheme not in ("http", "https") or parsed.hostname not in ("localhost", "127.0.0.1", "::1") or parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError("Use a local Rasa server URL, e.g. http://127.0.0.1:5005, inside your development Codespace")
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.token = token

    def request(self, path: str, payload: dict | None = None, params=None):
        params = dict(params or {})
        if self.token:
            params["token"] = self.token
        url = self.base + path + ("?" + urlencode(params) if params else "")
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = Request(url, data=data, headers={"Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urlopen(req, timeout=self.timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            raise Failure(f"{path}: HTTP {exc.code}. Check the running Rasa and action servers.") from None
        except (URLError, TimeoutError, OSError) as exc:
            # Do not log request URLs with authentication tokens, or retry a
            # timed-out user message: the server might still be processing it.
            raise Failure(f"{path}: {type(exc).__name__}. Check server availability or increase --timeout.") from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise Failure(f"{path}: invalid JSON response") from None

    def send(self, sender: str, message: str) -> tuple[list[str], float]:
        started = time.monotonic()
        result = self.request("/webhooks/rest/webhook", {
            "sender": sender, "message": message, "metadata": {"source": "live-budget-regression"},
        })
        elapsed = time.monotonic() - started
        if not isinstance(result, list) or any(not isinstance(item, dict) for item in result):
            raise Failure("REST webhook response was not a list of message objects")
        return [item["text"] for item in result if isinstance(item.get("text"), str)], elapsed

    def slots(self, sender: str) -> dict:
        result = self.request("/conversations/" + quote(sender, safe="") + "/tracker",
                              params={"include_events": "NONE"})
        if not isinstance(result, dict) or not isinstance(result.get("slots"), dict):
            raise Failure("Tracker API did not return slots. Start Rasa with --enable-api.")
        return result["slots"]

    def preflight(self) -> None:
        # Check the API before starting. Some tracker stores reject an
        # unknown sender, so read the tracker only after the first real turn.
        self.request("/status")


def run_case(client: RasaClient, case: Scenario, repeat: int, slow_seconds: float,
             fail_slow: bool, verbose: bool) -> dict:
    sender = "piggybank-test-" + uuid4().hex
    report = {"case": case.name, "group": case.group, "repeat": repeat,
              "sender": sender, "status": "passed", "turns": [], "failure": None}
    checkpoint = None
    for i, s in enumerate(case.steps, 1):
        print(f"  {i:02}/{len(case.steps):02} {s.message}", flush=True)
        record = {"step": i, "user": s.message, "bot": [], "seconds": None, "slots": {}}
        report["turns"].append(record)
        started = time.monotonic()
        try:
            messages, elapsed = client.send(sender, s.message)
            record["bot"] = messages
            record["seconds"] = round(elapsed, 3)
            slots = client.slots(sender)
            # Only synthetic application state; never dump full tracker logs,
            # prompt contents, API tokens, model details or environment data.
            record["slots"] = {key: slots.get(key) for key in
                               (*SNAPSHOT, "budget_stage", "budget_question", "review_phase",
                                "budget_saved", "pending_split_change", "saved_budget_snapshot")}
            checkpoint = assert_response(s, messages, slots, checkpoint)
            if verbose:
                print("    Bot: " + "\n         ".join(messages), flush=True)
            if elapsed >= 120:
                print(f"    WARNING: {elapsed:.1f}s exceeds the Flask proxy's 120s timeout", flush=True)
            if elapsed >= slow_seconds:
                print(f"    SLOW: {elapsed:.1f}s", flush=True)
                if fail_slow:
                    raise Failure(f"Response took {elapsed:.1f}s (limit {slow_seconds:g}s)")
        except Failure as exc:
            if record["seconds"] is None:
                record["seconds"] = round(time.monotonic() - started, 3)
                record["duration_is_failed_request"] = True
            report["status"] = "failed"
            report["failure"] = {"step": i, "user": s.message, "reason": str(exc)}
            print(f"    FAIL: {exc}", flush=True)
            if record["bot"]:
                print("    Bot: " + "\n         ".join(record["bot"]), flush=True)
            break  # do not cause cascading failures by continuing on a broken conversation
        except KeyboardInterrupt:
            report["status"] = "interrupted"
            report["failure"] = {"step": i, "user": s.message, "reason": "Interrupted by user"}
            break
    return report


def persist(path: Path, reports: list[dict], args, expected_total: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    results = [r for result in reports for r in result["turns"] if r["seconds"] is not None]
    times = sorted(r["seconds"] for r in results if not r.get("duration_is_failed_request"))
    payload = {
        "suite": args.suite, "planned_scenarios": expected_total,
        "completed_scenarios": len(reports),
        "passed": sum(r["status"] == "passed" for r in reports),
        "failed": sum(r["status"] == "failed" for r in reports),
        "interrupted": sum(r["status"] == "interrupted" for r in reports),
        "measured_turns": len(times),
        "slow_turns": sum(t >= args.slow_seconds for t in times),
        "max_response_seconds": max(times, default=None),
        "scenarios": reports,
    }
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def self_test() -> int:
    class RunnerTests(unittest.TestCase):
        def setUp(self):
            self.state = {"monthly_income": "1500", "rent": "450", "insurance": "0",
                          "groceries": "0", "remaining_budget": 1050, "total_expenses": 450,
                          **allocations(420, 367.5, 262.5),
                          "budget_stage": "reviewing", "budget_saved": False}
        def test_numeric_comparisons(self):
            require_slots(self.state, {"monthly_income": 1500, "savings": "262.50"})
            with self.assertRaises(Failure):
                require_slots(self.state, {"insurance": True})
        def test_invariants(self):
            verify_invariants(self.state)
            with self.assertRaises(Failure):
                verify_invariants(dict(self.state, savings=1))
            with self.assertRaises(Failure):
                verify_invariants(dict(self.state, rent=500))
        def test_duplicate_question_and_internal_name(self):
            s = step("1500")
            for messages in (["What now?", "What now?"], ["Ok, updating monthly_income to 1500."], []):
                with self.assertRaises(Failure):
                    assert_response(s, messages, self.state, None)
        def test_snapshot_mutation_and_false_success(self):
            saved = dict(self.state, budget_stage=None, budget_saved=True)
            snap = {k: saved.get(k) for k in SNAPSHOT}
            saved["saved_budget_snapshot"] = snap
            checkpoint = assert_response(save_step(), [
                "Perfect! You have your monthly budget plan now.", "What would you like help with?"
            ], saved, None)
            assert_response(income_view(), ["Your monthly income is €1,500.00."], saved, checkpoint)
            with self.assertRaises(Failure):
                assert_response(income_view(), ["Your monthly income is €1,500.00."],
                                dict(saved, saved_budget_snapshot=dict(snap, rent=10)), checkpoint)
            with self.assertRaises(Failure):
                assert_response(save_step(), ["Perfect! You have your monthly budget plan now.",
                                              "Would you like to save this budget, or change something first?"],
                                saved, None)
        def test_suite_size_and_unique_names(self):
            cases = selected_cases("full", [])
            self.assertEqual(len(cancellation_scenarios()), 50)
            self.assertEqual(len({c.name for c in cases}), len(cases))
            self.assertTrue(all(c.steps for c in cases))
        def test_reject_remote_url(self):
            with self.assertRaises(ValueError):
                RasaClient("https://example.com", 1)
        def test_live_http_transport_and_failure_detection(self):
            from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
            from threading import Thread
            import contextlib
            import io
            received = []
            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *_):
                    pass
                def respond(self, obj):
                    data = json.dumps(obj).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                def do_POST(self):
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    received.append((self.path, body))
                    self.respond([{"text": "What is your total monthly income (euros)?"}])
                def do_GET(self):
                    if self.path.startswith("/status"):
                        self.respond({"model_file": "fake-model-for-harness-test"})
                    else:
                        self.respond({"slots": {"budget_stage": "collecting"}})
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                client = RasaClient(f"http://127.0.0.1:{server.server_port}", 3)
                client.preflight()
                good = Scenario("mock-correct", (step("create budget", INCOME,
                                                         slots={"budget_stage": "collecting"}),), "test")
                bad = Scenario("mock-broken", (step("create budget", RENT),
                                                step("should not be sent")), "test")
                with contextlib.redirect_stdout(io.StringIO()):
                    first = run_case(client, good, 1, 10, False, False)
                    second = run_case(client, bad, 1, 10, False, False)
                self.assertEqual(first["status"], "passed")
                self.assertEqual(second["status"], "failed")
                self.assertEqual(len(received), 2)
                self.assertEqual(len(second["turns"]), 1)
                self.assertNotEqual(received[0][1]["sender"], received[1][1]["sender"])
                self.assertTrue(all(path == "/webhooks/rest/webhook" for path, _ in received))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(RunnerTests))
    return 0 if result.wasSuccessful() else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=["quick", "smoke", "cancellation", "language", "full"], default="smoke")
    parser.add_argument("--case", action="append", default=[], help="Filter case names by substring (repeatable)")
    parser.add_argument("--list", action="store_true", help="List selected cases and estimated turn count")
    parser.add_argument("--repeat", type=int, default=1, help="Repeat every scenario using fresh sender IDs")
    parser.add_argument("--base-url", default="http://127.0.0.1:5005")
    parser.add_argument("--timeout", type=float, default=150, help="HTTP request timeout in seconds")
    parser.add_argument("--slow-seconds", type=float, default=10, help="Warn about responses beyond this threshold")
    parser.add_argument("--fail-slow", action="store_true", help="Also fail scenarios that exceed --slow-seconds")
    parser.add_argument("--stop-on-failure", action="store_true")
    parser.add_argument("--verbose", action="store_true", help="Print all successful bot messages")
    parser.add_argument("--report", type=Path, default=Path("piggybank-live-report.json"))
    parser.add_argument("--self-test", action="store_true", help="Test the test runner itself; no live bot required")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if args.repeat < 1 or args.timeout <= 0 or args.slow_seconds <= 0:
        parser.error("--repeat must be positive, and timeout/slow-seconds must be greater than zero")
    cases = selected_cases(args.suite, args.case)
    if not cases:
        parser.error("No scenarios matched --case; use --list to see available names.")
    planned = len(cases) * args.repeat
    turns = sum(len(c.steps) for c in cases) * args.repeat
    print(f"{args.suite}: {planned} scenarios, up to {turns} user turns.", flush=True)
    if args.list:
        for c in cases:
            print(f"  {c.name:45} {len(c.steps)} turns")
        return 0
    try:
        client = RasaClient(args.base_url, args.timeout, os.getenv("RASA_TEST_TOKEN"))
        client.preflight()
    except (Failure, ValueError) as exc:
        print(f"Cannot start live tests: {exc}\nMake sure Rasa is running with --enable-api and the action server is running.", file=sys.stderr)
        return 2
    reports = []
    stop = False
    for repeat in range(1, args.repeat + 1):
        for case in cases:
            print(f"\n[{len(reports)+1}/{planned}] {case.name} (run {repeat})", flush=True)
            report = run_case(client, case, repeat, args.slow_seconds, args.fail_slow, args.verbose)
            reports.append(report)
            persist(args.report, reports, args, planned)
            print(f"  {report['status'].upper()}", flush=True)
            if report["status"] == "interrupted" or (args.stop_on_failure and report["status"] == "failed"):
                stop = True
                break
        if stop:
            break
    passed = sum(r["status"] == "passed" for r in reports)
    failed = sum(r["status"] == "failed" for r in reports)
    print(f"\n{passed} passed, {failed} failed, {planned - len(reports)} not run. Report: {args.report}", flush=True)
    measured = [t for r in reports for t in r["turns"] if t["seconds"] is not None
                and not t.get("duration_is_failed_request")]
    if measured:
        slow = sum(t["seconds"] >= args.slow_seconds for t in measured)
        print(f"Latency: {slow}/{len(measured)} responses >= {args.slow_seconds:g}s; slowest {max(t['seconds'] for t in measured):.1f}s.", flush=True)
    if any(r["status"] == "interrupted" for r in reports):
        return 130
    return 1 if failed or len(reports) != planned else 0


if __name__ == "__main__":
    sys.exit(main())
