"""Exercises this person does that are in no list: "good mornings". Heard only in clear gym phrases, and used only after a yes.

A name is data: one to four plain words. It is never taken from a chat, a plan, a question or somebody else's workout.
"""
import re

from . import text as rules
from . import unfinished as u

MAX_WORDS, MAX_LETTERS = 4, 40
_BUILT_IN = u.LIFTS | u.EQUIPMENT | u._KINDS
# Moves that are said in the singular. Otherwise a name ends with a lift or with "s": "burpees", "good mornings".
_MOVES = set("""swing plank carry walk clean snatch jerk pull push hold jump burpee crawl twist hinge climb climber roll rollout bridge morning throw slam kick getup get-up up
 sprint stretch hop jack thruster rotation adduction abduction pullover pullthrough hyperextension complex sit stand wheel woodchop chop hang""".split())
_LEAD = set("a an the my some more of on for like another with just doing at is called named".split())
_TAIL = set("now today then again please next instead too here right for with at and exercise exercises".split())
# None of these is part of a name. Everyday things people are "doing" or have "finished".
_NOT_A_NAME = set("""i you he she it we they me him her us them his their our your this that these those there what which who how why when where not no yes never nothing something anything everything everyone someone
 am is are was were be been being have has had do does did will would can could should may might must want need think know feel felt feels said says say tell told ask asked go going gone went come came
 and or but if so because than while about after before until without into from over under very really great fine well okay ok sure thanks thank sorry please maybe
 set sets rep reps weight weights pound pounds lb lbs kg kilos kilograms side hand arm total rest timer warmup warmups warm minute minutes second seconds hour hours time times day days week weeks year years
 plate plates bar bars bench benches time set-up
 dish dishes chore chores errand errands grocery groceries email emails tax taxes bill bills homework laundry work job class classes meeting meetings call calls game games movie movies show shows song songs book books
 news stories story joke jokes question questions thing things stuff lot lots bit people friend friends kid kids guy guys girl girls dog dogs cat cats car cars house home gym school store phone music video videos
 lunch dinner breakfast coffee food water beer beers drink drinks snack snacks sandwich sandwiches wrap wraps bed sleep shower break pants shoes clothes dollars bucks miles steps plans results business numbers
 delete remove erase undo cancel change save log logs record records show play stop start all both any each every read open close send ignore forget remember history profile data
 its thats whats whos hes shes lets im ive id dont didnt cant wont plus less minus times yours hers ours theirs perhaps besides guess yes across towards unless
 gives takes makes goes looks feels seems means gets needs wants works keeps says does gains loses weighs costs hurts helps comes runs tries turns starts stops ends follows reads
 always sometimes usually photos pictures notes tests exams papers slides tickets words""".split()) - {"up"}
_AFTER = r"(?: (?:at|with|for|on|of|times|x))*"
_OF = re.compile(r"\b(?:rep|reps|set|sets) (?:of|on) (?P<name>[a-z' -]+?)(?=" + _AFTER + r" \d|$)")
_DID = re.compile(r"\b(?:finished|completed|did|done|hit|got)\b(?: (?:up|with))? (?P<name>[a-z' -]+?)(?=" + _AFTER + r" \d)")
_FIRST = re.compile(r"^(?P<name>[a-z' -]+?)(?=" + _AFTER + r" \d)")
_LAST = re.compile(r"\b(?:rep|lb|kg|\d) (?:on|of) (?P<name>[a-z' -]+)$")
_CALLED = re.compile(r"^(?:(?:okay|ok|so|now|and|then|well) )*(?:(?:it's|this is|that's|i have|i've got|add|let's add) )?(?:(?:a |my |the )?new exercise(?: is)?(?: called| named)?|(?:my |the )?(?:next )?exercise (?:is|was)(?: called| named)?) (?P<rest>[a-z' -]+)$")
_NOT_DOING = re.compile(r"\b(?:i'm|i am|we're|we are) (?:now |just |currently |already )?(?:on|at)\b|\btime for\b|\bnow for\b")
_ANSWER = re.compile(r"^(?:(?:no|nope|nah|yes|yeah|well|actually|sorry|oh|okay|ok|i said|i'm doing|i am doing|i was doing|i mean|i meant|i did|it was|it's|it is|that was|that's|they were|those were|the exercise is|the exercise was|it's called|called)\b[ ,.]*)+")


def built_in(name):
    words = u.lift_words(name)
    return bool(words) and set(words) <= _BUILT_IN and bool(set(words) & u.LIFTS)


def key(name):
    return "".join(u.lift_words(name))


def _trimmed(part):
    words = [w if w in u._SHORT_FOR else re.sub(r"'(?=s$)|'$", "", w) for w in rules.tokens(part.replace("-", " "))]  # "farmer's walks" is one name with "farmers walks"
    article = bool(words) and words[0] in ("a", "an")
    while words and (words[0] in _LEAD or words[0].isdigit()):
        words = words[1:]
    while words and words[-1] in _TAIL:
        words = words[:-1]
    return words, article


def _plausible(words, named=False):
    if not 1 <= len(words) <= MAX_WORDS or len(" ".join(words)) > MAX_LETTERS or set(words) & _NOT_A_NAME or not all(re.fullmatch(r"[a-z]{2,}|t", w) for w in words) or set(u.lift_words(" ".join(words))) <= u.EQUIPMENT | u._KINDS | u._FILLER - {"good", "easy", "hard", "light"}:
        return False
    last = words[-1]
    return named or last in _MOVES or bool(set(u.lift_words(" ".join(words))) & u.LIFTS) or len(last) > 3 and last.endswith("s") and not last.endswith("ss")


def look(part, names, named=False):
    """("new", name), ("guess", known name, name) when it may be a known one, or None: known, or no name at all."""
    words, article = _trimmed(part)
    said = " ".join(words)
    if not words or built_in(said) or any(key(said) == key(n) for n in names) or article and not named or not _plausible(words, named):
        return None
    lifts = u.lift_words(said)
    name = " ".join(lifts if set(lifts) & u.LIFTS else words)
    own = [n for n in names if not built_in(n)]
    shorter = [n for n in own if set(lifts) < set(u.lift_words(n))]  # "swings" for the known "kettlebell swings"
    if len(shorter) == 1:
        return "guess", shorter[0], name
    if any(set(u.lift_words(n)) < set(lifts) for n in own):  # "seated good mornings" are not good mornings
        return "new", name
    near = u._closest(lifts, names) or u.name_in(said, names)[1] or (u._closest(lifts, u.COMMON) if set(lifts) & u.LIFTS else None)
    return ("guess", near, name) if near else ("new", name)


def in_a_set(own, names):
    """The name in "I finished good mornings 95 pounds for 5 reps". The caller has checked that this is the user's own finished set."""
    line = " ".join(rules.canonical(own))
    line = rules.without_save(line) if rules.save_request(own) else line
    for pattern in (_OF, _DID, _LAST, _FIRST):
        found = pattern.search(line)
        if found:
            name = look(found["name"], names)
            sure = pattern is not _FIRST or len(rules.numbers_of_a_set(line)) > 1 or name and set(u.lift_words(name[-1])[-1:]) & (_MOVES | u.LIFTS)
            return name if sure else None  # "it's 412 reps" names nothing
    return None


def introduced(said, names):
    """"I'm doing good mornings now", "new exercise, good mornings"."""
    line = " ".join(said.lower().replace("\u2019", "'").split())
    if line.endswith("?") or rules.numbers_of_a_set(line) or not rules.own_report(said) or rules.INTENTION.search(re.sub(r"\bnext\b", "", line)):
        return None
    plain = re.sub(r"[,.:;!]+", " ", line)
    called = _CALLED.fullmatch(" ".join(plain.split()))
    if called:
        return look(called["rest"], names, named=True)
    found = u._SWITCH.search(line)
    if not found or _NOT_DOING.search(line) or u._LATER.search(re.sub(r"next (?:up|exercise)", "", line)):
        return None
    return look(found["rest"], names)


def answered(said, names):
    """(known name, guess, new name) in a short answer such as "no, good mornings"."""
    line = " ".join(said.lower().replace("\u2019", "'").split()).strip(" .!")
    rest = _ANSWER.sub("", line)
    if not rest or line.endswith("?") or rules.numbers(rest) or len(rest.split()) > 6 or not rules.own_report(said):
        return None, None, None
    known, guess = u.name_in(rest, names)
    if known and (built_in(known) or known in names):
        return known, None, None
    found = look(rest, names)
    if found:
        return (None, None, found[1]) if found[0] == "new" else (None, found[1], found[2])
    return None, guess, None
