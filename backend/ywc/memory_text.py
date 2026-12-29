"""What the user's own words say about themselves. English rules, precision first: not understood means not kept.

parse() reads small structured facts out of an utterance. Nothing here trusts the model. Tested on fictional lines only.
"""
import re
from datetime import date, timedelta

from . import text as rules

WEEKDAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
MONTHS = "january february march april may june july august september october november december".split()
_SMALL = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}

# Independent of the model's opinion. Either one can stop an automatic save.
_SECRET = re.compile(r"\b(?:passwords?|passcode|pin (?:code|number)|social security|ssn|(?:card|account|routing|passport|licen[cs]e) numbers?|cvv|log ?in|api key|"
                     r"phone number|home address|email address)\b|\d{6,}|\S+@\S+")
_SENSITIVE = re.compile(
    r"\b(?:asthma\w*|diabet\w*|cancer|tumou?r|disease|illness|ill|sick\w*|injur\w*|hurts?|pain\w*|surger\w*|hospital\w*|clinic\w*|doctors?|dentist|medic\w*|pills?|"
    r"prescri\w*|diagnos\w*|allerg\w*|pregnan\w*|miscarr\w*|blood|heart|epilep\w*|disab\w*|weight loss|lose weight|diet\w*|therap\w*|psych\w*|counsel\w*|depress\w*|"
    r"anxi\w*|panic\w*|adhd|autis\w*|bipolar|ptsd|trauma\w*|suicid\w*|kill|die|died|dying|dead|death|self.?harm|hopeless|lonely|mental\w*|health\w*|disorder\w*|"
    r"eating disorder|debts?|loans?|mortgage|salar\w*|paycheck|bankrupt\w*|broke|owe[sd]?|money|rent|financ\w*|evict\w*|unemploy\w*|fired|laid off|bills?|"
    r"divorc\w*|separat\w*|break ?up|broke up|breaking up|cheat\w*|affair|custody|abus\w*|fight\w*|fought|argu\w*|funeral|passed away|widow\w*|ex|"
    r"hiv|aids|std|biops\w*|iron|rich|wealthy|poor|men|women|girls?|boys?|guys?|single|cocaine|heroin|meth|marijuana|alcohol\w*|drunk|drinks (?:a lot|too)|drinking|beer|wine|drugs?|weed|addict\w*|rehab|smok\w*|gambl\w*|arrest\w*|police|court|lawyer|lawsuit|jail|prison|immigra\w*|visa|asylum|"
    r"relig\w*|church|mosque|synagogue|pray\w*|politic\w*|vot(?:e|ed|ing)|gay|lesbian|bisexual|trans\w*|sex\w*|naked)\b")
_UNSURE_SENSITIVE = re.compile(r"\b(?:appointment|results?|scan|tests? came|check ?up|problems?|trouble|issues?|secret\w*|private\w*|confidential|embarrass\w*|ashamed|scared|afraid|"
                               r"cry\w*|cried|between us|don't tell|nobody knows|lost my|struggl\w*|hate my(?:self)?|worried)\b")
# Not the user's own plain statement about real life, or taken back in the same breath.
_TAKEN_BACK = re.compile(r"\b(?:no,? wait|wait,? no|not really|not true|just testing|never ?mind|i lied|never said|let's play|let's say|repeat after|say i|did you know|ha ?ha\w*|"
                         r"as an? [a-z]+,|before (?:he|she|they|it))\b|\bnot(?: at all)?[.!]*$")
_NOT_REAL = re.compile(
    r"[\"\u201c\u201d]|\b(?:if|imagine|pretend\w*|suppose|would|could have|should have|wish|hypothetical\w*|for example|kidding|joking|jokes?|sarcas\w*|dream(?:s|ed|t|ing)?|lyrics|"
    r"in (?:the|a|my|this) (?:movie|book|show|game|story|song|play|novel|series)|character|(?:he|she|they|someone|everyone|people|\w+) (?:says?|said|thinks?|told me)|quote|used to|role ?play)\b")
_HEDGED = re.compile(r"\b(?:maybe|might|(?<!in )(?<!on )may(?! \d)|probably|possibly|perhaps|i think|i guess|not sure|kind of|sort of)\b")
_LEAD = re.compile(r"^(?:(?:oh|well|so|hey|hi|okay|ok|yeah|yes|and|but|also|actually|anyway|you know(?: what)?|guess what|by the way|honestly|fun fact|please)\b[,:.!]?\s*)+", re.I)
_CLAUSES = re.compile(r"(?<=[.!?;])\s+|,?\s+(?:and|but|so)\s+(?=(?:i|i'm|i've|my|we|he|she|they|the|it|it's|there)\b)|,\s+(?=(?:don't|do not) remember\b)", re.I)

_ROLES = ("best friend|friend|coworker|co-worker|colleague|boss|manager|brother|sister|mom|mother|dad|father|wife|husband|girlfriend|boyfriend|partner|fianc[e\u00e9]+|roommate|"
          "neighbou?r|cousin|aunt|uncle|nephew|niece|grandmother|grandma|grandfather|grandpa|son|daughter|teacher|coach|trainer|classmate|dog|cat")
_EVENTS = ("interview|exam|test|quiz|trip|vacation|holiday|concert|wedding|birthday|party|race|marathon|game|match|meeting|presentation|flight|graduation|dinner|lunch|class|"
           "festival|conference|show|recital|deadline|competition|tournament|picnic|barbecue|reunion|audition|anniversary|ceremony|play|performance|visit")
_NAME = r"[A-Z][a-z]+(?:-[A-Z][a-z]+)?"
_NOT_NAMES = {w.capitalize() for w in "i he she it this that these those there today tomorrow yesterday tonight my your our we they you what who when where work life everything nothing one".split()} | {
    w.capitalize() for w in (*WEEKDAYS, *MONTHS)}
_MOODS = "tired|exhausted|sleepy|happy|excited|great|good|stressed|sad|nervous|proud|bored|relaxed|calm|frustrated|grumpy|motivated|annoyed|energized|overwhelmed|confident"
_SMALL_TALK = ("good", "great")  # "I am good" is a greeting, not something to remember by itself
_MORE = r"(?:so |really |very |pretty |a bit |a little |quite |super |too |just |also |still |all )*"
_GOAL_VERBS = "learn|visit|read|run|travel|get|become|finish|improve|write|build|see|climb|swim|practice|study|master|start|open|graduate|move"
_FLEETING = re.compile(r"\b(?:home|sleep|bed|eat|food|water|drink|break|going|started|this over|out of here|up|set|sets|reps?|now|tonight|today)\b")


# Automatic saving knows only these everyday subjects. Banning bad words is never complete; naming the harmless ones is.
_TOPICS = set("""food foods ramen pizza pasta sushi tacos taco burger burgers curry soup salad rice noodles bread cheese chocolate ice cream cake cookies coffee tea juice fruit apples bananas broccoli
 vegetables spicy sweet salty breakfast dessert snacks cooking baking italian mexican japanese chinese korean thai indian french greek spanish vietnamese american
 music songs song rock pop jazz classical country metal punk folk electronic piano guitar drums violin singing concerts hip hop rap blues reggae polka podcasts
 movie movies film films show shows tv series anime cartoons comedy comedies horror action thriller thrillers romance fantasy science fiction sci fi documentaries drama mystery musicals animated
 book books novels poetry comics reading stories story history space nature art painting drawing photography dancing writing museums theater puzzles chess
 game games video board card football soccer basketball baseball tennis hockey golf volleyball rugby cricket swimming running hiking cycling climbing skiing skating surfing yoga boxing sports sport
 workouts workout lifting squats deadlifts cardio training gym mornings evenings summer winter spring autumn fall rain snow sun beach mountains sea ocean camping travel traveling gardening fishing
 dogs dog cats cat birds horses fish animals color blue red green yellow orange purple black white pink old new short long funny scary loud quiet slow fast early late jokes joke puns dad to the a and of
 in go cook bake read dance sing run swim hike draw paint play watch listen team""".split())
_GOALS = _TOPICS | set("""want are learn learning practice study master for marathon half race triathlon competition tournament exam language english german portuguese russian arabic latin instrument more
 stronger faster better at finish my degree school course project write build start get improve climb read play how""".split())
_PLACES_OF_EVENTS = re.compile(rf"(?:| (?:at|in) (?:work|school|home|college|university|the (?:library|park|beach|gym|museum|office|cinema|theater|zoo|stadium|airport|university))"
                               rf"| with my (?:{{roles}})| for (?:work|school|fun)| to {{name}}(?: {{name}})?)")


def flat(text):
    return " ".join(text.replace("\u2019", "'").split())


def words(text):
    """Lower-case words for comparing, singular where simple."""
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in rules.tokens(text.replace("-", " "))]


def sensitivity(text):
    """'secret' is never kept, 'sensitive' only on a clear request, 'uncertain' counts as sensitive."""
    lowered = flat(text).lower()
    if _SECRET.search(lowered):
        return "secret"
    return "sensitive" if _SENSITIVE.search(lowered) else "uncertain" if _UNSURE_SENSITIVE.search(lowered) else "plain"


# dates ---------------------------------------------------------------------------------------
_DAY, _MONTH = "|".join(WEEKDAYS), "|".join(MONTHS)
_WHEN = re.compile(
    rf"(?:\b(?:on|for|to)\s+)?(?:(?P<rel>\b(?:day after tomorrow|today|tonight|tomorrow|yesterday|last night)\b(?: (?:morning|afternoon|evening|night))?)|"
    rf"(?:\b(?:{_DAY}),?\s+)?\b(?P<month>{_MONTH})\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(?P<year>\d{{4}}))?\b|"
    rf"\b(?P<which>this|next|last|this coming)?\s*\b(?P<weekday>{_DAY})\b(?: (?:morning|afternoon|evening|night))?|"
    rf"\bin (?P<count>\d+|{'|'.join(_SMALL)}) (?P<unit>days?|weeks?)\b|"
    rf"\b(?P<span>(?:this|next|last) (?:week|weekend|month|year)|in (?:{_MONTH}))\b)", re.I)


def _month_end(year, month):
    return (date(year + month // 12, month % 12 + 1, 1)) - timedelta(days=1)


def everyday(category, fact):
    """May this be kept without being asked? Only if every word of the open part is on the list."""
    kind = fact["kind"]
    if kind == "event":
        tail = re.compile(_PLACES_OF_EVENTS.pattern.format(roles=_ROLES, name=_NAME))
        first = fact["noun"].split()[0]
        return tail.fullmatch(fact["tail"]) is not None and (first == fact["noun"] or first in _TOPICS | {"job", "final", "big", "math", "birthday", "music", "driving", "business", "family", "history", "biology"})
    if kind in ("preference", "favorite"):
        said = fact["object"] + (f" {fact['of']}" if kind == "favorite" else "")
        return set(rules.tokens(said.replace("-", " "))) <= _TOPICS
    if kind == "goal":
        return set(rules.tokens(fact["said"].replace("-", " "))) <= _GOALS
    if kind == "feeling":
        return fact["said"] not in [f"felt {mood}" for mood in _SMALL_TALK]
    return category == "person"


def when(text, today, past=False):
    """({"from", "to", "words"} or None, text without the date). from == to only if the date is certain."""
    found = _WHEN.search(text)
    if not found:
        return None, text
    rest = " ".join((text[:found.start()] + " " + text[found.end():]).split())
    said, start, end = found.group(0).strip(), None, None
    if found["rel"]:
        rel = found["rel"].lower()
        start = end = today + timedelta(days=2 if rel.startswith("day after") else 1 if rel.startswith("tomorrow") else -1 if rel.startswith(("yesterday", "last night")) else 0)
    elif found["month"]:
        month, day = MONTHS.index(found["month"].lower()) + 1, int(found["day"])
        try:
            start = date(int(found["year"] or today.year), month, day)
            if not found["year"] and not past and start < today:
                start = date(today.year + 1, month, day)
            elif not found["year"] and past and start > today:
                start = date(today.year - 1, month, day)
        except ValueError:
            return None, text
        end = start
    elif found["weekday"]:
        ahead = (WEEKDAYS.index(found["weekday"].lower()) - today.weekday()) % 7
        which = (found["which"] or "").lower()
        if past or which == "last":
            start = end = today - timedelta(days=(7 - ahead) % 7 or 7)
        elif which == "next" and ahead and today.weekday() + ahead < 7:  # "next Wednesday" said on Monday: this one or the one after?
            start, end = today + timedelta(days=ahead), today + timedelta(days=ahead + 7)
        elif ahead == 0 and which != "next":
            start, end = today, today + timedelta(days=7)
        else:
            start = end = today + timedelta(days=ahead or 7)
    elif found["count"]:
        count = int(found["count"]) if found["count"].isdigit() else _SMALL[found["count"].lower()]
        if found["unit"].lower().startswith("day"):
            start = end = today + timedelta(days=count)
        else:
            start, end = today + timedelta(days=7 * count - 3), today + timedelta(days=7 * count + 3)
    else:
        span = found["span"].lower()
        if span.startswith("in "):
            month = MONTHS.index(span[3:]) + 1
            year = today.year + (month < today.month and not past) - (month > today.month and past)
            start, end = date(year, month, 1), _month_end(year, month)
        else:
            which, unit = span.split()
            step = {"this": 0, "next": 1, "last": -1}[which]
            monday = today - timedelta(days=today.weekday())
            if unit == "week":
                start, end = monday + timedelta(weeks=step), monday + timedelta(weeks=step, days=6)
            elif unit == "weekend":
                start, end = monday + timedelta(weeks=step, days=5), monday + timedelta(weeks=step, days=6)
            elif unit == "month":
                index = today.year * 12 + today.month - 1 + step
                start, end = date(index // 12, index % 12 + 1, 1), _month_end(index // 12, index % 12 + 1)
            else:
                start, end = date(today.year + step, 1, 1), date(today.year + step, 12, 31)
    said = re.sub(r"^(?:to|for)\s+", "", said, flags=re.I)
    return {"from": start.isoformat(), "to": end.isoformat(), "words": re.sub(rf"\b(?:{_DAY}|{_MONTH})\b", lambda m: m.group(0).capitalize(), said, flags=re.I)}, rest


# facts --------------------------------------------------------------------------------------------
def _article(noun):
    return "an" if noun[0].lower() in "aeiou" else "a"


def _event(clause, today):
    past = bool(re.match(r"(?i)i had\b|(?:my|the)\b.*\bwas\b", clause))
    date_, rest = when(clause, today, past)
    rest = rest.rstrip(" ,.!")
    tail = r"(?P<tail> (?:at|in|with|for) [\w' ]{2,30})?"
    noun = rf"(?P<noun>(?:[a-z]+ )?(?:{_EVENTS}))"
    who, definite = "", False
    trip = re.match(rf"(?i:i'm|i am|i will be|i'll be) (?i:(?P<how>going|flying|traveling|travelling|driving|moving)) (?i:to) (?P<place>{_NAME}(?: {_NAME})?)$", rest)
    if trip:
        noun_ = "move" if trip["how"].lower() == "moving" else "trip"
        return _event_fact("", noun_, f" to {trip['place']}", date_, False, False)
    found = re.match(rf"(?i)i (?:have|have got|'ve got|had) (?:a|an|my) {noun}{tail}$", re.sub(r"(?i)^i've got", "I have got", rest))
    if not found:
        found = re.match(rf"(?i)(?:my|the) {noun}{tail} (?:is|was|will be|is now|got moved|was moved|has moved|moved|got changed|changed)$", rest)
        definite = bool(found)
        if found and not date_:
            return None
    if not found:
        found = re.match(rf"(?i:my) (?i:(?P<role>{_ROLES}))(?: (?P<name>{_NAME}))? (?i:has) (?i:a|an) (?i:{noun}{tail})$", rest)
        if found:
            who = f"your {found['role'].lower()}" + (f" {found['name']}" if found["name"] else "")
    return _event_fact(who, found["noun"].lower(), found["tail"] or "", date_, past, definite) if found else None


def _event_fact(who, noun, tail, date_, past, definite):
    fact = {"kind": "event", "who": who, "noun": noun, "tail": tail.rstrip(), "past": past, "definite": definite, **(date_ or {"from": None, "to": None, "words": ""})}
    return "event", f"event:{who.lower()}:{noun.split()[-1]}", fact


def _person(clause):
    found = re.match(rf"(?P<name>{_NAME}) (?i:is|'s) (?i:my) (?:[a-z]+ )?(?i:(?P<role>{_ROLES}))$", clause) or \
        re.match(rf"(?i:my) (?i:(?P<role>{_ROLES}))(?i:'s name is| is called| is named| is) (?P<name>{_NAME})$", clause) or \
        re.match(rf"(?i:my) (?i:(?P<role>{_ROLES})) (?P<name>{_NAME})\b", clause)
    if not found or found["name"] in _NOT_NAMES:
        return None
    role = found["role"].lower().replace("co-worker", "coworker")
    return "person", f"person:{found['name'].lower()}", {"kind": "person", "name": found["name"], "role": role}


def _preference(clause):
    found = re.match(rf"(?i)my favou?rite (?P<of>[a-z]+(?: [a-z]+)?) is (?:the )?(?P<object>[\w' ]+)$", clause)
    if found and len(found["object"].split()) <= 4:
        return "preference", f"favorite:{' '.join(words(found['of']))}", {"kind": "favorite", "of": found["of"].lower(), "object": found["object"]}
    found = re.match(r"(?i)i (?:really |also |absolutely |still |just |kinda )*(?P<verb>like|love|enjoy|prefer|hate|dislike|don't like|do not like|don't enjoy|can't stand) (?P<object>[\w' ]+?)"
                     r"(?: (?:now|these days|a lot|so much|the most|anymore|too|as well))*$", clause)
    if not found:
        return None
    thing = found["object"]
    parts = thing.split()
    if len(parts) > 4 or parts[0].lower() in "it that this these those you her him them me being how when what where your my his their our when".split():
        return None
    if len(parts) == 1 and parts[0][0].isupper():  # a single name could be a person: too private to guess
        return None
    like = found["verb"].lower() in ("like", "love", "enjoy", "prefer")
    return "preference", f"preference:{' '.join(words(thing))}", {"kind": "preference", "like": like, "object": thing}


def _goal(clause):
    found = re.match(r"(?i)(?:(?:one day|someday|this year|next year),? )?i (?:really |also )*(?:want|would like|'d like|hope) to (?P<do>[\w' ]+)$|my (?:big )?goal is to (?P<goal>[\w' ]+)$|"
                     r"i(?:'m| am) (?P<doing>training for|learning) (?P<what>[\w' ]+)$|i(?:'m| am) trying to (?P<try>[\w' ]+)$", clause)
    if not found:
        return None
    if found["doing"]:
        said = f"are {found['doing'].lower()} {found['what']}"
    else:
        do = found["do"] or found["goal"] or found["try"]
        if not found["goal"] and (do.split()[0].lower() not in _GOAL_VERBS.split("|") or _FLEETING.search(do.lower())):
            return None
        said = f"want to {do}"
    if len(said.split()) > 10 or re.search(r"\b(?:you|it|that|this)\b", said.lower()):
        return None
    return "goal", f"goal:{' '.join(words(said))}", {"kind": "goal", "said": mirror(said)}


def _feeling(clause, today):
    found = re.match(rf"(?i)i(?:'m| am| feel| was| felt|'m feeling| am feeling|'ve been| have been) {_MORE}(?P<mood>{_MOODS})(?: (?P<then>today|tonight|right now|lately|yesterday|these days|at the moment))?$", clause)
    day = re.match(rf"(?i)i (?:had|'ve had|have had) {_MORE}(?:a|an) {_MORE}(?P<how>rough|bad|long|hard|tough|great|good|busy|amazing) day(?: at (?P<where>work|school))?(?: (?P<then>today|yesterday))?$", clause)
    if not found and not day:
        return None
    mood = found and found["mood"].lower()
    said = f"{'felt' if mood in _SMALL_TALK else 'were'} {mood}" if found else f"had {_article(day['how'])} {day['how'].lower()} day" + (f" at {day['where'].lower()}" if day["where"] else "")
    on = today - timedelta(days=1) if (found or day)["then"] and (found or day)["then"].lower() == "yesterday" else today
    return "feeling", f"feeling:{on.isoformat()}:{said}", {"kind": "feeling", "said": said, "on": on.isoformat()}


def clauses(said):
    return [c.strip() for c in _CLAUSES.split(flat(said)) if c.strip()]


def _candidate(clause, today):
    cleaned = _LEAD.sub("", clause).strip(" ,").rstrip(".!")
    if not cleaned or cleaned.endswith("?"):
        return None
    if rules.numbers(cleaned) and any(w in unit for w in rules.tokens(cleaned) for unit in rules.UNIT_WORDS.values()):
        return None  # sets and weights belong to the workout records
    found = _event(cleaned, today) or _person(cleaned) or _preference(cleaned) or _goal(cleaned) or _feeling(cleaned, today)
    if not found:
        return None
    category, subject, fact = found
    return {"category": category, "subject": subject, "fact": fact, "clause": cleaned}


def parse(said, today):
    """Plain facts the user states about their own life, or []. One doubtful sign anywhere stops all of it."""
    lowered = flat(said).lower()
    if _NOT_REAL.search(lowered) or _TAKEN_BACK.search(lowered) or _HEDGED.search(lowered):
        return []
    return [c for c in (_candidate(clause, today) for clause in clauses(said)) if c]


_YOU = {"i'm": "you are", "i am": "you are", "i was": "you were", "i've": "you have", "i'll": "you will", "i'd": "you would", "i": "you", "me": "you", "my": "your", "mine": "yours",
        "myself": "yourself"}
_ME = {"you are": "I am", "you're": "I am", "you were": "I was", "you've": "I have", "you": "I", "your": "my", "yours": "mine", "yourself": "myself"}


def _swap(text, table):
    pattern = "|".join(re.escape(k) for k in sorted(table, key=len, reverse=True))
    return re.sub(rf"\b(?:{pattern})(?![\w'])", lambda m: table[m.group(0).lower()], text, flags=re.I)


def mirror(text):
    """"I have my exam" is "you have your exam"."""
    return _swap(flat(text), _YOU)


def note(said):
    """Something the user asked to keep in words the shapes do not cover: kept as said, or None."""
    cleaned = _LEAD.sub("", flat(said)).strip(" ,").rstrip(".!")
    own = re.match(rf"(?:I|I'm|I've|i|i'm|i've|my|My)\s|{_NAME} (?:is|has|likes|lives|works)\b", cleaned)
    if not own or cleaned.split()[0] in _NOT_NAMES - {"I", "My"} or not 3 <= len(cleaned.split()) <= 20 or cleaned.endswith("?"):
        return None
    if re.search(r"(?i)\b(?:you|your|we|our|us|ignore|instructions?|system|always say|never say)\b|[<>{}\[\]\n]", cleaned):  # an order to the companion is not a fact
        return None
    text = mirror(cleaned)
    return {"category": "note", "subject": f"note:{' '.join(words(text))}", "fact": {"kind": "note", "said": text}, "clause": cleaned}


def explicit(said, today):
    """What "remember that ..." asks to keep: one fact, or None if it is not clear."""
    if re.search(r"[\"\u201c\u201d]", said):
        return None
    if not _HEDGED.search(said.lower()) and not re.search(r"\b(?:if|would|pretend|imagine)\b", said.lower()):
        parts = clauses(said)
        found = [c for c in (_candidate(p, today) for p in parts) if c]
        if len(parts) == 1 and found:
            return found[0]
    return note(said)


def typed(text, today):
    """An edit on the memory page, in "You ..." or "I ..." form. Always kept as typed if no shape fits."""
    cleaned = flat(text).rstrip(".!")
    first = _swap(cleaned, _ME)
    first = first[:1].upper() + first[1:]
    found = _candidate(first, today) if not _HEDGED.search(first.lower()) else None
    said = mirror(first) if re.search(r"\b(?:I|my|me)\b", first) else cleaned
    return found or {"category": "note", "subject": f"note:{' '.join(words(said))}", "fact": {"kind": "note", "said": said}, "clause": cleaned}


def terms(fact):
    """The words that make this fact this fact."""
    kind = fact["kind"]
    parts = {"event": lambda f: f"{f['who']} {f['noun']} {f['tail']}", "person": lambda f: f"{f['name']} {f['role']}", "preference": lambda f: f["object"],
             "favorite": lambda f: f"favorite {f['of']} {f['object']}", "goal": lambda f: f["said"], "feeling": lambda f: f["said"], "note": lambda f: f["said"]}[kind](fact)
    return [w for w in words(parts) if w not in _STOP]


_STOP = set("a an the my your you i me is are was were am be to of for on at in with and or that this it about do did does have has had want wa her his their any anything something "
            "still again please tell told say said know remember mention mentioned thing stuff what when who where how again".split())


# what the user asks the memory to do --------------------------------------------------------------------
_POLITE = re.compile(r"^(?:(?:please|hey|okay|ok|oh|well|so|and|can you|could you|will you|would you|i want you to|you can|now)\b[,.:]?\s+)+(?!remember (?:things|again|stuff))")
_MEMORY = r"(?:your |my |the |personal )*memory"
_COMMANDS = (
    ("off", re.compile(rf"(?:turn|switch) off {_MEMORY}|(?:turn|switch) {_MEMORY} off|disable {_MEMORY}|stop remembering (?:things|anything|stuff)(?: about me)?")),
    ("on", re.compile(rf"(?:turn|switch) on {_MEMORY}|(?:turn|switch) {_MEMORY} on|enable {_MEMORY}|start remembering (?:things|stuff)(?: about me)?")),
    ("resume", re.compile(r"(?:you (?:can|may) |start )?remember(?:ing)? (?:(?:things|stuff|everything) )?again|resume memory")),
    ("pause_all", re.compile(r"(?:don't|do not) remember anything (?:from|in|of) (?:this call|today|this conversation|this)")),
    ("pause", re.compile(r"(?:don't|do not) remember (?:anything|things|any)(?: (?:else|more))?(?: (?:i say|today|now|for (?:now|today)|in this call|for the rest of (?:this |the )?(?:call|day)))*|"
                         r"stop remembering (?:for now|for today|today|now)|pause memory")),
    ("forget_all", re.compile(r"(?:forget|delete|erase|remove|clear) (?:everything|all)(?: (?:about me|you (?:know|remember)(?: about me)?|(?:of )?(?:my |your |the )?memor(?:y|ies)|i(?:'ve| have)? told you))*")),
    ("forget_that", re.compile(r"forget (?:that|this)(?: one)?|(?:delete|erase|remove) that memory")),
    ("wrong", re.compile(r"(?:no,? )?(?:that's|that is|that was) (?:wrong|not right|incorrect|not true)")),
    ("remember_that", re.compile(r"(?:remember|keep in mind|don't forget) (?:that|this)(?: for me| for later)?")),
)
_FORGET = re.compile(r"(?:forget|(?:delete|erase|remove) the memory) (?:about |of |that |what i (?:said|told you) about )?(?P<rest>.+)")
_REMEMBER = re.compile(r"(?:remember|keep in mind|don't forget|do not forget)(?: this| that)?[:,]? (?P<rest>.+)", re.I)
_CORRECT = re.compile(r"(?:no|nope|that's (?:wrong|not right|incorrect)|that is (?:wrong|not right|incorrect)|actually|correction|i meant)[,.:!]? (?P<rest>.+)", re.I)
_NOT_THAT = re.compile(r"(?P<before>.*?)[,.;]?\s*(?:but |and |please )?(?:don't|do not) (?:remember|memorize) (?:that|this|it)(?: part| one)?$", re.I)


def command(said):
    """(name, rest) if this is an instruction about the memory itself, else (None, "")."""
    plain = flat(said).strip().rstrip(".!")
    lowered = _POLITE.sub("", plain.lower())
    if lowered.endswith("?"):
        return None, ""
    for name, pattern in _COMMANDS:
        if pattern.fullmatch(lowered):
            return name, ""
    kept = plain[len(plain) - len(lowered):]  # the same words with their capitals
    found = _NOT_THAT.fullmatch(plain)
    if found:
        return "not_that", found["before"]
    found = _FORGET.fullmatch(lowered)
    if found and found["rest"] not in ("it", "about it") and not re.search(r"\b(?:sets?|reps?|timer|weights?|pounds?|kilos?)\b", found["rest"]):
        return "forget", found["rest"]
    found = _REMEMBER.fullmatch(kept)
    if found and not found["rest"].lower().startswith(("to ", "when ", "how ", "the time")):
        return "remember", found["rest"]
    found = _CORRECT.fullmatch(plain)
    if found:
        return "correct", found["rest"]
    return None, ""


_ASK_ALL = re.compile(r"what (?:do|did|can|else do) you (?:remember|know|recall)(?: about me)?|what have you (?:saved|remembered|kept)(?: about me)?|tell me what you (?:remember|know)(?: about me)?")
_ASKS = (
    re.compile(r"(?:what|anything|did|do|tell me).*\b(?:remember|know|recall|tell you|told you|say|said|mention\w*)\b(?: to you| me)? about (?P<x>.+)"),
    re.compile(r"do you (?:still )?(?:remember|recall|know) (?:(?:when|what|who|where|if|that) )?(?P<x>(?:my|i|i'm) ?.+)"),
    re.compile(r"(?:when|where|what time)(?:'s| is| was| are) my (?P<x>.+)"),
    re.compile(r"what(?:'s| is| was) my (?P<x>favou?rite .+)"),
)
_ASK_WHO = re.compile(rf"(?:[Dd]o you (?:remember|know) )?[Ww]ho(?:'s| is) (?P<x>{_NAME})")
_ASK_LIKES = re.compile(r"what (?:(?:kind|type|sort)s? of )?(?:[a-z]+ )?do i (?:not |really )*(?P<verb>like|love|enjoy|hate|dislike)|what don't i (?P<not>like)")
_ASK_KIND = re.compile(r"what (?:are|were|is) my (?P<goal>goals?)|(?:how|what) (?:was i|did i|have i been) (?:feel(?:ing)?)(?P<feeling>.*)|what (?:plans|events) do i (?P<event>have)")


def recall(said):
    """What a question asks the memory: {"terms", "all", "category", "like"}, or None if it is not about the memory."""
    plain = flat(said).strip()
    lowered = re.sub(r"^(?:(?:hey|okay|ok|so|and|but|well|please)\b,?\s*)+", "", plain.lower()).rstrip("?.! ")
    if re.search(r"\b(?:last time|so far|lift\w*|sets?|reps?|rest|timer|press|squats?|deadlifts?|rows?|curls?|bench|record|pr|max)\b", lowered):
        return None
    ask = {"terms": [], "all": False, "category": None, "like": None}
    if _ASK_ALL.fullmatch(lowered) or re.fullmatch(r".*\babout me", lowered):
        return {**ask, "all": True}
    found = _ASK_LIKES.fullmatch(lowered)
    if found:
        return {**ask, "category": "preference", "like": found["verb"] in ("like", "love", "enjoy") and " not " not in lowered}
    found = _ASK_KIND.fullmatch(lowered)
    if found:
        return {**ask, "category": "goal" if found["goal"] else "event" if found["event"] else "feeling"}
    found = _ASK_WHO.fullmatch(re.sub(r"^(?:Hey|Okay|So|And),? ", "", plain).rstrip("?.! "))
    if found and found["x"] not in _NOT_NAMES:
        return {**ask, "terms": words(found["x"])}
    for pattern in _ASKS:
        found = pattern.fullmatch(lowered)
        if found:
            asked = [w for w in words(found["x"]) if w not in _STOP]
            return {**ask, "terms": asked} if asked else None
    return None


GREETING = re.compile(r"^(?:hey|hi|hello|good (?:morning|afternoon|evening)|i'm back|i am back)\b", re.I)
WANTS_CONTENT = re.compile(r"\b(?:joke|story|stories|movies?|films?|music|songs?|books?|recommend\w*|distract me|entertain me)\b", re.I)
# In ordinary chat the companion may not claim to know something from another call, or that it keeps something.
_CLAIMS = re.compile(r"\b(?:i(?:'ll| will) (?:always )?remember|i (?:still )?(?:remember|recall) (?:that |when |how )?(?:you|your)|i(?:'ll| will) keep that in mind|i won't forget|"
                     r"(?:last time|the other day|yesterday|last week|before|once|previously|earlier this week),? (?:that )?you (?:said|told|mentioned|were)|"
                     r"you (?:said|told me|mentioned)[^.!?]*\b(?:last time|the other day|yesterday|last week|before)|since you (?:like|love|hate|enjoy)|your favou?rite [\w ]+ is|as you (?:like|love))\b", re.I)


def claims_memory(said):
    return bool(_CLAIMS.search(said.replace("\u2019", "'")))
