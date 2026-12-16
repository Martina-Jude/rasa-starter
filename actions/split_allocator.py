"""Pure allocation rules: integer cents, explicit locks, soft preferences.

No Rasa dependencies. Requests are validated before any allocation is returned.
The dialogue layer decides whether a proposed priority change needs consent.
"""
import re
from decimal import Decimal
from itertools import permutations

CATEGORIES = ("social_activities", "unexpected_expenses", "savings")
DEFAULT_WEIGHTS = dict(zip(CATEGORIES, (40, 35, 25)))
AMOUNT = r"[0-9]+(?:\.[0-9]{1,2})?"
CATEGORY = "(?:" + "|".join(CATEGORIES) + ")"
MAGNITUDES = {"tiny": 1, "small": 2, "normal": 5, "large": 10}


def euros(cents):
    return f"€{cents // 100:,}.{cents % 100:02d}"


def cents(value):
    return int(Decimal(str(value)) * 100)


def split_by_weight(total, weights):
    if not weights:
        if total:
            raise ValueError("There is no flexible category for the remaining money.")
        return {}
    if not sum(weights.values()):
        weights = dict.fromkeys(weights, 1)
    weight_total = sum(weights.values())
    result = {key: total * weight // weight_total for key, weight in weights.items()}
    result[next(reversed(result))] += total - sum(result.values())
    return result


def unique(keys):
    return list(dict.fromkeys(keys))


def rank_satisfied(split, order):
    pairs = list(zip(order, order[1:]))
    if order:
        pairs += [(order[-1], key) for key in CATEGORIES if key not in order]
    return all(split[a] > split[b] for a, b in pairs)


def fit_rank(total, desired, held, order):
    """Closest feasible ordered allocation for three categories.

    For one held amount the other two have a single free variable; derive its
    feasible interval rather than searching every cent. No arbitrary zeroing.
    """
    if sum(held.values()) > total:
        return None
    if not order:
        return desired.copy()
    best = None
    for tail in permutations([key for key in CATEGORIES if key not in order]):
        full = list(order) + list(tail)
        flex = [key for key in full if key not in held]
        left = total - sum(held.values())
        if len(flex) == 3:
            values = sorted(desired.values(), reverse=True)
            # Strict rank can be impossible for less than three cents.
            if total < 3:
                continue
            for _ in range(4):
                if values[1] <= values[2]:
                    if values[2] > 0:
                        values[2] -= 1
                        values[1] += 1
                    elif values[0] > 1:
                        values[0] -= 1
                        values[1] += 1
                if values[0] <= values[1]:
                    values[0] += 1
                    values[1] -= 1
            candidate = dict(zip(full, values))
        elif len(flex) == 2:
            x, y = flex
            # x > y, and each flexible amount may be above/below the fixed one.
            lo, hi = left // 2 + 1, left
            f, v = next(iter(held.items()))
            if full.index(x) < full.index(f):
                lo = max(lo, v + 1)
            else:
                hi = min(hi, v - 1)
            if full.index(y) < full.index(f):
                hi = min(hi, left - v - 1)
            else:
                lo = max(lo, left - v + 1)
            if lo > hi:
                continue
            value = max(lo, min(hi, desired[x]))
            candidate = {**held, x: value, y: left - value}
        elif len(flex) == 1:
            candidate = {**held, flex[0]: left}
        elif left == 0:
            candidate = dict(held)
        else:
            continue
        if any(candidate[key] < 0 for key in CATEGORIES):
            continue
        if not all(candidate[a] > candidate[b] for a, b in zip(full, full[1:])):
            continue
        score = sum(abs(candidate[key] - desired[key]) for key in CATEGORIES)
        if best is None or score < best[0]:
            best = (score, candidate)
    return best[1] if best else None


class SplitConflict(ValueError):
    def __init__(self, message, kind="release", eligible=(), proposal=None, whole_target=None):
        super().__init__(message)
        self.kind = kind
        self.eligible = list(eligible)
        self.proposal = proposal
        self.whole_target = whole_target


def actual_rank(values):
    order = sorted(CATEGORIES, key=lambda key: -values[key])
    return order if rank_satisfied(values, order) else []


def ranked_allocation(total, order, fixed, current):
    ordered = unique(list(order) + sorted(CATEGORIES, key=lambda key: -current[key]))
    weights = dict(zip(ordered, (45, 35, 20)))
    left = total - sum(fixed.values())
    flex = {key: weights[key] for key in ordered if key not in fixed}
    if left < 0 or (not flex and left):
        raise SplitConflict("Your exact amounts don't fit this budget. Which fixed amount can change?", eligible=fixed)
    desired = dict(fixed, **split_by_weight(left, flex))
    result = fit_rank(total, desired, fixed, order)
    if result is None:
        raise SplitConflict("Your fixed amounts don't fit that priority order. Which fixed amount can change?", eligible=fixed)
    return result


def valid_adjustment_request(raw):
    """Validate the compact request contract used by both CALM and local NLP."""
    if not isinstance(raw, str) or not raw or len(raw) > 500:
        return False
    if raw in {"undo", "reset_split", "reset_preferences", "release_all"}:
        return True
    parts = raw.split("|")
    if len(parts) != len(set(parts)) or len(parts) > 8:
        return False
    # "all" is a complete allocation to just one category. It may be
    # accompanied by an explicit reset/release, not a second target or donor.
    whole = [part for part in parts if re.fullmatch(CATEGORY + r"=all", part)]
    if whole:
        return len(whole) == 1 and all(part == whole[0] or part in {"release_all", "reset_preferences"} for part in parts)
    seen = set()
    special = set()
    for part in parts:
        if part in {"release_all", "reset_preferences"}:
            if part in special:
                return False
            special.add(part)
        elif part.startswith("rank:"):
            if "rank" in special:
                return False
            special.add("rank")
            rank = part[5:].split(">")
            if not rank or len(rank) != len(set(rank)) or any(key not in CATEGORIES for key in rank):
                return False
        elif re.fullmatch(r"rankpos:[123]:" + CATEGORY, part):
            if "rank" in special:
                return False
            special.add("rank")
        elif re.fullmatch(r"below:" + CATEGORY + ">" + CATEGORY, part):
            a, b = part[6:].split(">")
            if a == b or "below" in special:
                return False
            special.add("below")
        elif re.fullmatch(r"from:" + CATEGORY, part):
            if "from" in special:
                return False
            special.add("from")
        elif re.fullmatch(r"transfer:" + CATEGORY + ">" + CATEGORY + ":" + AMOUNT, part):
            return len(parts) == 1 and part.split(":")[1].split(">")[0] != part.split(":")[1].split(">")[1]
        elif re.fullmatch(CATEGORY + r"=(?:" + AMOUNT + r"|flexible|lowest|(?:more|less)(?:_(?:tiny|small|large)|:" + AMOUNT + r")?)", part):
            key, value = part.split("=")
            if key in seen:
                return False
            seen.add(key)
        else:
            return False
    return bool(seen or "rank" in special or special.intersection({"release_all", "reset_preferences"}))


def request_targets(request):
    if not isinstance(request, str):
        return []
    return unique([part.split("=")[0] for part in request.split("|") if "=" in part and
                   part.split("=")[0] in CATEGORIES and part.split("=")[1] not in {"flexible", "lowest"}])


def delta(total, value):
    if ":" in value:
        return cents(value.split(":", 1)[1])
    magnitude = value.partition("_")[2] or "normal"
    return max(1, total * MAGNITUDES[magnitude] // 100)


def redistribute(total, current, held, preferred, donor=None):
    """Keep held values, distributing the difference among flexible donors.

    Previously increased categories are protected only if there are enough
    non-preferred funds; they never become implicit locks.
    """
    flex = [key for key in CATEGORIES if key not in held]
    available = total - sum(held.values())
    if available < 0:
        raise ValueError("The requested amounts exceed your remaining budget.")
    if not flex:
        if available:
            raise ValueError("The amounts don't add up to the remaining budget.")
        return dict(held)
    if donor:
        if donor not in flex:
            raise ValueError("That category is not flexible for this adjustment.")
        others = [key for key in flex if key != donor]
        balance = available - sum(current[key] for key in others)
        if balance < 0:
            raise ValueError(f"{donor.replace('_', ' ').capitalize()} does not have enough money for that change.")
        return {**held, **{key: current[key] for key in others}, donor: balance}
    unchanged = {key: current[key] for key in flex}
    difference = available - sum(unchanged.values())
    # If money must be taken, use non-preferred categories first when possible.
    if difference < 0:
        unpreferred = [key for key in flex if key not in preferred]
        protected = [key for key in flex if key in preferred]
        pool = sum(current[key] for key in unpreferred)
        if unpreferred and protected and -difference <= pool:
            return {**held, **{key: current[key] for key in protected},
                    **split_by_weight(pool + difference, {key: current[key] for key in unpreferred})}
    return {**held, **split_by_weight(available, unchanged)}


def whole_allocation_target(total, request):
    """Recognize a symbolic or exact whole-remaining-budget request."""
    parts = [part for part in request.split("|") if part not in {"release_all", "reset_preferences"}]
    if len(parts) != 1 or "=" not in parts[0]:
        return None
    target, value = parts[0].split("=", 1)
    if target in CATEGORIES and (value == "all" or (re.fullmatch(AMOUNT, value) and cents(value) == total)):
        return target
    return None


def whole_allocation(total, target, fixed, preferred, order):
    """One explicit, atomic proposal for assigning all remaining money.

    Existing non-target locks are revised only after the user approves the
    displayed whole split. A conflicting ranking is replaced with the one
    compatible explicit priority; undo restores the old state.
    """
    updated = {key: (total if key == target else 0) for key in CATEGORIES}
    revised = {key: updated[key] for key in fixed}
    revised[target] = total
    fixed_changes = any(key != target and amount != updated[key] for key, amount in fixed.items())
    rank_conflict = bool(order and not rank_satisfied(updated, order))
    ranking = [target] if rank_conflict else list(order)
    proposal = (updated, revised, list(preferred), ranking)
    if fixed_changes or rank_conflict:
        reason = ("change your fixed amounts and conflict with your earlier priorities"
                  if fixed_changes and rank_conflict else
                  "change your fixed amounts" if fixed_changes else
                  "conflict with your earlier priorities")
        raise SplitConflict(f"This would {reason}.", kind="rank",
                            proposal=proposal, whole_target=target)
    return proposal


def adjust_with_preferences(total, current, request, fixed, preferred, order, *, accept_rank=False):
    """Return a complete proposal, its locks, soft preferences and ranking.

    Exact changes are locked; a relative edit of a fixed category explicitly
    revises that lock. Only explicit order changes reweight all categories.
    """
    if not valid_adjustment_request(request) or request == "undo":
        raise ValueError("Please tell me which allocation you want to change.")
    if total < 0 or sum(current.values()) != total or any(v < 0 for v in current.values()):
        raise ValueError("The current split doesn't match your remaining budget.")
    fixed, preferred, order = dict(fixed), list(preferred), list(order)
    if request == "reset_split":
        return split_by_weight(total, DEFAULT_WEIGHTS), {}, [], []
    parts = request.split("|")
    if "release_all" in parts:
        fixed = {}
        parts.remove("release_all")
    if "reset_preferences" in parts:
        preferred, order = [], []
        parts.remove("reset_preferences")
    if not parts:
        return current.copy(), fixed, preferred, order

    whole = whole_allocation_target(total, "|".join(parts))
    if whole is not None:
        return whole_allocation(total, whole, fixed, preferred, order)

    if parts[0].startswith("transfer:"):
        _, pair, amount = parts[0].split(":")
        source, target = pair.split(">")
        n = cents(amount)
        if n <= 0 or n > current[source]:
            raise ValueError("That transfer must be positive and fit the source category.")
        updated = dict(current)
        updated[source] -= n
        updated[target] += n
        for key in (source, target):
            if key in fixed:
                fixed[key] = updated[key]
        return updated, fixed, preferred, order if rank_satisfied(updated, order) else actual_rank(updated)

    # Release locks before evaluating changes, so compound requests are atomic.
    edits = [part.split("=", 1) for part in parts if "=" in part]
    for key, value in edits:
        if value == "flexible":
            fixed.pop(key, None)
    rank = next((p for p in parts if p.startswith(("rank:", "rankpos:"))), None)
    low = [key for key, value in edits if value == "lowest"]
    if len(low) > 1:
        raise ValueError("Please choose just one lowest-priority category.")
    if rank and low:
        raise ValueError("Please specify one consistent priority order.")
    explicit_rank = bool(rank or low)
    if rank:
        if rank.startswith("rankpos:"):
            _, pos, key = rank.split(":")
            ranked = [k for k in unique(order + sorted(CATEGORIES, key=lambda k: -current[k])) if k != key]
            ranked.insert(int(pos) - 1, key)
            order = ranked
        else:
            prefix = rank[5:].split(">")
            # Merge the requested order; don't forget other explicitly ranked categories.
            order = unique(prefix + order)
    elif low:
        key = low[0]
        order = [k for k in unique(order + sorted(CATEGORIES, key=lambda k: -current[k])) if k != key] + [key]
    edits = [(key, value) for key, value in edits if value not in {"flexible", "lowest"}]
    donor = next((p[5:] for p in parts if p.startswith("from:")), None)
    below = next((p[6:].split(">") for p in parts if p.startswith("below:")), None)
    held = dict(fixed)
    targets = {}
    exact = False
    for key, value in edits:
        if re.fullmatch(AMOUNT, value):
            target = cents(value)
            exact = True
            if target > total:
                raise ValueError(f"You only have {euros(total)} available, so {euros(target)} for {key.replace('_', ' ')} is not possible.")
            fixed[key] = target
        else:
            n = delta(total, value)
            target = current[key] + n if value.startswith("more") else current[key] - n
            if ":" in value and not 0 <= target <= total:
                raise ValueError(f"That exact change does not fit the available {euros(total)}.")
            target = max(0, min(total, target))
            if target == current[key]:
                raise ValueError(f"{key.replace('_', ' ').capitalize()} cannot change further in that direction.")
            if key in fixed:
                fixed[key] = target
            if value.startswith("more"):
                preferred = unique(preferred + [key])
            else:
                preferred = [k for k in preferred if k != key]
        targets[key] = target
        held[key] = target
    eligible = [key for key in fixed if key not in targets]
    if donor and donor in fixed and donor not in targets:
        required = sum(target - current[key] for key, target in targets.items())
        if required > current[donor]:
            raise ValueError(f"{donor.replace('_', ' ').capitalize()} does not have enough money for that change.")
        raise SplitConflict(f"{donor.replace('_', ' ').capitalize()} has a fixed amount.", eligible=[donor])
    if sum(held.values()) > total or (len(held) == 3 and sum(held.values()) != total):
        if eligible and sum(targets.values()) <= total:
            details = ", ".join(f"{key.replace('_', ' ')} ({euros(fixed[key])})" for key in eligible)
            raise SplitConflict(f"That change needs money from a fixed allocation. Which amount can change: {details}?", eligible=eligible)
        raise ValueError(f"The requested amounts do not fit your available {euros(total)}. Nothing has changed.")
    if explicit_rank and not targets:
        try:
            updated = ranked_allocation(total, order, fixed, current)
        except SplitConflict as exc:
            if not exc.eligible:
                raise ValueError(str(exc)) from exc
            raise
        return updated, fixed, preferred, order
    if not targets:
        return current.copy(), fixed, preferred, order

    protected = unique(preferred + [key for key in order
                                  if any(target in order and order.index(key) < order.index(target)
                                         for target in targets)])
    proposed = redistribute(total, current, held, protected, donor)
    if below:
        a, b = below
        if proposed[a] > proposed[b]:
            # Respect a user-specified comparison even if it means a smaller
            # adjustment. Hold the other exact values and never reverse it.
            if a not in targets or a in fixed or donor:
                raise ValueError("That change would break the limit you specified. Nothing has changed.")
            original = current[a]
            other = next(k for k in CATEGORIES if k not in (a, b))
            # The donor changes opposite to the target; preserve other if possible.
            maximum = held[b] if b in held else (total - held.get(other, current[other])) // 2
            limit = min(targets[a], maximum)
            if limit <= original:
                raise ValueError("There is no room to increase that category while keeping it below the other one.")
            held[a] = limit
            proposed = redistribute(total, current, held, protected, None if b in held else b)
            if proposed[a] > proposed[b]:
                raise ValueError("I couldn't keep that comparison. Nothing has changed.")
    if order and not rank_satisfied(proposed, order):
        alternative = None if donor else fit_rank(total, proposed, held, order)
        if alternative is not None and (not below or alternative[below[0]] <= alternative[below[1]]):
            proposed = alternative
        elif explicit_rank:
            raise SplitConflict("The requested amounts and priority order conflict. Which fixed amount can change?",
                                eligible=eligible)
        elif exact and not accept_rank and not donor:
            # Explicit new amount clashes with an earlier soft ranking.
            raise SplitConflict("This would change your earlier priority order. Apply this proposed split instead?",
                                kind="rank", proposal=(proposed, fixed, preferred, actual_rank(proposed)))
        else:
            # A user-requested increase/decrease is more important than a soft
            # historical order. The action explains that the old order changed.
            order = actual_rank(proposed)
    return proposed, fixed, preferred, order
