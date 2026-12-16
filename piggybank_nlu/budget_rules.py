"""Small, conservative language rules shared by NLU and action handlers."""
import re

CATEGORY = r"(?:social activities|social spending|parties|unexpected expenses|emergency expenses|savings)"
KEYS = {"social activities": "social_activities", "social spending": "social_activities",
        "parties": "social_activities", "unexpected expenses": "unexpected_expenses",
        "emergency expenses": "unexpected_expenses", "savings": "savings"}
AMOUNT = r"[0-9]+(?:[.,][0-9]{1,2})?"
FOREIGN_OR_PERIOD = re.compile(r"\b(?:dollars?|usd|pounds?|gbp|ron|lei|yen|jpy|chf|francs?|inr|rupees?|cad|aud|weekly|yearly|per week|per year|a week|a year)\b|[$£¥]", re.I)


def clean(text):
    text = " ".join(str(text or "").lower().replace("’", "'").split()).rstrip("?.!").strip()
    return re.sub(r"\bi'd (?=like\b)", "i would ", text)


# Common conversational affirmations are valid words, not misspellings.
AFFIRMATIVES = {"yes", "yeah", "yep", "yup", "yea", "okay", "ok"}


def affirmative_reply(text):
    return not str(text or "").strip().endswith("?") and clean(text) in AFFIRMATIVES


def possible_confirmation_typo(text):
    """Detect one edit (including adjacent transposition) from 'yes'.
    Only used to ask for clarification, never to authorize any state change.
    """
    text = clean(text)
    if affirmative_reply(text) or not re.fullmatch(r"[a-z ]{2,4}", text):
        return False
    target = "yes"
    if len(text) == len(target):
        mismatches = [i for i, (a, b) in enumerate(zip(text, target)) if a != b]
        return len(mismatches) == 1 or any(
            text[:i] + text[i+1] + text[i] + text[i+2:] == target
            for i in range(len(text)-1)
        )
    longer, shorter = (text, target) if len(text) > len(target) else (target, text)
    return len(longer) == len(shorter) + 1 and any(
        longer[:i] + longer[i+1:] == shorter for i in range(len(longer))
    )


def bare_zero_reply(text):
    # No named field or inferred financial amount: usable only by an active
    # amount collect step or an already identified edit field.
    return bool(re.fullmatch(
        r"(?:nothing|zero|no cost|i pay nothing|i (?:don'?t|do not) pay anything(?: for it)?)",
        clean(text),
    ))


def standalone_amount(text):
    """Recognize a complete answer to an amount question, not an edit request.

    Return a normalized decimal string or a validation sentinel. Never
    extract a number from an unrelated sentence or a multi-amount reply.
    """
    if str(text or "").strip().endswith("?"):
        return None
    text = clean(text)
    if bare_zero_reply(text):
        return "0"
    prefix = r"(?:(?:um+m*|uh+|well|ok(?:ay)?|actually)[, ]+|(?:i think|i would say|it is|it's|its|that is|that's|about|around|approximately|roughly|nearly|just|exactly) )*"
    money = r"(?P<sign>[-−]|minus |negative )?\s*(?P<currency>€|[$£¥])?\s*(?P<amount>[0-9]+(?:[.,][0-9]{1,2})?)"
    suffix = r"(?:\s*(?:euros?|eur|€|dollars?|usd|pounds?|gbp|ron|lei|yen|jpy|chf|francs?|inr|rupees?|cad|aud))?(?:\s+(?:a month|per month|monthly|a week|per week|weekly|a year|per year|yearly))?(?:[, ]+(?:max|maximum|i said|please|ok(?:ay)?))?"
    match = re.fullmatch(prefix + money + suffix, text)
    if not match:
        return None
    if match["sign"]:
        return "negative"
    if FOREIGN_OR_PERIOD.search(text):
        return "invalid"
    return match["amount"].replace(",", ".")


# Compose acknowledgments, positive assessments, and explicit keep/save
# commands instead of enumerating each complete sentence.
_REVIEW_ACK = r"(?:yes|yeah|yep|yup|yea|sure(?: thing)?|ok(?:ay)?|of course|absolutely|definitely|great|perfect)"
_REVIEW_POLITE = r"(?:please|thanks|thank you)"
# The subject, positive assessment and object vary independently. Only
# complete, unqualified assessments or explicit keep/save requests match.
_REVIEW_OBJECT = (
    r"(?:it|that|this|(?:this|that|my|the|our) (?:current |proposed |monthly )?"
    r"(?:budget|plan|split)|(?:these|those|the|current|proposed) amounts)"
)
_REVIEW_EVALUATION = (
    r"(?:(?:it |that |this |everything )?looks? (?:good|fine|right|ok(?:ay)?|perfect)(?: to me)?"
    r"|(?:that'?s|it'?s|this is|everything is) (?:good|fine|right|perfect|ok(?:ay)?)"
    r"|(?:(?:that|this|it) )?(?:sounds?|seems?) (?:good|fine|right|perfect|ok(?:ay)?)(?: to me)?"
    r"|all good|(?:i am|i'm|im) (?:happy|satisfied|comfortable|content|fine) with " + _REVIEW_OBJECT +
    r"|works for me|(?:that|this|it) works(?: for me)?"
    r"|(?:these|those|the) amounts work for me"
    r"|(?:that'?s|it'?s|this is) (?:exactly |just )?what i (?:wanted|want|was looking for))"
)
_REVIEW_KEEP_SAVE = (
    r"(?:(?:let'?s|(?:i )?(?:want|would like) to|you can|go ahead and|i said|please) )*"
    r"(?:keep|save)(?: (?:it|this|that|(?:my|the|this|that|our) (?:current |monthly )?(?:budget|split|plan)))?"
    r"(?: (?:as (?:it is|is)|like (?:this|that)|the way it is|for now))?"
)

def _review_clause(text):
    """Remove only surrounding politeness and affirmative discourse markers."""
    text = clean(text)
    text = re.sub(r"(?:[,; ]+" + _REVIEW_POLITE + r")+$", "", text)
    text = re.sub(r"^(?:" + _REVIEW_ACK + r"[,; ]+|" + _REVIEW_POLITE + r"[,; ]+)+", "", text)
    return text


def save_confirmation(text):
    """An explicit command to keep/save; not permission to apply a proposal."""
    if str(text or "").strip().endswith("?"):
        return False
    clause = _review_clause(text)
    # A positive assessment may precede the explicit command.
    return bool(re.fullmatch(
        r"(?:" + _REVIEW_EVALUATION + r"[,; ]+(?:and )?)?" + _REVIEW_KEEP_SAVE,
        clause,
    ))


def confirmation(text):
    """Recognize unqualified affirmative replies, not mixed or negative ones."""
    if str(text or "").strip().endswith("?"):
        return False
    normalized = clean(text)
    # A pure acknowledgment can carry politeness or an instruction to proceed.
    acknowledgment = re.fullmatch(
        r"(?:" + _REVIEW_ACK + r"(?:[,; ]+" + _REVIEW_ACK + r")*(?:[,; ]+(?:go ahead|go for it))?|go ahead|go for it)"
        r"(?:[,; ]+" + _REVIEW_POLITE + r")*",
        normalized,
    )
    return bool(acknowledgment or re.fullmatch(_REVIEW_EVALUATION, _review_clause(text)))


def negative_amount_reply(text):
    """Detect a written negative money amount; never silently drop its sign."""
    return bool(re.search(r"(?:^|\s|€)(?:[-−]\s*€?\s*|minus\s+|negative\s+)" + AMOUNT + r"(?![\d.,])", clean(text)))


BASE_FIELDS = r"(?:income|salary|rent|insurance|groceries)"
BASE_FIELD_MAP = {"income": "income", "salary": "income", "rent": "rent", "insurance": "insurance", "groceries": "groceries"}


def parse_base_edit(text):
    """Return one explicitly named field and one requested amount, if clear.

    Do not infer a replacement from a question, a conditional, a historical
    comparison, a foreign currency, or an uncertain payment frequency.
    """
    text = clean(text)
    if re.search(r"\b(?:don't|dont|do not|never|if|unless|instead of|used to|yesterday|last week|last month)\b", text):
        return None
    if FOREIGN_OR_PERIOD.search(text):
        return None
    prefix = r"(?:(?:wait|well|oh|actually|please)[, ]+|(?:can|could|would) you |i (?:want|would like) (?:you )?to )*"
    verb = r"(?:change|update|edit|modify|adjust|round|correct|set|put|make)"
    money = r"(?:€\s*)?(-?"+AMOUNT+r")(?:\s*(?:euros?|€))?"
    match = re.fullmatch(prefix + verb + r" (?:my |the )?(?:monthly )?("+BASE_FIELDS+r")(?: amount)? (?:to |at |as |down as )?"+money+r"(?: please)?", text)
    if match:
        return BASE_FIELD_MAP[match.group(1)], match.group(2).replace(",", ".")
    match = re.fullmatch(prefix + verb + r" (?:my |the )?(?:monthly )?("+BASE_FIELDS+r")(?: amount)?(?: please)?", text)
    if match:
        return BASE_FIELD_MAP[match.group(1)], None
    # Explicit instruction referring back to a named expense in the same
    # utterance: the value is chosen by the user, not inferred from 'sometimes'.
    match = re.fullmatch(prefix + r"(?:sometimes )?i (?:actually |sometimes )?(?:pay|spend|earn)(?: more| less)?(?: for| on)? (?:my )?("+BASE_FIELDS+r")[, ]+(?:so |and )?(?:just )?(?:put|set|record) (?:it|that) (?:down )?(?:as|to|at) "+money, text)
    if match:
        return BASE_FIELD_MAP[match.group(1)], match.group(2).replace(",", ".")
    match = re.fullmatch(prefix + r"i (?:actually )?pay "+money+r" for (?:my )?("+BASE_FIELDS+r")", text)
    if match:
        return BASE_FIELD_MAP[match.group(2)], match.group(1).replace(",", ".")
    match = re.fullmatch(r"(?:(?:wait|well|oh|actually)[, ]+)+my (?:monthly )?("+BASE_FIELDS+r") is "+money, text)
    if match:
        return BASE_FIELD_MAP[match.group(1)], match.group(2).replace(",", ".")
    # Irregular payments are a reason to clarify the MONTHLY budget amount,
    # not to assume that a single payment recurs every month.
    match = re.fullmatch(prefix + r"(?:i sometimes|sometimes i) (?:pay|spend)(?: for)? (?:my )?("+BASE_FIELDS+r")(?: "+money+r")?", text)
    if match:
        return BASE_FIELD_MAP[match.group(1)], None
    return None


def generic_split_edit(text):
    return bool(re.fullmatch(
        r"(?:(?:can|could|may) i |(?:can|could|would) you |i (?:want|would like) to |please )?"
        r"(?:change|edit|update|modify|adjust|revise) (?:my |the )?(?:monthly )?(?:budget )?(?:split|allocations?|savings split)(?:[, ]+(?:please|actually|now))?",
        clean(text)))


# Accept exactly one accidentally duplicated character in a known expense
# name, only inside the existing complete zero-payment statement grammar.
# Never apply fuzzy matching to unrelated words, amounts or intent labels.
_ZERO_EXPENSE_SPELLINGS = {
    spelling: field
    for field in ("rent", "insurance", "groceries")
    for spelling in (field, *(field[:i] + field[i] + field[i:] for i in range(len(field))))
}
_ZERO_EXPENSE_PATTERN = (
    r"(?:my (?:own )?|the )?(?:monthly )?("
    + "|".join(map(re.escape, _ZERO_EXPENSE_SPELLINGS)) + ")"
)


def zero_edit(text):
    """Recognize explicit zero-expense corrections, not bare zero answers."""
    is_question = str(text or "").strip().endswith("?")
    text = clean(text)
    if re.search(r"\d|\b(?:if|maybe|sometimes|yet|used to|but|however|unless|except)\b", text):
        return None
    # Polite hesitation and a third-party explanation do not change who pays.
    text = re.sub(r"^(?:wait[, ]+|oh[, ]+|well[, ]+)+", "", text)
    # Covering a named expense can be expressed in either active or
    # passive voice. Match complete coverage, not partial reimbursement.
    person = (
        r"(?:my (?:parents?|family|mother|father|partner|employer|company|work|school)"
        r"|someone else|they)"
    )
    expense = _ZERO_EXPENSE_PATTERN
    full_cover = r"(?:(?:already|fully|entirely|completely) )*"
    no_personal_payment = (
        r"(?:[, ]+so (?:nothing|zero|i pay nothing|i (?:don'?t|do not) "
        r"(?:personally )?pay(?: anything| anything for it| for it)?))?"
    )
    if not is_question:
        for pattern in (
            r"(?:actually[, ]+)?" + person + " " + full_cover
            + r"(?:covers?|pays? for|pays?) (?:all of )?" + expense,
            r"(?:actually[, ]+)?" + expense + r" (?:is|gets) " + full_cover
            + r"(?:covered|paid(?: for)?) by " + person,
        ):
            match = re.fullmatch(pattern + no_personal_payment, text)
            if match:
                return _ZERO_EXPENSE_SPELLINGS[match.group(1)]
    main, separator, reason = re.split(r"\b(because|since)\b", text, maxsplit=1) if re.search(r"\b(?:because|since)\b", text) else (text, "", "")
    if separator and re.fullmatch(
        r"(?:my (?:parents?|family|mother|father|partner|employer|company|work|school)|someone else|they)(?: already)? (?:covers?|pays? for|pays?) (?:it|that|my (?:rent|insurance|groceries))",
        reason.strip(),
    ):
        text = main.rstrip(" ,")
    if not is_question or re.search(
        r"[, ]+(?:can|could) you (?:change|update|correct) it$",
        text
    ):
        match = re.fullmatch(
            r"(?:actually[, ]+)?i (?:(?:actually|personally) )*"
            r"(?:(?:don'?t|do not) (?:(?:actually|personally) )*(?:have to )?pay(?: anything)?"
            r"|pay nothing|pay no money)(?: for| towards?| on)? " + expense
            + r"(?:[, ]+actually)?(?:[, ]+(?:can|could) you (?:change|update|correct) it)?",
            text,
        )
        if match:
            return _ZERO_EXPENSE_SPELLINGS[match.group(1)]
    match = re.fullmatch(
        r"(?:please )?(?:update|change|correct|set) " + expense
        + r" (?:because|since) i (?:don'?t|do not) pay(?: anything)?(?: for it)?",
        text,
    )
    return _ZERO_EXPENSE_SPELLINGS[match.group(1)] if match else None


def explicit_cancel(text):
    """Recognize a complete cancellation instruction, never a guess or typo."""
    if str(text or "").strip().endswith("?"):
        return False
    return bool(re.fullmatch(
        r"(?:(?:actually|wait|well|oh|please)[, ]+|(?:i (?:want|would like) to|let'?s) )*"
        r"(?:never ?mind|forget it|stop|cancel|cancel (?:the |my |this |the current |these |all )?"
        r"(?:budget(?: draft)?|draft(?: budget)?|changes?|edits?)"
        r"|discard (?:the |my |this |these |all )?(?:budget(?: draft)?|draft(?: budget)?|changes?|edits?)"
        r"|forget (?:this|the|my) (?:budget|draft)|stop creating (?:this|the|my) budget)"
        r"(?:[, ]+please)?",
        clean(text),
    ))


def create_budget_request(text):
    """Clear requests for a new budget, not generic uses of 'budget'."""
    return bool(re.fullmatch(
        r"(?:(?:i (?:(?:want|would like) to|wanna) |please |(?:can|could) (?:you|i) ))?"
        r"(?:create|make|start|set up) (?:a |my |the )?(?:new )?(?:monthly )?budget(?: please)?",
        clean(text),
    ))


def allocation_setup_request(text):
    """Classify explicit split setup vs a short contextual follow-up."""
    text = clean(text)
    text = re.sub(r"^(?:(?:ok(?:ay)?|sure|yes)[, ]+|then |let'?s |please |i (?:want|would like) to |(?:can|could) you )+", "", text)
    if re.fullmatch(r"(?:set|set up|allocate|divide|split) (?:them|those)(?: then)?", text):
        return "followup"
    if re.fullmatch(r"(?:set up|set|create|make|suggest|allocate|divide) (?:my |the |a )?(?:budget split|split|allocations|remaining (?:money|budget)|unallocated (?:money|budget))(?: now| then| please)?", text):
        return "explicit"
    return None


def generic_edit(text):
    return bool(re.fullmatch(r"(?:(?:can|could|may) i |(?:can|could|would) you |i (?:want|would like) to |please )?(?:change|edit|update|modify|adjust) (?:my |the )?(?:monthly )?budget(?: please)?", clean(text)))


def explicit_base_edit(text):
    text = clean(text)
    if parse_base_edit(text) is not None:
        return True
    if zero_edit(text):
        # A plain named zero reply is also a valid collect response: let the
        # active collect action handle it, unless there is an explicit edit cue.
        return bool(re.search(r"\b(?:change|update|correct|set|actually|because|since|so)\b", text))
    return bool(re.fullmatch(r"(?:(?:can|could|would) you |i (?:want|would like) to |please |actually[, ]+)?(?:change|update|edit|modify|adjust|round|correct|set) (?:my |the )?(?:monthly )?(?:income|rent|insurance|groceries)(?: amount)?(?: (?:to |at )?(?:€\s*)?" + AMOUNT + r"(?:\s*(?:euros?|€))?)?(?: please)?", text))


def explicit_split_request(text):
    """Parse complete exact requests and safe combined release/rank commands."""
    text = clean(text)
    if FOREIGN_OR_PERIOD.search(text) or re.search(r"\b(?:never|don'?t|do not|not yet|if|instead of)\b", text):
        return None
    text = re.sub(r"^(?:actually[, ]+|please |(?:can|could|would) you |i (?:want|would like) (?:you )?to )+", "", text)
    # Release an exact lock and rank that category in one turn.
    match = re.fullmatch(r"forget (?:the )?(?:" + AMOUNT + r"(?: euros?)?|fixed amount) for (" + CATEGORY + r")[, ]+(?:and |just )*(?:prioriti[sz]e)(?: it(?: above the rest)?| (" + CATEGORY + r")(?: above the rest)?)", text)
    if match:
        key = KEYS[match.group(1)]
        rank = KEYS[match.group(2)] if match.group(2) else key
        return key + "=flexible|rank:" + rank
    match = re.fullmatch(r"(?:make (?:them|all (?:amounts|categories)) (?:all )?flexible|forget (?:all |the )*fixed amounts)(?: and (.*))?", text)
    if match:
        tail = explicit_split_request(match.group(1)) if match.group(1) else None
        return ("release_all|" + tail) if tail else ("release_all" if not match.group(1) else None)
    match = re.fullmatch(r"forget (?:the )?fixed amount for (" + CATEGORY + r")", text)
    if match:
        return KEYS[match.group(1)] + "=flexible"
    match = re.fullmatch(r"(?:the most for|keep prioritizing|keep prioritising) (" + CATEGORY + r")", text)
    if match:
        return "rank:" + KEYS[match.group(1)]
    match = re.fullmatch(r"(?:put|allocate|set|make|change) (?:exactly )?(?:€\s*)?(" + AMOUNT + r")(?:\s*(?:euros?|€))? (?:into|for|towards?|to) (" + CATEGORY + r")", text)
    if match:
        return KEYS[match.group(2)] + "=" + match.group(1).replace(",", ".")
    match = re.fullmatch(r"(?:set|make|change|put|allocate) (" + CATEGORY + r") (?:to |exactly )?(?:€\s*)?(" + AMOUNT + r")(?:\s*(?:euros?|€))?", text)
    if match:
        return KEYS[match.group(1)] + "=" + match.group(2).replace(",", ".")
    return None
