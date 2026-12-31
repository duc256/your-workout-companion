"""Does recognized speech say what the records say? Closed vocabulary: anything not understood is a no.

The speech may be worded freely, but each fact is read out of it and compared with the
application's own result. Unknown words, extra facts, missing facts, hedges and unclear
number roles are all refused. English only; it judges the recognizer's text, so it is as
good as the recognizer, and it is no proof about unrestricted speech.
"""
import re

from . import memory_speech
from . import text as rules

_PHRASES = [(re.compile(pattern), mark) for pattern, mark in (
    (r"\bbefore (?:today(?:'s)?|this)(?: (?:session|workout|call|set))*\b", " @prev "),
    (r"\b(?:the |your )?(?:last|previous|earlier|prior) (?:time|session|workout|call)\b", " @prev "),
    (r"\bpreviously\b", " @prev "),
    (r"\b(?:today(?:'s)?|so far|this (?:session|workout|call|time))\b", " @cur "),
    (r"\b(?:in |per |for )?(?:each|per|a|1|every) (?:hand|side|arm)\b", " @per_hand "),
    (r"\b(?:in total|altogether|combined)\b", " @total "),
    (r"\b(?:no|not|never|nothing|none|cannot|(?:do|does|did|have|has|had|is|was|were|are|ca|could)n't)\b", " @no "))]
_ACTS = set("did do done doing lifted lift lifting hit hitting performed completed finished worked got made".split())
_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}
_MONTHS = "january february march april may june july august september october november december".split()
_EQUIPMENT = {"dumbbell", "barbell", "cable", "machine"}
# Words that carry no fact of their own. Hedges, comparisons and advice are deliberately absent.
_PLAIN = set("""you you've you'd you're your i i've i'm we it it's its that that's those they were was is are be been the an a and but at of on for with in to
from by as so then well okay sure alright hey here here's there there's did do done doing does had have has got get getting went lifted lift lifting hit
hitting performed completed finished worked used managed came knocked out set both each all another other time looks like according based history records
show shows see logged said rep let's let me check nice great good job work going back while where""".split())
_NO_DATA = set("any record anything on file saved yet earlier recorded for running active".split())
_RECORD = set("record heaviest best pr personal max weight ever new yes yep yeah broke beat break still set just single congratulations".split())
_RECORD_WORD = {"record", "heaviest", "best", "pr", "max"}
_CLAIMS_NEW = {"new", "yes", "yep", "yeah", "broke", "beat", "congratulations"}
_TIMER = set("about left remaining rest timer started starting start running more go is your clock counting down until now".split())
_ASKING = set("just sure quick double check confirm confirming right correct mean said say".split())
_ASKS = re.compile(r"\b(?:was|is) (?:it|that)\b|\bdid you\b|\b(?:right|correct)\W*$")


def _stem(word):
    if word in ("inclined", "declined"):  # how the recognizer often writes "incline"
        return word[:-1]
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def _stems(name):
    return {_stem(w) for w in rules.tokens(name)}


class _Unclear(Exception):
    pass


def _clauses(heard):
    """Word lists, split where the speech pauses. A sentence end is marked by an empty list."""
    text = heard.lower().replace("\u2019", "'")
    out = []
    for sentence in re.split(r"[.!?]+(?!\d)", text):
        for part in re.split(r"[,;:\u2014](?!\d)|\s-\s", sentence):
            line = " ".join(rules.canonical(part))
            for pattern, mark in _PHRASES:
                line = pattern.sub(mark, line)
            if line.split():
                out.append(line.split())
        out.append([])
    return out


def _read(heard, exercise, names, extra, must_name=False):
    """Facts in order, as (kind, value) lists per clause. Raises _Unclear on any word that is not understood."""
    wanted, clauses, mentioned = _stems(exercise), [], set()
    before = None  # the previous fact, across commas
    for words in _clauses(heard):
        facts, i = [], 0
        while i < len(words):
            word, previous = words[i], words[i - 1] if i else ""
            following = words[i + 1] if i + 1 < len(words) else ""
            step, fact = 1, None
            if word.startswith("@"):
                fact = (word[1:], len(words) > 1)  # for "no": more than a bare "No,"
            elif word[0].isdigit():
                value = float(word)
                if following in ("st", "nd", "rd", "th"):
                    fact, step = (("day", (previous, value)) if previous in _MONTHS else ("ordinal", int(value))), 2
                elif previous in _MONTHS:
                    fact = ("day", (previous, value))
                elif before and before[0] == "day" and value > 1900:
                    fact = ("year", int(value))
                elif following in ("lb", "kg"):
                    fact, step = ("weight", (value, following)), 2
                elif following == "rep":
                    fact, step = ("reps", value), 2
                elif following == "set":
                    fact, step = ("count", int(value)), 2
                elif following in ("second", "seconds", "minute", "minutes"):
                    fact, step = ("seconds", value * (60 if following.startswith("minute") else 1)), 2
                elif value == 1 and (previous in _ORDINALS or previous in ("another", "other", "that", "this") or
                                     previous != "for" and following in ("for", "of", "at", "with", "was", "where", "were")):
                    pass  # "one for eight", "the first one"
                elif previous == "set" and value in (1, 2, 3, 4, 5):
                    fact = ("ordinal", int(value))
                elif previous == "at":
                    raise _Unclear(f"what {word} counts is unclear")
                elif before and before[0] in ("weight", "reps", "ordinal") or _leads_to_reps(words, i):
                    fact = ("reps", value)
                else:
                    raise _Unclear(f"what {word} counts is unclear")
            elif word in _ORDINALS:
                fact = ("ordinal", _ORDINALS[word])
            elif _stem(word) in wanted:
                mentioned.add(_stem(word))
            elif word in _MONTHS or word in _PLAIN or word in extra:
                if word in _RECORD_WORD | _CLAIMS_NEW:
                    fact = ("word", word)
                    if word in _RECORD_WORD and previous in ("a", "another"):  # "you set a record"
                        facts.append(("word", "new"))
            else:
                raise _Unclear(f"{word!r} is not part of the answer")
            if fact:
                facts.append(fact)
                if fact[0] not in ("word", "no", "per_hand", "total"):
                    before = fact
            i += step
        clauses.append(facts if words else None)  # None ends a sentence
    named = mentioned - _EQUIPMENT
    if must_name and not wanted - _EQUIPMENT <= named:
        raise _Unclear("the question did not say which exercise, and neither does the answer")
    if named and any(mentioned <= _stems(n) for n in names if n != exercise):
        raise _Unclear("the exercise could be another one")
    return clauses


def _leads_to_reps(words, i):
    """"eight and seven reps": the first number shares the second one's meaning."""
    j = i + 1
    while j < len(words) and words[j] in ("and", "then"):
        j += 1
    return j > i and j + 1 < len(words) and words[j][0].isdigit() and words[j + 1] == "rep"


def _by_time(clauses, only):
    """Facts per 'cur' and 'prev'. A clause's own marker wins; otherwise the last one heard still applies."""
    found, active, waiting = {}, only, []
    for clause in clauses:
        if clause is None:
            if waiting:
                raise _Unclear("the time of a fact is unclear")
            continue
        marks = [i for i, (kind, _) in enumerate(clause) if kind in ("cur", "prev")]
        facts = [f for f in clause if f[0] not in ("cur", "prev")]
        kinds = {clause[i][0] for i in marks}
        if only and kinds - {only}:
            raise _Unclear("another session was mentioned")
        if len(kinds) <= 1:
            active = clause[marks[0]][0] if marks else active
            if active is None:
                waiting += facts
                continue
            found.setdefault(active, []).extend(waiting + facts)
            waiting = []
            continue
        if waiting:
            raise _Unclear("the time of a fact is unclear")
        trailing = any(i < marks[0] for i in range(len(clause)))
        group = []
        for fact in clause:
            if fact[0] in ("cur", "prev"):
                if trailing:
                    found.setdefault(fact[0], []).extend(group)
                    group = []
                active = fact[0]
                found.setdefault(active, [])
            elif trailing:
                group.append(fact)
            else:
                found[active].append(fact)
        if group:
            raise _Unclear("the time of a fact is unclear")
    if waiting:
        raise _Unclear("the time of a fact is unclear")
    return found


def _sets(facts, total):
    """[(weight, reps)] as spoken, with ordinals applied. weight is (value, unit) or None."""
    marks = [k for k, _ in facts if k in ("weight", "reps")]
    if not marks:
        raise _Unclear("no weight or reps")
    ordinals = [k for k, _ in facts if k in ("ordinal", "reps")]
    ordinal_first = "ordinal" in ordinals and ordinals[0] == "ordinal"
    groups, count, position = [], None, None
    pending = {"weight": None, "reps": [], "count": None}
    weight_first = marks[0] == "weight"

    def close():
        nonlocal pending
        if pending["weight"] is not None or pending["reps"]:
            groups.append(pending)
        pending = {"weight": None, "reps": [], "count": None}

    for kind, value in facts:
        if kind == "count":
            if value == 1:
                continue
            if weight_first and pending["weight"] is not None and not pending["reps"] and pending["count"] is None:
                pending["count"] = value
                continue
            if count is not None and count != total:
                raise _Unclear("the number of sets is wrong")
            count = value
        elif kind == "weight":
            if weight_first:
                close()
                pending["weight"], pending["count"], count = value, count, None
            else:
                if not pending["reps"]:
                    raise _Unclear("a weight without reps")
                pending["weight"], pending["count"], count = value, count, None
                close()
        elif kind == "reps":
            pending["reps"].append([value, position if ordinal_first else None])
            position = None
        elif kind == "ordinal":
            if ordinal_first:
                position = value
            else:
                if not pending["reps"] and not groups:
                    raise _Unclear("which set is unclear")
                last = (pending["reps"] or groups[-1]["reps"])[-1]
                if last[1] is not None:
                    raise _Unclear("which set is unclear")
                last[1] = value
    if position is not None:
        raise _Unclear("a set without reps")
    if not weight_first and "weight" in marks and pending["reps"]:
        raise _Unclear("reps without a weight")
    close()
    if count is not None:
        if len(groups) == 1 and groups[0]["count"] is None:
            groups[0]["count"] = count
        elif count != total:
            raise _Unclear("the number of sets is wrong")
    spoken = []
    for group in groups:
        reps, said = group["reps"] or [[None, None]], group["count"]
        if said is not None and len(reps) == 1 and reps[0][1] is None:
            reps = reps * said
        elif said is not None and said not in (len(reps), total):
            raise _Unclear("the number of sets is wrong")
        spoken += [(group["weight"], *r) for r in reps]
    if any(place is not None for *_, place in spoken):
        if sorted(place or 0 for *_, place in spoken) != list(range(1, len(spoken) + 1)):
            raise _Unclear("which set is unclear")
        spoken.sort(key=lambda s: s[2])
        return [s[:2] for s in spoken], True
    return [s[:2] for s in spoken], False


def _same(spoken, exact, truth):
    """Same sets. Sets of one weight keep their order; without ordinals, weights may be grouped."""
    truth = [((t["weight"], t["unit"]) if t["weight"] is not None else None, t["reps"]) for t in truth]
    if exact:
        return spoken == truth
    key = lambda s: s[0] or (0, "")  # noqa: E731
    return sorted(spoken, key=key) == sorted(truth, key=key)  # stable: order inside one weight is kept


def _basis_fits(facts, sets, expected=""):
    """expected: the application's sentence. A basis it states may not be left out."""
    stated, true = {k for k, _ in facts if k in ("per_hand", "total")}, {s["load_basis"] for s in sets if s["weight"] is not None}
    if len(true) > 1:
        raise _Unclear("two load bases can only be said in the application's words")
    if stated and stated != true:
        raise _Unclear("the load basis is different")
    if not stated and re.search(r"\bper (?:hand|side)\b|\bin total\b", expected):
        raise _Unclear("the load basis is missing")


def _denies(heard, clauses):
    """Plainly says there is nothing, and does not also say that something was done."""
    denied = any(kind == "no" and value for c in clauses if c for kind, value in c)
    claims = [c for c in _clauses(heard) if set(c) & _ACTS and "@no" not in c]
    return denied and not claims


def _history(heard, fact):
    empty = not fact["found"]
    clauses = _read(heard, fact["exercise"], fact["names"], _NO_DATA if empty or not all(_periods(fact).values()) else set(),
                    must_name=empty or fact.get("must_name", False))
    if empty:
        kinds = [k for c in clauses if c for k, _ in c]
        if not _denies(heard, clauses) or set(kinds) - {"no", "word", "cur", "prev"}:
            raise _Unclear("it does not say plainly that nothing is recorded")
        return
    periods = _periods(fact)
    if fact.get("must_date") and not any(k in ("cur", "prev") for c in clauses if c for k, _ in c):
        raise _Unclear("the time is missing")
    found = _by_time(clauses, next(iter(periods)) if len(periods) == 1 else None)
    for name, sets in periods.items():
        facts = found.get(name, [])
        denied = any(k == "no" for k, _ in facts)
        if ("no", False) in facts:
            raise _Unclear("a bare no")
        stated = [f for f in facts if f[0] in ("weight", "reps", "count", "ordinal")]
        if not sets:
            if stated or not denied and not (name not in found and fact.get("may_omit_empty")):
                raise _Unclear("a session without sets is misstated")
            continue
        if denied or any(k == "word" for k, _ in facts):
            raise _Unclear("a denial or a record claim")
        for kind, value in facts:
            if kind == "seconds" or kind in ("day", "year") and not _dated(kind, value, fact, name):
                raise _Unclear("a time that is not in the records")
        _basis_fits(facts, sets, fact.get("say", ""))
        if not _same(*_sets(stated, len(sets)), sets):
            raise _Unclear("the sets are different")


def _periods(fact):
    out = {}
    if fact["scope"] in ("current", "all"):
        out["cur"] = fact["current"]
    if fact["scope"] in ("previous", "all"):
        out["prev"] = fact["previous"]["sets"] if fact["previous"] else []
    return out


def _dated(kind, value, fact, name):
    if name != "prev":
        return False
    year, month, day = map(int, fact["previous"]["date"].split("-"))
    return value == year if kind == "year" else value == (_MONTHS[month - 1], day)


def _record(heard, fact):
    clauses = [c for c in _read(heard, fact["exercise"], fact["names"], _RECORD | _NO_DATA,
                                must_name=not fact["found"] or fact.get("must_name", False)) if c]
    kinds = [k for c in clauses for k, _ in c]
    if set(kinds) & {"count", "ordinal", "seconds", "day", "year", "prev"}:
        raise _Unclear("something other than the record is stated")
    best, stated, claimed, denied = fact.get("set"), set(), False, False
    for clause in clauses:
        words, numbers = {v for k, v in clause if k == "word"}, [f for f in clause if f[0] in ("weight", "reps")]
        if any(k == "no" for k, _ in clause):
            if numbers or fact["new"] or best and not fact["asked_new"]:
                raise _Unclear("a denial that the records do not support")
            denied = True
            continue
        claimed = claimed or bool(words & _CLAIMS_NEW)
        if words & _CLAIMS_NEW and not fact["new"]:
            raise _Unclear("a new record that is not in the records")
        if any(k == "cur" for k, _ in clause) and not fact["today"]:
            raise _Unclear("the record is not from today")
        for kind, value in numbers:
            if best is None or value != ((best["weight"], best["unit"]) if kind == "weight" else best["reps"]):
                raise _Unclear("the record is different")
            stated.add(kind)
    facts = [f for c in clauses for f in c]
    if best:
        _basis_fits(facts, [best], fact.get("say", ""))
    if best is None:
        if not _denies(heard, clauses):
            raise _Unclear("it does not say plainly that nothing is recorded")
    elif "weight" not in stated or best["reps"] and "reps" not in stated:
        raise _Unclear("the record is not stated in full")
    elif fact.get("must_word", True) and not any(k == "word" and v in _RECORD_WORD for k, v in facts):
        raise _Unclear("it does not say that this is the record")
    elif fact["asked_new"] and not (claimed if fact["new"] else denied):
        raise _Unclear("it does not say if this is a new record")


def _rest(heard, fact):
    facts = [f for c in _read(heard, "", (), _TIMER) if c for f in c]
    denied = any(k == "no" for k, _ in facts)
    if any(k not in ("seconds", "no", "word") for k, _ in facts):
        raise _Unclear("something other than the timer is stated")
    said = [v for k, v in facts if k == "seconds"]
    if fact["seconds"] is None:
        if said or not denied:
            raise _Unclear("no timer is running")
    elif denied or not said or sum(said) != fact["seconds"]:
        raise _Unclear("the time is different")


def _confirm(heard, fact):
    """A question about one set: these figures, asked and not stated."""
    item = fact["set"]
    facts = [f for c in _read(heard, item["exercise"], fact["names"], _ASKING) if c for f in c]
    if not heard.strip().endswith("?") or not _ASKS.search(heard.lower()):
        raise _Unclear("it does not ask")
    if {k for k, _ in facts} - {"weight", "reps", "per_hand", "total"}:
        raise _Unclear("something other than the set is stated")
    wanted = [("weight", (item["weight"], item["unit"]))] if item["weight"] is not None else []
    wanted += [("reps", item["reps"])] if item["reps"] else []
    if sorted((f for f in facts if f[0] in ("weight", "reps")), key=lambda f: f[0]) != sorted(wanted, key=lambda f: f[0]):
        raise _Unclear("the figures are different")
    _basis_fits(facts, [item])


def _stated(heard, fact):
    """A set read back: these figures, stated, and not a word about saving or records."""
    item = fact["set"]
    if heard.strip().endswith("?") or rules.talks_of_saving(heard):
        raise _Unclear("it asks, or it says more than the set")
    facts = [f for c in _read(heard, item["exercise"], fact["names"], set(), must_name=fact["must_name"]) if c for f in c]
    if {k for k, _ in facts} - {"weight", "reps", "per_hand", "total"}:
        raise _Unclear("something other than the set is stated")
    wanted = [("weight", (item["weight"], item["unit"]))] if item["weight"] is not None else []
    wanted += [("reps", item["reps"])] if item["reps"] else []
    if sorted((f for f in facts if f[0] in ("weight", "reps")), key=lambda f: f[0]) != sorted(wanted, key=lambda f: f[0]):
        raise _Unclear("the figures are different")
    _basis_fits(facts, [item], fact["sentence"])


_CHECKS = {"history": _history, "record": _record, "rest": _rest, "confirm": _confirm, "set": _stated}


def check(heard, facts):
    """(True, "") if the speech states these facts and nothing else. facts: [{"kind", "sentence", "say"?, ...}]

    "say" is the short spoken form of "sentence". must_name, must_date and must_word mark what the question left open.
    """
    if not facts or not heard.strip():
        return False, "nothing was recognized"
    if facts[0]["kind"] == "memory":  # personal facts have their own closed list
        return (True, "") if len(facts) == 1 and memory_speech.says(heard, facts[0]["wordings"]) else (False, "it is not one of the accepted wordings")
    if any(rules.matches(heard, " ".join(f.get(k) or f["sentence"] for f in facts)) for k in ("say", "sentence")):
        return True, ""
    if len(facts) > 1 or facts[0]["kind"] not in _CHECKS:
        return False, "it is not the application's sentence"
    try:
        _CHECKS[facts[0]["kind"]](heard, facts[0])
    except _Unclear as reason:
        return False, str(reason)
    return True, ""
