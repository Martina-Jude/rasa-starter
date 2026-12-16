"""Recognize complete, unambiguous budget lookup requests only.

Bare field names deliberately remain with CALM because they may be answers
to a collect step. Compound requests, adjustments and negation are excluded
by requiring the complete message to match a read-only request shape.
"""
import re
from piggybank_nlu.budget_rules import clean


FIELD = (
    r"(?:"
    r"(?:whole |full |entire |complete )?(?:monthly )?(?:budget|budge|budegt)"
    r"|(?:monthly )?(?:income|salary|earnings|rent|insurance|groceries)"
    r"(?: amount| costs?| payments?)?"
    r"|(?:budget |savings )?(?:split|allocation)"
    r"|(?:total |monthly |unexpected |emergency )?expenses"
    r"|(?:remaining budget|remaining money|money left|leftover money|savings|social activities)"
    r"|(?:spending breakdown|budget breakdown)"
    r")"
)
SUBJECT = r"(?:(?:my|the) )?" + FIELD
PREFIX = r"(?:please )?(?:(?:can|could|would) you )?"
SUFFIX = r"(?: please)?"
READ_PREFIX = r"(?:show(?: me)?|tell me|display|list|view|inspect|check)"
LOOKUP_PATTERNS = [
    re.compile(PREFIX + READ_PREFIX + r" " + SUBJECT + SUFFIX),
    re.compile(r"(?:can|could|may) i (?:see|view|check) " + SUBJECT + SUFFIX),
    re.compile(r"i (?:(?:want|would like) to|wanna) (?:see|view|check|inspect) " + SUBJECT + SUFFIX),
    re.compile(PREFIX + r"(?:what (?:is|are)|how much (?:is|are)) " + SUBJECT + SUFFIX),
    re.compile(r"(?:please )?(?:how much do i earn|what do i spend on groceries|how much money is left|how much do i spend on (?:rent|insurance|groceries))" + SUFFIX),
    re.compile(r"(?:how much am i saving|how much (?:did i say i |do i )spend on (?:rent|insurance|groceries))" + SUFFIX),
    re.compile(r"what (?:is|are) " + SUBJECT + r" exactly"),
    re.compile(r"and (?:now )?" + SUBJECT + SUFFIX),
]


def is_explicit_budget_lookup(value: object) -> bool:
    if not isinstance(value, str):
        return False
    text = clean(value)
    return any(pattern.fullmatch(text) for pattern in LOOKUP_PATTERNS)
