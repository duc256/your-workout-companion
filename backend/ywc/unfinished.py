"""A set told in pieces or heard badly: keep what was understood and ask only for the rest.

Only values are kept, never the words. Numbers are never repaired or guessed. A badly heard exercise is only
ever suggested ("Was that incline press?"); without a yes it is not used.
"""
import difflib
import re

from . import text as rules

LASTS = 3  # utterances an unfinished set waits through
CLOSE = 0.72  # how alike a misheard name must be to be suggested
LIFTS = {"press", "squat", "deadlift", "row", "curl", "bench", "lunge", "pulldown", "pullup", "chinup", "dip", "raise", "fly", "extension", "thrust", "shrug",
         "pushup", "situp", "stepup", "crunch", "pushdown", "crossover", "kickback", "facepull", "skullcrusher", "glutebridge", "pecdeck"}
BODYWEIGHT = {"pullup", "chinup", "pushup", "situp", "stepup", "crunch", "dip"}  # usually told without a weight
EQUIPMENT = {"dumbbell", "barbell", "cable", "machine"}
_KINDS = set("incline decline flat seated standing leg hip lat lateral front back overhead shoulder chest calf hammer romanian goblet split preacher tricep bicep close grip wide smith military arnold bulgarian hack sumo reverse upright tbar".split())
_ONE_WORD = re.compile(r"\b(pull|chin|push|sit|step)[ -]?(up)s?\b|\b(face) ?(pull)s?\b|\b(skull) ?(crusher)s?\b|\b(glute) ?(bridge)s?\b|\b(pec) ?(dec)k?\b|\b(t)[ -]?(bar)\b", re.I)
COMMON = ("bench press", "incline press", "shoulder press", "overhead press", "leg press", "squat", "deadlift", "barbell row", "barbell curl", "lat pulldown", "lateral raise", "hip thrust", "lunge")
NEEDS_MORE = {"press", "raise", "extension", "thrust"}  # says little alone: "in client press" is a misheard name
_FORMS = {form: lift for lift, forms in {"press": "presse pressed pressing", "incline": "inclined", "decline": "declined", "curl": "curled curling", "row": "rowed rowing",
                                         "squat": "squatted squatting", "deadlift": "deadlifted deadlifting", "bench": "benched benching", "fly": "flie flye flies flyes", "crunch": "crunche"}.items() for form in forms.split()}
_FILLER = set("""i i'm i've it it's its that's thats they was were is the a an my that this those um uh oh of on for with by and just did do done finished finish completed got hit say said mean meant set okay ok yeah yes no
 not sorry wait actually so about like to at think them hand side arm per each total in please make reps rep lb kg times x log save keep record now then well one
 doing did time again another round today first felt feel good great easy hard tough heavy light really pretty okay""".split())
_WEIGHT = re.compile(r"\b(\d+(?:\.\d+)?) (lb|kg)\b")
_PAIR = re.compile(r"\b(\d+(?:\.\d+)?) (?:(?:lb|kg) )?(?:(?:per|each|a) (?:hand|side|arm) )?(?:for|by|times|x) (\d+)\b(?! (?:lb|kg|second|minute))")
_REPS = re.compile(r"\b(\d+) (?:rep|wraps?|wrapped|raps?|rapped|breaths?)\b")
_RUN_TOGETHER = re.compile(r"\b(\d+(?:\.\d+)?) ?[\u00d7x*] ?40?(\d\d) ?(?=(?:reps?|wraps?|wrapped|raps?|rapped)\b)", re.I)  # "50\u00d74010 reps" was "50 for 10 reps"


# What the owner's iPhone wrote for these words, and close relatives. They count only next to another word of a name: "blood pressure" is not a press.
_LIKE_PRESS = {"pressure", "pressures", "rest", "rests", "price", "prices", "prize", "breast", "dress", "fresh", "pres", "precious"}
_LIKE_BENCH = {"binge", "branch", "bunch", "beach", "bent", "bend", "ben's"}
_LIKE_REPS = {8: "it ate eat hate eight", 10: "tan ten then than tin", 4: "four for", 2: "two to too", 3: "three tree free", 5: "five fife", 6: "six sex sick", 7: "seven heaven", 9: "nine line wine", 12: "twelve shelf"}
_SOUNDS_LIKE = {word: number for number, words in _LIKE_REPS.items() for word in words.split()}
_REP_WORD = {"rep", "reps", "wrap", "wraps", "rap", "raps", "wrapped", "rapped", "breath", "breaths"}


def repaired(value):
    """"Binge press" and "inclined rest" have one sensible meaning in a gym. Only for names, never for numbers."""
    words = value.split()
    for i, word in enumerate(words):
        if word in _LIKE_BENCH and i + 1 < len(words) and lift_words(words[i + 1])[:1] and (words[i + 1] in _LIKE_PRESS or lift_words(words[i + 1]) == ["press"]):
            words[i] = "bench"
        if i and word in _LIKE_PRESS and (lift_words(words[i - 1]) or [""])[0] in _KINDS | EQUIPMENT | {"bench"}:
            words[i] = "press"
    return " ".join(words)


def sounded_reps(said, alone=False):
    """"Another set it wraps" is probably eight reps. Only to ask "Did you mean 8 reps?", never used without a yes."""
    words = rules.canonical(said)
    if alone and len(words) == 1:
        return _SOUNDS_LIKE.get(words[0])
    if rules.numbers(re.sub(r"\b\d+(?:\.\d+)? (?:lb|kg)\b", " ", " ".join(words))):
        return None
    if len(words) == 2 and words[0] == "and" and words[1] in _REP_WORD:
        return 10
    return next((_SOUNDS_LIKE[a] for a, b in zip(words, words[1:]) if b in _REP_WORD and a in _SOUNDS_LIKE), None)


def _joined(found):
    word = "".join(g for g in found.groups() if g).lower()
    return "pecdeck" if word == "pecdec" else word


_SHORT_FOR = set("it's that's what's who's where's there's here's he's she's let's ben's how's".split())


def lift_words(value):
    """The words of a name, with other forms of the same lift unified: "incline pressed" is "incline press"."""
    words = [w if w in _SHORT_FOR else re.sub(r"'s?$", "", w) for w in rules.tokens(_ONE_WORD.sub(_joined, value))]  # "good morning's"
    words = [w[:-1] if len(w) > 3 and w not in _SHORT_FOR and w.endswith("s") and not w.endswith("ss") else w for w in words]
    return [_FORMS.get(w, w) for w in words]


def _closest(words, names):
    """The one known exercise that sounds like these words, or None. Two that fit equally well are none."""
    said = "".join(words)
    scores = {}
    for name in names:
        plain = lift_words(name)
        for spoken in {"".join(plain), "".join(w for w in plain if w not in EQUIPMENT)}:
            scores[name] = max(scores.get(name, 0), difflib.SequenceMatcher(None, said, spoken).ratio())
    best = sorted(scores, key=scores.get, reverse=True)[:2]
    if not best or scores[best[0]] < CLOSE or len(said) < 5:
        return None
    second = best[1] if len(best) > 1 else None
    if second and scores[best[0]] - scores[second] < 0.05:
        return None
    return best[0]


def read(said, names):
    """What this says about a set: {"exercise", "guess", "weight", "unit", "reps", "basis"} with None for the rest, and "only": nothing else is said."""
    together = _RUN_TOGETHER.search(said)
    together = together if together and 1 <= int(together[2]) <= 30 else None
    if together:
        said = f"{said[:together.start()]}{together[1]} for {int(together[2])} {said[together.end():]}"
    line = re.sub(r"\b(lb|kg) 4 (?=\d{1,2} rep\b)", r"\1 for ", " ".join(rules.canonical(said)))  # "40 pounds four twelve reps"
    found = dict.fromkeys(("exercise", "guess", "weight", "unit", "reps"))
    weight, pair, reps = _WEIGHT.search(line), _PAIR.search(line), _REPS.search(line)
    if weight:
        found["weight"], found["unit"] = float(weight[1]), weight[2]
    if pair:
        found["weight"], found["reps"] = float(pair[1]), int(pair[2])
    if reps:
        found["reps"] = int(reps[1])
    used = {float(found[k]) for k in ("weight", "reps") if found[k] is not None}
    left = [n for n in rules.numbers_of_a_set(line) if n not in used]
    found["lone"] = left[0] if len(left) == 1 and not used else None
    found["odd"] = bool(left) and found["lone"] is None  # numbers that fit nowhere
    found["basis"] = rules.stated_basis(said)
    found["maybe_reps"] = sounded_reps(said) if found["reps"] is None and found["lone"] is None and not found["odd"] else None
    if together:  # a guess like every other misheard number: asked about
        found["reps"], found["maybe_reps"] = None, int(together[2])
    elif found["reps"] and re.fullmatch(r"4(?:[1-9]|[12]\d|30)", str(found["reps"])) and found["reps"] >= 400:  # "412 reps" was "for 12 reps"
        found["reps"], found["maybe_reps"] = None, int(str(found["reps"])[1:])
    known = LIFTS | EQUIPMENT | _KINDS | _name_words(names)
    before = re.split(r"\b\d", line)[0] if re.search(r"\d", line) else line
    after = re.sub(r"^.*\d(?:\.\d+)?", "", rules.without_save(line) if rules.save_request(said) else line) if re.search(r"\d", line) else ""
    words = []
    for part in (before, after):  # "incline press 60 for 8" or "60 for 8 on incline press"
        words = [w for w in lift_words(part) if w not in _FILLER and not re.fullmatch(r"wrap|wrapped|rap|rapped|breath|luggage|login|lock", w)]
        if words:
            break
    mine, place = own_name(lift_words(line), names)
    if mine:
        said_words = lift_words(line)
        left = said_words[:place] + said_words[place + len(lift_words(mine)):]
        found.update(exercise=mine, only=all(w in _FILLER or re.fullmatch(r"[\d.]+|luggage|login|lock", w) for w in left), anything=True)
        return found
    run, runs = [], []
    for word in [*words, None]:  # the longest stretch that is a name: "another set on incline press"
        if word in known:
            run.append(word)
        else:
            runs, run = [*runs, run], []
    named = max((r for r in runs if set(r) & LIFTS), key=len, default=[])
    unclear = not named or len(named) == 1 and named[0] in NEEDS_MORE and len(words) > 1
    if words and unclear:
        heard = [w for w in lift_words(part) if w not in _FILLER - {"in"}]  # "in client" is "incline"
        fixed = lift_words(repaired(" ".join(heard)))
        found["guess"] = (_closest(fixed, names) or _closest(fixed, COMMON) if fixed != heard else None) or _closest(heard, names) or _closest(words, names) or _closest(heard, COMMON) or _closest(words, COMMON)
    if named and not found["guess"]:
        found["exercise"] = " ".join(named)
    found["only"] = not words or named == words or bool(found["guess"])
    found["anything"] = any(found[k] is not None for k in ("exercise", "guess", "weight", "reps", "lone", "maybe_reps"))
    return found


_SWITCH = re.compile(r"(?:^|\b(?:okay|ok|so|now|and|then|alright|well) |[,.;] ?)(?:(?:i'm|i am|we're|we are) (?:now |just |currently |already )?(?:doing|on|starting|at|moving on to|moving onto|moving to|switching to|back (?:on|to))|"
                     r"(?:i |we |i'm |i've )?(?:moving|switching|changing|switched|changed|moved|switch|move) (?:onto|(?:on |over |back )?(?:to|two|too))|starting with|(?:let's|let us) (?:do|start|start with|move to|switch to)|"
                     r"(?:time for|on to|onto|back to|now for|next up(?: is)?|next exercise(?: is)?|the exercise is))\s+(?P<rest>[^.!?]+)[.!]?$")
_LATER = re.compile(r"\b(?:later|tonight|tomorrow|next|after|before|soon|on (?:mon|tues|wednes|thurs|fri|satur|sun)day|(?:mon|tues|wednes|thurs|fri|satur|sun)days?|usually|always|sometimes|every|maybe|if|when)\b")


def switch(said, names):
    """("sure", exercise) or ("unclear", guess) when the user says what they are doing now; otherwise None. It is no finished set."""
    lowered = " ".join(said.lower().replace("\u2019", "'").split())
    found = _SWITCH.search(lowered)
    if not found or lowered.endswith("?") or rules.numbers_of_a_set(re.sub(r"\b(?:on|over|back|moving|switching|move|switch) (?:two|too)\b", " ", lowered)) or not rules.own_report(said) or rules.INTENTION.search(lowered) or _LATER.search(re.sub(r"next (?:up|exercise)", "", lowered)):
        return None
    rest = repaired(found["rest"])
    new = read(rest, names)
    if "pressure" in rest.split() and re.search(r"\bnow\b|\bmov|\bswitch", lowered) and len(rest.split()) <= 3:
        return ("unclear", new["guess"])  # some press, but which one is not clear
    if not new["only"]:
        like = _like_lift([w for w in lift_words(rest) if w not in _FILLER], LIFTS | EQUIPMENT | _KINDS)
        return ("unclear", like) if like else None
    return ("sure", new["exercise"]) if new["exercise"] else ("unclear", new["guess"]) if new["guess"] else None


_LIKE_LIFT = {**dict.fromkeys(("squash", "squashed", "squashe", "squad", "squatch"), "squat"), "lounge": "lunge"}  # heard on the phone; only ever suggested


def _like_lift(words, known):
    fixed = [_LIKE_LIFT.get(w, w) for w in words]
    return " ".join(fixed) if fixed != words and set(fixed) <= known else None


_SORRY = r"(?P<sorry>(?:(?:no|nope|sorry|wait|actually|oh|oops|okay|ok|well|i think|my bad|my mistake|correction)[ ,.;!]+)*)"
_WAS = re.compile(_SORRY + r"(?P<what>(?:that|it|this|those|the|my|set)(?: [a-z0-9]+){0,6}?) (?P<verb>was|were|is|should have been|should've been|should be) (?P<rest>.+)")
_MEANT = re.compile(_SORRY + r"i (?P<verb>mean|meant|did)(?: to say)? (?P<rest>.+)")
_CHANGE_TO = re.compile(_SORRY + r"(?:please )?(?:change|make|rename|switch|correct|fix) (?P<what>(?:that|it|this|the|my)(?: [a-z]+){0,6}?)(?: to| into)? (?P<rest>.+)")
_NOT_THIS = re.compile(_SORRY + r"(?P<rest>not .+)")
_AROUND_NAME = set("a an the my on for of set sets actually really please instead supposed to be meant me exercise".split())
_ORDER = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1, "latest": -1}
_FIGURE_WORDS = re.compile(r"\b\d+(?:\.\d+)?\b|\b(?:lb|kg|rep|per|each|hand|side|arm|total|in|with|at|by|times|x|for)\b")


def name_in(part, names):
    """(exercise, guess) if this part is only the name of an exercise, perhaps with figures. "A great bench press" is praise, not a name."""
    heard = " ".join(rules.canonical(repaired(part)))
    words = [w for w in lift_words(_FIGURE_WORDS.sub(" ", heard)) if w not in _AROUND_NAME]
    mine, place = own_name(lift_words(heard), names)
    if mine and re.search(r"\ban? ", heard):  # "a good morning" is no exercise
        return None, None
    if mine and all(w in _AROUND_NAME or _FIGURE_WORDS.fullmatch(w) for w in lift_words(heard)[:place] + lift_words(heard)[place + len(lift_words(mine)):]):
        return mine, None
    if not words or len(words) > 5:
        return None, None
    known = LIFTS | EQUIPMENT | _KINDS | _name_words(names)
    if _like_lift(words, known):
        return None, _like_lift(words, known)
    if set(words) <= known and set(words) & (LIFTS | _name_words(names) - EQUIPMENT - _KINDS):
        return " ".join(words), None
    if set(words) <= known or {w for w in words if w not in _FILLER} <= known:  # only an equipment word, or a remark: "a great bench press"
        return None, None
    near = [w for w in lift_words(part) if w not in _AROUND_NAME - {"in"} and not re.search(r"\d", w)]
    guess = _closest(near, names) or _closest(near, COMMON)
    odd = [w for w in near if w not in known and w != "in"]  # "client" sounds like "incline"; "tv" sounds like nothing in "curl"
    return None, guess if guess and all(max(difflib.SequenceMatcher(None, w, k).ratio() for k in lift_words(guess)) >= 0.45 for w in odd) else None


def which(what, names):
    """What "that", "the first one" or "the second bench press set" points at: {"place", "old"}, or None if it is no set."""
    heard = " ".join(rules.tokens(what))
    heard = re.sub(r"(?<!\bset)(?<!\bnumber) 1$", "", heard)  # "that one", "the first one": the word is written as a figure
    words = [w for w in heard.split() if w not in {"number", "that", "it", "this", "those", "the", "my", "set", "sets", "one", "ones", "exercise", "i", "mean", "meant", "no", "yes"}]
    words = [next((k for k, v in _ORDER.items() if v == int(w) and k != "latest"), w) if w.isdigit() and 1 <= int(w) <= 5 else w for w in words]
    places = [w for w in words if w in _ORDER]
    rest = [w for w in words if w not in _ORDER]
    old = name_in(" ".join(rest), names)[0] if rest else None
    if len(places) > 1 or rest and not old:
        return None
    return {"place": _ORDER[places[0]] if places else None, "old": old}


def _figures(part, names):
    """The numbers said together with the right exercise. "unclear" if one of them fits nowhere: it must not be dropped in silence."""
    found = read(part, names)
    lone = found["lone"]
    if lone is not None and found["basis"]:  # "16 per hand"
        found["weight"], lone = lone, None
    elif lone is not None and lone.is_integer() and re.search(r"\bfor (?:\d+)$", " ".join(rules.canonical(part))):  # "for 8"
        found["reps"], lone = int(lone), None
    return {**{k: found[k] for k in ("weight", "unit", "reps", "basis")}, "unclear": lone is not None or found["odd"] or found["maybe_reps"] is not None}


def rename(said, names):
    """"Actually, that was incline press": the exercise of a set was wrong. None if this says something else.

    {"exercise" or "guess" (both None: only what it was not), "place", "old", "weight", "unit", "reps", "basis", "verb", "sorry"}
    """
    line = " ".join(said.lower().replace("\u2019", "'").replace("wasn't", "was not").replace("isn't", "is not").split()).strip(" .!")
    line = re.sub(r"[,.]? (?:and )?(?:log|save) (?:it|that)(?: please)?$", "", line)
    if line.endswith("?") or len(line.split()) > 18:
        return None
    for pattern in (_WAS, _MEANT, _CHANGE_TO, _NOT_THIS):
        found = pattern.fullmatch(line)
        if not found:
            continue
        parts = found.groupdict()
        target = which(parts.get("what") or "that", names)
        if target is None:
            continue
        yes, no = [], []
        for piece in re.split(r"[,;.] *|(?=\bnot\b)|(?=\binstead of\b)|\bbut\b|\b(?:it|that) was\b", parts["rest"]):
            piece = piece.strip()
            denied = re.match(r"(?:not|instead of)\b", piece)
            piece = re.sub(r"^(?:not|instead of)\b", "", piece).strip()
            if piece:
                (no if denied else yes).append(piece)
        while len(yes) > 1 and name_in(yes[1], names) == (None, None) and rules.numbers_of_a_set(yes[1]):  # "incline press, 16 per hand"
            yes[:2] = [f"{yes[0]} {yes[1]}"]
        if len(yes) > 1 or len(no) > 1:
            return None
        old = name_in(no[0], names)[0] if no else None
        if no and not old:
            return None
        exercise, guess = name_in(yes[0], names) if yes else (None, None)
        strange = None
        from . import newnames  # "actually, that was good mornings"
        if yes and not exercise and (parts["sorry"] or target["place"] or target["old"] or old or pattern is _CHANGE_TO or pattern is _MEANT and set(lift_words(yes[0])[-1:]) & (newnames._MOVES | LIFTS)):
            strange = newnames.look(_FIGURE_WORDS.sub(" ", " ".join(rules.canonical(yes[0]))), names)
            guess = strange[1] if strange and strange[0] == "guess" else guess
        if yes and not exercise and not guess and not strange:
            continue
        figures = _figures(yes[0], names) if yes else dict.fromkeys(("weight", "unit", "reps", "basis", "unclear"))
        return {"exercise": exercise, "guess": guess, "new": strange[-1] if strange else None, "place": target["place"], "old": target["old"] or old, "verb": parts["verb"] if "verb" in parts else "was",
                "sorry": bool(re.search(r"\b(?:no|nope|sorry|wait|actually|oops|mistake|bad|correction)\b", parts["sorry"])),
                "several": bool(re.match(r"those\b", parts.get("what") or "")), **{k: figures[k] for k in ("weight", "unit", "reps", "basis", "unclear")}}
    return None


def alike(heard, known, factor=1):
    """"Sixteen" and "sixty" sound the same. The other one, if it is nearer to the known numbers (factor times nearer); otherwise None."""
    known = [n for n in known if n is not None]
    if heard is None or not known or float(heard) != int(heard):
        return None
    other = {n: (n - 10) * 10 for n in range(13, 20)} | {(n - 10) * 10: n for n in range(13, 20)}
    other = other.get(int(heard))
    return other if other is not None and factor * min(abs(other - n) for n in known) < min(abs(heard - n) for n in known) else None


_THE_LAST = r"(?:the |my |that |our )?(?:(?:last|previous|earlier) (?:1|one|set|weight)|(?:1|one|set|weight) before|(?:last|previous))\b"
_SAME_AS = re.compile(r"\b(?:the |exact |exactly |just )*same(?P<what> weight| reps)?(?: (?:1|one|set|thing))? (?:as|with|like|is|to|than|of) (?:in |on |for )?" + _THE_LAST)
_LIKE_LAST = re.compile(r"\b(?:just |exactly )?(?:like|as) " + _THE_LAST + r"|\b(?:1|one) more like (?:that|it)\b|\b(?:did|do|done) (?:it again|(?:the )?same(?: thing)?)$|\b(?:another|1 more|one more)(?: 1| one| set)? (?:the |of the )?same(?: thing| one| 1)?$")
_BACK = {"same", "before", "previous", "last", "again", "unchanged", "earlier"}
_BACK_AROUND = _BACK | set("""the a as with like than that that's this it it's is was 1 one ones set sets weight weights thing time just exactly exact still also to of for from in my our me on at i i'm i've did had
used use using do doing keep keeping kept stay stays staying stick sticking go going and then yeah yes please okay ok oh um uh so pound pounds lb lbs kg kilo kilos amount number many much rep reps""".split())
_NO_CHANGE = re.compile(r"(?:no change|nothing changed|(?:it |i )?did ?n[o']t change(?: it)?|(?:keep|leave) (?:it|that|the weight)(?: there| the same)?)")


def refers_back(said):
    """Only as the answer to "What weight?" or "How many reps?": any short way to say "as in the set before", in any order of words."""
    words = same_again(said).split()
    line = " ".join(words)
    return 0 < len(words) <= 9 and not said.strip().endswith("?") and not re.search(r"\b1 rep", line) and bool(set(words) & _BACK and set(words) <= _BACK_AROUND or _NO_CHANGE.fullmatch(line))


def not_understood(said):
    """A word or two that make no sense as an answer, most likely misheard. Worth asking again; a whole sentence is another topic."""
    return len(rules.tokens(said)) <= 3 and not rules.numbers(said) and not said.strip().endswith("?") and not rules.wants_reply(said) and not rules.save_request(said) \
        and not rules.abandons(said) and switch(said, []) is None


def same_again(said):
    """"Steam weight" is "same weight". "Some weight" can be meant, so it counts only as the answer to "What weight?"."""
    line = re.sub(r"\b(?:steam|stem|seem|team|sane) (?=weight\b)", "same ", " ".join(rules.tokens(said)))
    line = _SAME_AS.sub(lambda m: f"same{m['what']}" if m["what"] else "same again", line)
    line = _LIKE_LAST.sub("same again", line)
    return re.sub(r"\bsame(?: again)? (?:but|except|just|only)(?: with| for)? (?=\d)", "same again ", line)


def garbled_reps(said):
    """"And wrap" for "ten reps": reps were said, but no number was understood."""
    words = rules.canonical(said)
    return len(words) <= 4 and bool(set(words) & _REP_WORD) and not rules.numbers(said)


def merge(draft, new):
    """What was said now completes or replaces what was understood before."""
    merged = {**draft, **{k: new[k] for k in ("weight", "unit", "reps", "basis") if new[k] is not None}}
    if new["exercise"] or new["guess"]:
        merged["exercise"], merged["guess"] = new["exercise"], new["guess"]
    if merged["reps"] is None and new.get("maybe_reps") is not None:
        merged["maybe_reps"] = new["maybe_reps"]
    if new["lone"] is not None:
        if merged["reps"] is None and merged["weight"] is not None and new["lone"].is_integer():
            merged["reps"] = int(new["lone"])
        elif merged["weight"] is None and merged["reps"] is not None:
            merged["weight"] = new["lone"]
        else:
            return None  # which number it is meant to be is not clear
    return merged


def _name_words(names):
    """The words of names with a lift in them. "Good" and "morning" count only together."""
    return {w for n in names if set(lift_words(n)) & LIFTS for w in lift_words(n)}


def own_name(words, names):
    """(name, its place) if a confirmed name of the user is in these words, all of it and in order. "Good" and "morning" alone mean nothing."""
    for name in sorted((n for n in names if not set(lift_words(n)) & LIFTS), key=len, reverse=True):
        parts = lift_words(name)
        place = next((i for i in range(len(words) - len(parts) + 1) if words[i:i + len(parts)] == parts), None)
        if parts and place is not None:
            return name, place
    return None, None


def missing(draft):
    """What to ask next, or None when the set is complete."""
    if draft["exercise"] is None and draft.get("new"):
        return "exercise_new"
    if draft["exercise"] is None:
        return "exercise_unclear" if draft["guess"] else "exercise_missing"
    if draft["weight"] is None and draft.get("needs_weight"):
        return "weight_missing"
    if draft["reps"] is None and draft.get("maybe_reps"):
        return "reps_unclear"
    if draft["reps"] is None:
        return "reps_missing" if draft["weight"] is not None else "details_missing"
    return None
