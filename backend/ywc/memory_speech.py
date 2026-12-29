"""How a stored memory is worded, and whether recognized speech says exactly that.

The check is a closed list: every accepted wording of a fact is written down here, and the speech must be one of them
from beginning to end. A changed name, role, date, polarity or tense, a missing doubt or an added detail is simply not on
the list. Other correct wordings are refused too; that is the price.
"""
import re
from datetime import date

from . import text as rules
from .memory_text import MONTHS, WEEKDAYS, _article

HOW_DID_IT_GO = "How did it go?"
UNKNOWN_OUTCOME = "I do not know how it went."
_EXPAND = (("n't", " not"), ("'re", " are"), ("'ve", " have"), ("'ll", " will"), ("'d", " would"), ("'m", " am"))
_ORDINALS = ("first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth "
             "twentieth").split()
_ORDINALS += [f"twenty {w}" for w in _ORDINALS[:9]] + ["thirtieth", "thirty first"]


def day(iso, today, weekday=False):
    d = date.fromisoformat(iso)
    text = f"{MONTHS[d.month - 1].capitalize()} {d.day}" + (f", {d.year}" if d.year != today.year and abs((d - today).days) > 180 else "")
    return f"{WEEKDAYS[d.weekday()].capitalize()}, {text}" if weekday else text


def _then(fact):
    said = fact["words"]
    return f"on {said}" if said.split()[0].lower() in WEEKDAYS else said


def _own(fact):
    """"you have" or "your sister Mia has"."""
    return (fact["who"], "has", "had") if fact["who"] else ("you", "have", "had")


def is_past(fact, today):
    return bool(fact["past"] or fact["to"] and date.fromisoformat(fact["to"]) < today)


def sentence(item, today):
    """The authoritative text of a memory, true on the given day."""
    fact, said_on = item["fact"], day(item["said_on"], today)
    kind = fact["kind"]
    if kind == "preference":
        return f"You {'like' if fact['like'] else 'do not like'} {fact['object']}."
    if kind == "favorite":
        return f"Your favorite {fact['of']} is {fact['object']}."
    if kind == "person":
        return f"{fact['name']} is your {fact['role']}."
    if kind == "goal":
        return f"On {said_on} you said you {fact['said']}."
    if kind == "feeling":
        return f"On {day(fact['on'], today)} you said you {fact['said']}."
    if kind == "note":
        return f"On {said_on} you said: {fact['said']}."
    who, has, had = _own(fact)
    thing = f"{_article(fact['noun'])} {fact['noun']}{fact['tail']}"
    if fact["from"] is None:
        return f"On {said_on} you mentioned {'that ' + who + ' has ' if fact['who'] else ''}{thing}. You did not say when."
    certain = fact["from"] == fact["to"]
    if fact["past"]:
        return f"{who.capitalize() if not fact['who'] else who[0].upper() + who[1:]} had {thing} on {day(fact['from'], today, True)}." if certain else f"On {said_on} you said {who} had {thing} {_then(fact)}."
    start = who[0].upper() + who[1:]
    if is_past(fact, today):
        planned = f"{start} had {thing} planned for {day(fact['from'], today, True)}." if certain else f"On {said_on} you said {who} {has} {thing} {_then(fact)}."
        return f"{planned} {UNKNOWN_OUTCOME}"
    return f"{start} {has} {thing} on {day(fact['from'], today, True)}." if certain else f"On {said_on} you said {who} {has} {thing} {_then(fact)}."


def short(item, today):
    """The fact alone, for editing."""
    fact = item["fact"]
    if fact["kind"] in ("goal", "feeling", "note"):
        said = fact["said"]
        return (f"You {said}" if fact["kind"] != "note" else said[0].upper() + said[1:]) + "."
    if fact["kind"] == "event" and (fact["from"] is None or fact["from"] != fact["to"]):
        who, has, had = _own(fact)
        text = f"{who} {had if fact['past'] else has} {_article(fact['noun'])} {fact['noun']}{fact['tail']}" + (f" {_then(fact)}" if fact["from"] else "")
        return text[0].upper() + text[1:] + "."
    if fact["kind"] == "event" and is_past(fact, today) and not fact["past"]:
        return sentence({**item, "fact": {**fact, "past": True}}, today)
    return sentence(item, today)


def follow_up(item, today):
    """The one friendly question about an event, if follow-ups are on."""
    fact = item["fact"]
    thing = f"{_article(fact['noun'])} {fact['noun']}{fact['tail']}"
    who = f"{fact['who']} has " if fact["who"] else ""
    return f"You mentioned {'that ' + who if who else ''}{thing} on {day(fact['from'], today, True)}. " + (HOW_DID_IT_GO if is_past(fact, today) else "How are you feeling about it?")


# recognition ------------------------------------------------------------------------------------------
def normal(text):
    """One string without spaces, so "co-worker" and "coworker" are equal but no word can be added, dropped or changed."""
    text = text.lower().replace("\u2019", "'").replace("can't", "can not").replace("favourite", "favorite").replace("neighbour", "neighbor")
    for short, full in _EXPAND:
        text = text.replace(short, full)
    text = re.sub(r"\b(you|your \w+|it|that|he|she|[a-z]+)'s (?=(?:your|my|a|an|the)\b)", r"\1 is ", text)
    text = re.sub(rf"\b({'|'.join(MONTHS)}) (?:the )?({'|'.join(sorted(_ORDINALS, key=len, reverse=True))})\b", lambda m: f"{m.group(1)} {_ORDINALS.index(m.group(2)) + 1}", text.replace("-", " "))
    words = rules.tokens(re.sub(r"[-,]", " ", text))
    out = [w for i, w in enumerate(words) if not (w in ("st", "nd", "rd", "th") and i and words[i - 1].isdigit())]
    return "|".join(out)


def _forms(text):
    return normal(text).replace("|", "")


def _dates(iso, today):
    """"on Wednesday, December 30" with or without the weekday, never the weekday alone."""
    return [f"on {day(iso, today, True)}", f"on {day(iso, today)}"]


def wordings(item, today):
    """Every accepted way to say one memory."""
    fact, kind = item["fact"], item["fact"]["kind"]
    full = [sentence(item, today)]
    told = ["you said", "you said that", "you told me", "you told me that", "you mentioned", "you mentioned that"]
    if kind == "preference":
        verbs = ("like", "enjoy", "are into") if fact["like"] else ("do not like", "do not enjoy", "dislike")
        cores = [f"you {v} {fact['object']}" for v in verbs]
        return full + cores + [f"{t} {c}" for t in told for c in cores]
    if kind == "favorite":
        cores = [f"your favorite {fact['of']} is {fact['object']}", f"{fact['object']} is your favorite {fact['of']}"]
        return full + cores + [f"{t} {c}" for t in told for c in cores]
    if kind == "person":
        cores = [f"{fact['name']} is your {fact['role']}", f"your {fact['role']} is {fact['name']}", f"your {fact['role']} is called {fact['name']}"]
        return full + cores + [f"{t} {c}" for t in told for c in cores]
    if kind in ("goal", "feeling", "note"):
        on = f"on {day(fact['on'] if kind == 'feeling' else item['said_on'], today)}"
        what = fact["said"] if kind == "note" else f"you {fact['said']}"
        return full + [f"{on} {t} {what}" for t in told] + [f"{t} {on}{that} {what}" for t in ("you said", "you told me", "you mentioned") for that in ("", " that")] + ([f"{t} {what} {on}" for t in told] if kind == "feeling" else [])
    who, has, had = _own(fact)
    thing = f"{_article(fact['noun'])} {fact['noun']}{fact['tail']}"
    if fact["from"] is None or fact["from"] != fact["to"]:
        return full  # the doubt has to be said exactly
    dates = _dates(fact["from"], today)
    if fact["past"]:
        return full + [f"{who} had {thing} {d}" for d in dates]
    owner = f"{fact['who']}'s" if fact["who"] else "your"
    if is_past(fact, today):
        cores = [f"{who} had {thing} planned {d.replace('on ', 'for ', 1)}" for d in dates] + [f"{t} {who} had {thing} {d}" for t in ("you said", "you told me", "you mentioned") for d in dates]
        if not fact["who"]:
            cores += [f"you {v} {thing} {d}" for v in ("mentioned", "told me about") for d in dates]
        return full + [f"{c} {end}" for c in cores for end in (UNKNOWN_OUTCOME, "I don't know how it went", HOW_DID_IT_GO)]
    return full + [f"{who} {has} {thing} {d}" for d in dates] + [f"{d} {who} {has} {thing}" for d in dates] + [f"{t} {who} {has} {thing} {d}" for t in told for d in dates] + \
        [f"{owner} {fact['noun']}{fact['tail']} is {c}{d}" for d in dates for c in ("", "coming up ")] + \
        [f"{who} {has} {a} {fact['noun']}{fact['tail']}{c} {d}" for a in ("that", "your", _article(fact["noun"])) if a != "your" or not fact["who"] for c in ("", " coming up") for d in dates]


# Openings that state nothing. The "just ..." ones are what Gemini said in the live run of 2026-12-28.
_BEFORE = ("yes", "yeah", "sure", "okay", "well", "of course", "right", "just a heads up", "a heads up", "just so you know", "just a reminder", "a quick reminder", "just a quick reminder", "here is what I have")


def says(heard, facts):
    """Does the speech say these facts, in this order, and nothing else? facts: lists of accepted wordings."""
    left = _forms(heard)
    if not left:
        return False
    pattern = "(?:" + "|".join(map(re.escape, map(_forms, _BEFORE))) + ")?"
    for number, options in enumerate(facts):
        if number:
            pattern += "(?:and|also|andalso)?"
        pattern += "(?:" + "|".join(re.escape(_forms(o)) for o in sorted(set(options), key=len, reverse=True)) + ")"
    return re.fullmatch(pattern, left) is not None
