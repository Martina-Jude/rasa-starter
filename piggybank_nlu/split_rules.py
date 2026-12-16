"""Conservative structured split requests; CALM handles other paraphrases.

Parse clause roles rather than applying 'more' to every category mentioned.
A comparison or source is not an increase target.
"""
import re
from piggybank_nlu.budget_rules import (
    AMOUNT, CATEGORY, KEYS, FOREIGN_OR_PERIOD, clean, explicit_split_request,
    negative_amount_reply, _review_clause,
)

CAT = CATEGORY
# "All" always means all money remaining after essential expenses, never
# the user's gross income or money from only one specified donor category.
ALL_FUNDS = (r"(?:everything|all(?: (?:of )?(?:the |my )?(?:(?:remaining|leftover|available) )?"
             r"(?:money|budget|funds|amount))?|(?:the |my )?entire (?:remaining |available )?(?:money|budget|funds)"
             r"|100\s*%(?: of (?:the |my )?(?:remaining |available )?(?:money|budget|funds))?)")
MONEY = r"(?:€\s*)?(" + AMOUNT + r")(?:\s*(?:euros?|eur|€))?"
PREFIX = r"^(?:(?:and|also|actually|well|but|please|just|maybe|i mean)[, ]+|(?:can|could|would) you |i (?:want|would like) (?:you )?to |i (?:also )?want |i(?:'d| would) rather )+"
ALIASES = {**KEYS, "saving": "savings", "social": "social_activities", "unexpected": "unexpected_expenses"}


def named_categories(text):
    return list(dict.fromkeys(KEYS[m.group()] for m in re.finditer(r"\b" + CAT + r"\b", clean(text))))


def category_reply(text):
    text = re.sub(r"^(?:so |then |reduce |take (?:it|money) from |from |the |my )+", "", clean(text))
    text = re.sub(r"(?: please| then| i said)$", "", text)
    return ALIASES.get(text)


def decline_save(text):
    # "Looks good, but don't save it yet" is a refusal to commit, not
    # a request to edit additional fields or discard the current draft.
    return bool(re.search(
        r"(?:^|\b(?:but|however)[, ]+)(?:no[, ]+)?(?:please )?"
        r"(?:don'?t|do not|not ready to|i don'?t want to|i do not want to) save\b",
        clean(text),
    ))



def decline_pending_change(text):
    """Recognize complete refusal clauses without approving any other edit."""
    if str(text or "").strip().endswith("?"):
        return False
    target = (
        r"(?:it|that|things|(?:the|my|this|that) (?:(?:current|previous|proposed|fixed|exact) )?"
        r"(?:change|adjustment|split|allocations?|amount))"
    )
    unchanged = r"(?:as (?:it is|is|they are)|unchanged|like (?:this|that)|alone|the way it is)"
    # Do not interpret "leave the proposed split unchanged" as a refusal:
    # it could be an instruction to apply the proposal as shown.
    preserve_target = (
        r"(?:it|that|things|(?:the|my|this|that) (?:(?:current|previous|fixed|exact) )?"
        r"(?:split|allocations?|amount))"
    )
    preserve = r"(?:please )?(?:leave|keep) " + preserve_target
    # 'Keep it' alone can be a final save. A standalone refusal needs
    # explicit negation or unchanged/alone; after 'no' the short form suffices.
    preserve_explicit = preserve + " " + unchanged
    prohibit = (
        r"(?:please )?(?:don'?t|do not) (?:change|adjust|modify|apply|touch|alter) "
        + target
    )
    prefer = (
        r"i(?:'d| would) (?:prefer (?:you )?|rather )"
        r"(?:left|leave|kept|keep) " + preserve_target + " " + unchanged
    )
    no = r"(?:no|nope|nah)(?:[, ]+(?:thanks|thank you|not now|please))?"
    refusal = (
        r"(?:" + no + r"(?:[,; ]+(?:" + preserve + r"(?: " + unchanged + r")?|" + prohibit + r"))?"
        r"|(?:absolutely|definitely|certainly) not|" + prohibit + "|" + preserve_explicit + "|" + prefer + ")"
    )
    # Coordinated refusal clauses are safe only if every clause is a
    # refusal. A mixed message requesting a new adjustment must not match.
    return bool(re.fullmatch(
        r"(?:(?:actually|well)[, ]+)?"
        + refusal + r"(?:[,;. ]+(?:and )?(?:" + preserve_explicit + "|" + prohibit + r"))*"
        r"(?:[, ]+please)?",
        clean(text),
    ))


def permission_reply(text):
    """Permission for a pending edit, deliberately not a budget save."""
    if str(text or "").strip().endswith("?"):
        return False
    return bool(re.fullmatch(
        r"(?:(?:you (?:can|may)|go ahead and|please|i (?:want you to|would like you to)|i) )?"
        r"(?:(?:change|adjust|modify|reduce) (?:it|that|(?:the|this|that) (?:fixed )?amount)"
        r"|(?:apply|approve|accept) (?:it|that|(?:the|this|that) (?:proposed )?(?:split|change|adjustment)))",
        _review_clause(text),
    ))


def undo_split_reply(text):
    """Recognize a complete request to revert the last draft split edit.

    Discourse markers and politeness are independent of the command. Do
    not match a mention of undo inside a question, negation, or compound
    request to change other fields or save.
    """
    head = clean(text)
    head = re.sub(
        r"^(?:(?:wait(?: a (?:second|moment|minute))?|hold on|hang on|"
        r"actually|well|ok(?:ay)?|and|also|but|please|just|i mean)[, ]+)*",
        "", head,
    )
    head = re.sub(
        r"^(?:(?:can|could|would) you(?: please)?|"
        r"i (?:also )?(?:want (?:you )?to|would like (?:you )?to)|"
        r"i(?:'d| would) rather) ",
        "", head,
    )
    last_edit = r"(?:(?:my|the|your) )?(?:last|previous|most recent) (?:split )?(?:change|adjustment|edit)"
    obj = r"(?:it|that|this|that (?:change|adjustment|edit)|" + last_edit + r"|what you just did|the last thing you did)"
    return bool(re.fullmatch(
        r"(?:undo(?: " + obj + r")?|revert " + obj +
        r"|go back one step|(?:go back|return|revert) to (?:my |the )?previous split"
        r"|reverse " + last_edit + r"|restore (?:my |the )?previous split)"
        r"(?:[, ]+please)?",
        head,
    ))


def split_request(text, context_target=None):
    text = clean(text)
    if not text or FOREIGN_OR_PERIOD.search(text) or negative_amount_reply(text):
        return None
    if decline_save(text) or re.search(r"\b(?:never|don'?t|do not|if|instead of)\s+(?:change|increase|add|prioriti[sz]e|reduce|set|save|put|allocate|forget|move|make)\b", text):
        return None
    head = re.sub(PREFIX, "", text).strip(" ,")
    if undo_split_reply(text):
        return "undo"
    if re.fullmatch(r"(?:reset (?:my |the )?(?:split|allocations)|start (?:my |the )?split from scratch|(?:go back|return) to (?:the |my )?(?:original|initial|default) (?:split|suggestion))", head):
        return "reset_split"
    if re.fullmatch(r"(?:forget|clear|reset|remove) (?:all |my |the |previous )*(?:priorities|preferences|priority order)", head):
        return "reset_preferences"
    release = re.fullmatch(r"(?:forget|clear|remove|release) (?:all |the |my )*fixed amounts?(?: for (?:everything|all(?: categories| amounts)?))?(?:[, ]+and (.+))?", head)
    if release:
        tail = split_request(release[1], context_target) if release[1] else None
        return "release_all" + ("|" + tail if tail else "") if not release[1] or tail else None
    release = re.fullmatch(r"make (?:them|all (?:amounts|categories)) (?:all )?flexible(?: and (.+))?", head)
    if release:
        tail = split_request(release[1], context_target) if release[1] else None
        return "release_all" + ("|" + tail if tail else "") if not release[1] or tail else None
    # A symbolic whole-budget allocation gets resolved against the
    # actual remaining cents in the allocator, never by the language model.
    all_target = re.fullmatch(
        r"(?:(?:put|allocate|move|transfer|assign|direct|send|give|add) )?"
        + ALL_FUNDS + r"(?: (?:should |to )?go(?:es)?)? (?:in|into|to|towards?|for) ("
        + CAT + r")(?: please)?", head)
    if not all_target:
        all_target = re.fullmatch(r"(?:my |the )?(" + CAT + r") (?:should (?:get|receive)|gets?|receives?) "
                                  + ALL_FUNDS + r"(?: please)?", head)
    if all_target:
        return KEYS[all_target[1]] + "=all"
    # Retain exact and compound forms supported by the checkpoint.
    exact = explicit_split_request(head)
    if exact:
        return exact
    match = re.fullmatch(r"(?:increase|decrease|reduce|raise|lower) (" + CAT + r") to " + MONEY, head)
    if match:
        return KEYS[match[1]] + "=" + match[2].replace(",", ".")
    match = re.fullmatch(r"(?:add|take|remove) " + MONEY + r" (?:to|from|into|for) (" + CAT + ")", head)
    if match:
        return KEYS[match[2]] + ("=more:" if head.startswith("add ") else "=less:") + match[1].replace(",", ".")
    match = re.fullmatch(r"(?:move|transfer|take) " + MONEY + " from (" + CAT + r") (?:and (?:add|put) (?:it|that) )?(?:to|into|towards?) (" + CAT + ")", head)
    if match:
        return "transfer:" + KEYS[match[2]] + ">" + KEYS[match[3]] + ":" + match[1].replace(",", ".")
    # Explicit first/second ranking is a single ordered preference.
    positional_order = re.fullmatch(r"(?:prioriti[sz]e|rank|put) (" + CAT +
        r") (?:first|1st)(?: place)?(?:,? and|,) (" + CAT +
        r") (?:second|2nd)(?: place)?(?:,? and (" + CAT + r") (?:third|3rd|last)(?: place)?)?(?: please)?", head)
    if positional_order:
        keys = [KEYS[x] for x in positional_order.groups() if x]
        return "rank:" + ">".join(keys) if len(keys) == len(set(keys)) else None

    # Ordinal rank must be checked before the general 'prioritize X' pattern.
    pos = re.fullmatch(r"(?:prioriti[sz]e|put|rank|make|keep) (" + CAT + r")(?: (?:in|on|as|at|the))* (first|1st|second|2nd|third|3rd|last)(?: (?:place|priority))?(?: please)?", head)
    if pos:
        number = {"first":1,"1st":1,"second":2,"2nd":2,"third":3,"3rd":3,"last":3}[pos[2]]
        return f"rankpos:{number}:{KEYS[pos[1]]}"
    pos = re.fullmatch(r"(" + CAT + r") (?:should be|is|as) (?:my |the )?(first|1st|second|2nd|third|3rd|last)(?: (?:place|priority))?", head)
    if pos:
        number = {"first":1,"1st":1,"second":2,"2nd":2,"third":3,"3rd":3,"last":3}[pos[2]]
        return f"rankpos:{number}:{KEYS[pos[1]]}"
    ranked = re.search(r"\bprioriti[sz]e (" + CAT + r")(.*)$", head)
    if ranked:
        tail = ranked[2].strip(" ,")
        first = KEYS[ranked[1]]
        if tail in {"", "please", "above the rest", "the most"}:
            return "rank:" + first
        if re.fullmatch(r"(?:(?:and )?then|followed by) " + CAT +
                        r"(?:(?:,| and)? then " + CAT + r")?(?: please)?", tail):
            return "rank:" + ">".join(dict.fromkeys([first] + named_categories(tail)))
        return None

    # Modifiers can be attached in a second clause. Keep only the actual
    # target in the increase/decrease command, never the compared category.
    suffix = ""
    lowest = re.search(r"(?:[.,; ]+(?:so |and )?)?(?:keep|make|put) (" + CAT + r") (?:the )?lowest(?: priority)?$", head)
    if lowest:
        suffix = "|" + KEYS[lowest[1]] + "=lowest"
        head = head[:lowest.start()].rstrip(" ,.;")
        if not head:
            return suffix[1:]
    compare = re.search(r"(?:[,;.]? (?:but )?(?:not more than|no more than|less than|not higher than|below)) (" + CAT + r")(?: please)?$", head)
    comparator = KEYS[compare[1]] if compare else None
    if compare:
        head = head[:compare.start()].rstrip(" ,.;")
    donor = re.search(r" (?:by taking (?:it|money) |taking (?:it|money) |take (?:it|money) )?from (" + CAT + r")$", head)
    source = KEYS[donor[1]] if donor else None
    if donor:
        head = head[:donor.start()].rstrip(" ,.;")

    match = re.fullmatch(r"(?:increase|decrease|reduce|lower|raise|add|remove) (" + CAT + r") by " + MONEY, head)
    if match:
        verb = head.split()[0]
        operator = "less" if verb in {"decrease","reduce","lower","remove"} else "more"
        target = KEYS[match[1]]
        value = operator + ":" + match[2].replace(",", ".")
    else:
        match = re.fullmatch(r"(?:add|put|allocate|take|remove) " + MONEY + r" (more|less) (?:for|into|to|from|towards?) (" + CAT + ")", head)
        if match:
            target, value = KEYS[match[3]], match[2] + ":" + match[1].replace(",", ".")
        else:
            match = re.fullmatch(r"(?:increase|decrease|reduce|lower|raise|add to) (" + CAT + r")(?: (a little|slightly|a lot|much|a bit|a tiny bit))?(?: please)?", head)
            if match:
                target = KEYS[match[1]]
                verb = head.split()[0]
                value = "less" if verb in {"decrease","reduce","lower"} else "more"
                modifier = match[2] or ""
                value += magnitude_suffix(modifier)
            else:
                match = re.fullmatch(r"(?:(?:add|put|allocate|give me) )?(?:(a tiny bit|a little bit|a little|a bit|slightly|a lot|much|significantly) )?(more|less)(?: money)?(?: (?:for|in|into|to|towards?) (" + CAT + r"))?(?: please)?(?:[, ]+it(?:'s| is) too (?:little|much))?", head)
                if match:
                    target = KEYS[match[3]] if match[3] else context_target
                    value = match[2] + magnitude_suffix(match[1] or "")
                else:
                    match = re.fullmatch(r"(?:change|make) (" + CAT + r") (?:to )?(more|less)(?: money)?", head)
                    if match:
                        target, value = KEYS[match[1]], match[2]
                    else:
                        # Conservative fallback: one mentioned category with a
                        # clearly directed preference, no unrelated operations.
                        keys = named_categories(head)
                        if len(keys) != 1 or re.search(r"\b(?:what|show|tell me|how much|if|don't|dont|never|instead|than|not|doesn't|doesnt)\b|\d", head):
                            return None
                        positive = re.search(r"\b(?:more|too little)\b", head)
                        negative = re.search(r"\b(?:less|too much)\b", head)
                        if bool(positive) == bool(negative):
                            return None
                        target = keys[0]
                        value = ("more" if positive else "less") + magnitude_suffix(head)
    if not target or target == comparator or target == source:
        return None
    return target + "=" + value + suffix + ("|below:" + target + ">" + comparator if comparator else "") + ("|from:" + source if source else "")


def magnitude_suffix(text):
    if re.search(r"\b(?:a tiny bit)\b", text):
        return "_tiny"
    if re.search(r"\b(?:a little(?: bit)?|a bit|slightly)\b", text):
        return "_small"
    if re.search(r"\b(?:a lot|much|significantly)\b", text):
        return "_large"
    return ""


def contextual_split_reply(text):
    head = re.sub(PREFIX, "", clean(text))
    return bool(re.match(r"^(?:(?:a tiny bit|a little(?: bit)?|a bit|slightly|a lot|much) )?(?:more|less)(?:\b|$)", head) and not named_categories(head.split(",")[0]))
