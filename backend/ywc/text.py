"""English keyword rules over finalized text. Tested on fictional fixtures only.

Ported from the experiments (factcheck.py, verify.py, textcall.py).
"""
import re

_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
UNIT_WORDS = {"lb": {"pound", "pounds", "lb", "lbs"}, "kg": {"kg", "kgs", "kilo", "kilos", "kilogram", "kilograms"}}
_SAME = {"pounds": "lb", "pound": "lb", "lbs": "lb", "kilograms": "kg", "kilogram": "kg", "kilos": "kg", "kilo": "kg",
         "kgs": "kg", "reps": "rep", "sets": "set", "alright": "okay", "ok": "okay", "rose": "rows"}
# A symbol is a spoken word and must not vanish: "9 dollars" once passed as "9".
_SYMBOLS = (("$", " dollars "), ("\u20ac", " euros "), ("\u00a3", " sterling "), ("%", " percent "))
_CLAIMS = re.compile(r"\b(record|records|saved|logged|recorded|updated|noted|locked in|pr|got (?:it|that) down)\b")
_WORKOUT = re.compile(r"\b(pounds?|lbs?|kgs?|kilo\w*|sets?|reps?|(?<!to )lift|lifted|press\w*|squats?|deadlifts?|rows?|curls?|bench|record\w*|"
                      r"saved?|log\w*|per side|per hand|in total|last time|correct\w*|actually|weight|timer|remind\w*|pr|"
                      r"my (?:max|heaviest|personal best|pb|best lift)|how (?:heavy|strong) (?:did|was|am|have)|how did i do|(?:did|have) i (?:done? better|improve\w*)|"
                      r"am i (?:getting|any) stronger|how (?:did|was|is) my (?:last )?(?:training|workout|session))\b")
QUIET_ON = re.compile(r"\b(stay quiet|be quiet)\b")
QUIET_OFF = re.compile(r"\b(you can (talk|speak)|i am back|i'm back|talk now)\b")
# "I may have done eight" is an unsure report, which is saved and read back; "I might try" is a plan.
INTENTION = re.compile(r"\b(might(?! have)|may(?! have)|going to|going up|gonna|will try|want to|plan to|next set)\b|could not|couldn't|\bfailed\b")
# The kind of day, only as the user states it. It changes tone, never records.
EFFORT = (("pr", re.compile(r"\b(going for (a |my )?(pr|record|max)|pr day|max(ing)? out)\b")),
          ("light", re.compile(r"\b(light (day|one|workout)|easy (day|one)|deload|taking it easy|low intensity)\b")),
          ("normal", re.compile(r"\b(normal|regular) (day|workout)\b")))
_NEGATED = re.compile(r"\bnot\b|n't\b")
BASIS = (("per_hand", re.compile(r"\b(per|each|a|one) (side|hand|arm)\b|\beach\b")),
         ("total", re.compile(r"\b(total|altogether|combined|on the stack)\b")))


_YES = re.compile(r"^(yes|yeah|yep|yup|sure|ok|okay|please|do it|save|keep|go ahead)\b")
_NO = re.compile(r"^(no|nope|nah|don't|do not|skip|forget)\b")


def answer(said):
    """A short yes or no to a question the app asked, or None. Anything with numbers is a new report."""
    lowered = said.lower().strip(" .!")
    if len(tokens(lowered)) > 5 or numbers(lowered) or lowered.endswith("?"):
        return None
    return "no" if _NO.search(lowered) else "yes" if _YES.search(lowered) else None


# What the user asks the app to do ------------------------------------------------
_LEAD = (r"(?:^|[,.;:!?]\s*|\b(?:please|and|then|so|just|now|also|ahead and|can you|could you|will you|would you|you can|want you to|"
         r"want to|wanna|like to|let's|hey|okay|ok|yeah|yes)\s+)")
_THING = (r"(?:(?:that|this|it|those|these|them|both|all|everything)\b|"
          r"(?:the|my)\b(?:\s+[\w']+){0,5}?\s+(?:sets?|press|squats?|deadlifts?|rows?|curls?|bench|one)\b)")
_SAVE = re.compile(_LEAD + r"(?:(?:save|log|record|store|write down|put down)\s+" + _THING +
                   r"|(?:write|put)\s+(?:that|this|it|them)(?:\s+(?:one|set))?\s+down\b"
                   r"|keep\s+(?:that|this|it)(?:\s+(?:one|set))?(?:\s+please)?\s*(?:$|[.,!?]))")
_SAVE_NUMBERS = re.compile(r"^(?:(?:please|okay|hey|can you|could you) )*(?:save|log|record) .*\b\d")
# "... for 10 reps log it": speech recognition writes no comma, so the end of the set itself has to do.
# The owner's iPhone wrote "luggage", "login", "lock it" and "log" for "log it", and "wraps" and "breaths" for "reps" (2026-12-31).
# These count only right after a set or as the whole sentence.
_LOG_SOUNDS = r"(?:luggage|lugged|log ?(?:in|get|eat|at|kit)|logic|logit|lodge it|look it|lug it|lock (?:it|that|in)|lock|locket|logged|log)"
_SAVE_AFTER_SET = re.compile(r"(?:\d|\b(?:reps?|wraps?|wrapped|raps?|rapped|breaths?|pounds?|lbs?|kgs?|kilos?|kilograms?|hand|side|arm|each|total))\s+(?:" + _LOG_SOUNDS + r"|(?:save|log|record|store|write down|put down|keep)\s+"
                             r"(?:that|this|it)(?:\s+(?:one|set))?)(?=\s*(?:$|[.,!?]|\b(?:please|and|then|for me|now|thanks)\b))")
_SAVE_TAIL = re.compile(r"\b(?:and )?(?:please )?(?:" + _LOG_SOUNDS + r"|(?:save|log|record|store|keep) (?:that|this|it)(?: (?:one|set))?)(?: (?:please|for me|for my|formy|now|thanks))*$")
_LOG_IT_ALONE = re.compile(r"(?:(?:please|okay|ok|yes|yeah|just|can you) )*" + _LOG_SOUNDS + r"(?: (?:please|for me|for my|formy|now))*")
_NOT_NOW = re.compile(r"\b(?:don't|do not|never|not|won't|no need to)\b[^.!?]{0,20}\b(?:save|log|record|store|write|put|keep)\b|"
                      r"\b(?:if|when|once|until|unless)\b|\bfor (?:later|tomorrow|next)\b")
_ASKS_SAVED = re.compile(r"\b(?:did|have|has|is|was|were|are)\b[^.!?]*\b(?:save|saved|log|logged|recorded)\b")
_ASK = re.compile(r"^(?:(?:hey|okay|ok|and|but|so|now|also|please|by the way)\b,?\s*)*(?:what|how|why|when|where|who|which|tell|give me|show me|remind|start|"
                  r"hype|cheer|encourage|motivate|distract|talk to me|can you|could you|would you|will you|do you|did (?:i|you)|have i|am i|"
                  r"is (?:that|it|this)|was (?:that|it))\b")
_JOIN = re.compile(r",?\s+(?:and|but|so|then|also)\s+(?=(?:what|how|why|when|who|tell|give|show|remind|start|hype|cheer|can|could|do|did|am)\b)")
_DATA = re.compile(r"\b(?:last time|previous(?:ly)?|before today|so far|my (?:record|pr|best|heaviest|max)|personal (?:best|record)|did i|have i|"
                   r"what (?:did|have) i|how (?:much|many|heavy|long)|history|rest (?:left|remaining)|(?:a|any) (?:new )?(?:record|pr))\b")


# "Save that set", "log this last one", but not "save that money".
_SAVES_WHAT = re.compile(r"\b(?:save|log|record|store|keep) (?:that|this|these|those) (?P<what>[a-z0-9']+)")
_OF_A_SET = re.compile(r"sets?|ones?|please|for|as|and|then|now|too|also|thanks|thank|down|right|instead|last|latest|first|second|third|fourth|fifth|weight|workout|exercise|\d.*|"
                       r"dumbbells?|barbells?|cables?|machine|incline|decline|flat|seated|standing|leg|hip|lat|lateral|front|back|overhead|shoulder|chest|calf|hammer|lunges?|dips?|raises?|pull\w*|chin\w*|fly|flies|extensions?|thrusts?|shrugs?")
_BARE_SAVE = re.compile(r"(?:(?:save|log|record|keep|store) (?:that|it|this)(?: set| one)?|log|lock it)\?")


def save_request(said):
    """An explicit request to save now. "Did you save it?", "log it?" and "don't save it" are not."""
    lowered = said.lower().strip()
    if _NOT_NOW.search(lowered) or _BARE_SAVE.fullmatch(lowered):
        return False
    what = _SAVES_WHAT.search(" ".join(tokens(lowered)))
    if what and not _OF_A_SET.fullmatch(what["what"]) and not _WORKOUT.search(what["what"]):
        return False
    said_plainly = " ".join(tokens(lowered))
    return bool(_SAVE.search(lowered) or _SAVE_NUMBERS.search(said_plainly) or _LOG_IT_ALONE.fullmatch(said_plainly) or numbers_of_a_set(lowered) and _SAVE_AFTER_SET.search(said_plainly))


def without_save(line):
    """"8 rep log it for me" without its last words. The line is lower case and has no punctuation."""
    return _SAVE_TAIL.sub("", line).strip()


def save_alias(said):
    """Only a misheard "log it", such as "login". It means that when there is a set to save, and nothing otherwise."""
    return bool(_LOG_IT_ALONE.fullmatch(" ".join(tokens(said))))


_ABANDON = re.compile(r"(?:(?:no|oh|okay|actually|sorry),? )*(?:never ?mind|forget (?:it|that|that set)|cancel (?:it|that|that set)|scratch that|drop (?:it|that)|skip (?:it|that))(?: please)?")


def abandons(said):
    """Drops an unfinished or unsaved set. Never a saved one."""
    return bool(_ABANDON.fullmatch(_plain(said).lower()))


_CONFIRMS = re.compile(r"(?:oh |um |uh )?(?:yes|yeah|yep|yup|yea|correct|exactly|right|sure|okay|ok|that's right|that is right|i did|it was|please|go ahead|do it)(?:[ ,]+(?:yes|yeah|please|correct|exactly|right|sure|i did|it was|it is|that's right|that is right|"
                       r"that's it|that is it|that one|thanks|do it|go ahead|change it|i do|i mean that))*")


def confirms(said):
    """A yes and nothing else. "Okay, so my dog..." and "save it" are no answer to a question about a number or a saved set."""
    return bool(_CONFIRMS.fullmatch(_plain(said).lower().strip(" .!,"))) and not said.strip().endswith("?")


def asks_if_saved(said):
    lowered = said.lower().strip()
    return bool(_ASKS_SAVED.search(lowered) or _BARE_SAVE.fullmatch(lowered)) and len(tokens(lowered)) <= 8 and not numbers_of_a_set(lowered)


def numbers_of_a_set(said):
    """Numbers other than a lone "one", which is usually "that one"."""
    return [n for n in numbers(said) if n != 1]


def saves_earlier_set(said):
    """A save request about something already said, not a new report in the same breath."""
    if not save_request(said) or numbers_of_a_set(said):
        return False
    rest = re.sub(r"\b(?:that|which|set|one) i(?:'ve| have)? (?:just )?(?:did|finished|got|done)\b", "", said.lower())
    return not re.search(r"\b(?:same|another|again)\b", rest) and not COMPLETED.search(rest) and not INTENTION.search(rest)


def wants_reply(said):
    """Besides reporting or saving a set, does this ask something or tell something?"""
    for clause in re.split(r"(?<=[.!?;])\s+", _JOIN.sub(". ", said.lower().strip())):
        clause = clause.strip(" ,")
        if not clause or save_request(clause):
            continue
        if clause.endswith("?") or _ASK.search(clause):
            return True
        if len(tokens(clause)) >= 5 and not about_training(clause) and not numbers(clause):
            return True
    return False


def asks_heaviest(said):
    return bool(re.search(r"\b(?:heaviest|max|record|pr|pb|personal best|best)\b", said.lower()))


def asks_data(said):
    """Is the question about records, history or the timer, so that only app data may answer it?"""
    return bool(_DATA.search(said.lower())) and (wants_reply(said) or said.strip().endswith("?"))


# What counts as the user's own completed set ----------------------------------------
_PEOPLE = r"(?:friend|buddy|brother|sister|dad|father|mom|mother|wife|husband|partner|girlfriend|boyfriend|roommate|coworker|cousin|son|daughter|coach|trainer|guy|girl|man|woman|kid)"
_VERBS = r"(?:did|does|finished|lifted|lifts|hit|hits|got|gets|benched|benches|squatted|pressed|presses|repped|can|could)"
_NOT_MINE = re.compile(
    rf"\b{_PEOPLE}(?:\s+(?!i\b)[\w']+){{0,3}}?\s+{_VERBS}\b|\b(?:he|she|they|someone|somebody|everyone)\s+(?:just\s+)?{_VERBS}\b|"
    r"\b(?:if|imagine|pretend|suppose|would have|could have|should have|wish|hypothetical\w*|for example|kidding|joking|joke|dream\w*|movie|used to)\b|"
    r"\b(?:yesterday|last (?:week|month|year|time|night|session)|(?:days?|weeks?|months?|years?) ago|back in|in (?:college|high school)|tomorrow|next time)\b|"
    r"[\"\u201c\u201d]")
_CLAUSE = re.compile(r"(?<=[.!?;])\s+|,?\s+(?:and|but|then|so)\s+(?=(?:i|i'm|i'll|next|now|my|he|she|they)\b)", re.I)
_UNSURE = re.compile(r"\b(?:may have|might have|maybe|i think|i guess|probably|possibly|not sure|unsure|roughly|or so|something like|"
                     r"(?:don't|do not|can't) (?:know|remember)|(?:about|around|like) \d)")
# "8 reps, save it and tell me a joke": the request is not part of the set. Not "and did": that may still be someone else's.
_THEN_ASKS = re.compile(r",?\s+(?:and|but|so|then|also)\s+(?:then\s+)?(?=(?:what|how|why|tell me|give me|show me|remind me|start|hype me|cheer me|distract me)\b)", re.I)
# Clear enough to save a record nobody asked to save.
_DONE = re.compile(r"\b(finished|completed|did|done|got|hit|lifted|pressed|benched|squatted|deadlifted|pulled|repped|nailed|another set|same weight)\b")


def own_report(said):
    """The parts that may state the user's own finished set: no plans, other people, stories or earlier days."""
    kept = [c for c in _CLAUSE.split(_THEN_ASKS.sub(". ", said)) if c and not _NOT_MINE.search(c.lower())
            and not (INTENTION.search(c.lower()) and not COMPLETED.search(c.lower()))]
    return " ".join(kept)


def unsure(said):
    return bool(_UNSURE.search(" ".join(tokens(said))))


def clearly_done(said):
    return bool(_DONE.search(said.lower())) and not said.strip().endswith("?")


# Words that change something already said, and words that start another set.
_CHANGES = re.compile(r"\b(?:actually|sorry|wait|oops|no|not|i mean|i meant|meant|correct\w*|chang\w+|fix|wrong|mistake|misspoke|instead|rather|should(?:'ve| have)? be\w*|"
                      r"(?:it|that|those|they) (?:was|were)|(?:make|set|update|edit) (?:it|that|the))\b|n't\b")
_ANOTHER = re.compile(r"\b(?:another (?:set|one)|same (?:weight|reps|again)|this time|(?:next|second|third|fourth|fifth) set)\b")


def new_report(said):
    """A finished set told as news, so never a change to an earlier one, whatever the model calls it."""
    own = own_report(said)
    if not own or _CHANGES.search(said.lower().replace("\u2019", "'")):
        return False
    return clearly_done(own) and len(numbers_of_a_set(own)) >= 2 or bool(_ANOTHER.search(own.lower()) and numbers_of_a_set(own) or
                                                                         re.search(r"\banother set\b", own.lower()))


# Preferences, only from explicit words.
_UNIT_IS = re.compile(r"(?:(?:please|okay|ok|hey|from now on),? )*(?:(?:always )?use|switch to|i (?:always |usually )?(?:use|lift in|train in)|(?:set|change|switch) (?:my |the )?(?:weight |preferred )?units? to|"
                      r"my (?:weight |preferred )?units? (?:is|are)) (?P<unit>pounds|lbs|kilograms|kilos|kg)(?: (?:please|from now on|by default|always|for (?:me|everything)))*")
_UNIT_ASK = re.compile(r"(?:(?:please|okay|ok|hey|from now on),? )*(?:(?:always )?ask me (?:about |for |which )?(?:the |my )?(?:weight )?units?(?: every time| each time| again)?|"
                       r"(?:forget|clear|reset) (?:my |the )?(?:weight |preferred )?units?)(?: please)?")
_NAME_WORD = r"[A-Z][a-z]{1,20}(?:[-'][A-Z]?[a-z]+)?"
_NAME_IS = re.compile(rf"(?:(?:[Pp]lease|[Oo]kay|[Hh]ey|[Hh]i|[Aa]nd),? )*(?:[Yy]ou can )?(?:[Mm]y name is|[Mm]y name's|[Cc]all me|[Ii] go by) (?P<name>{_NAME_WORD}(?: {_NAME_WORD})?)(?: please)?")
_BARE_NAME = re.compile(rf"(?:(?:I'm|I am|It's|It is|Just|Hey, I'm|Hi, I'm) )?(?P<name>{_NAME_WORD}(?: {_NAME_WORD})?)")
_NO_NAMES = set("""yes yeah yep no nope okay sure hey hi hello thanks thank nothing nobody whatever anything skip later maybe today tomorrow tonight monday tuesday wednesday thursday friday
 saturday sunday what who when where why how good great fine tired ready lifting workout chest back legs arms shoulders press bench squat squats deadlift deadlifts rows curls same another save stop
 quiet mute pounds kilograms well so just my the it this that crazy""".split())


def _plain(said):
    return " ".join(said.replace("\u2019", "'").split()).strip(" .!")


def unit_preference(said):
    """'lb', 'kg', 'ask' (no preference any more), or None. A sentence with a number is about a set."""
    lowered = _plain(said).lower()
    if numbers(lowered) or lowered.endswith("?"):
        return None
    found = _UNIT_IS.fullmatch(lowered)
    if found:
        return next(u for u, spelled in UNIT_WORDS.items() if found["unit"] in spelled)
    return "ask" if _UNIT_ASK.fullmatch(lowered) else None


def stated_name(said, bare=False):
    """The name the user asks to be called. Alone ("Sam.") only right after being asked."""
    found = _NAME_IS.fullmatch(_plain(said)) or bare and _BARE_NAME.fullmatch(_plain(said))
    if not found or any(w.lower() in _NO_NAMES for w in found["name"].split()):
        return None
    return found["name"]


def forgets_name(said):
    return re.fullmatch(r"(?:please )?(?:forget my name|(?:don't|do not|stop) (?:use|using|call(?:ing)? me by) my name)(?: please)?", _plain(said).lower()) is not None


def skips(said):
    return re.fullmatch(r"(?:no|nope|no thanks|no thank you|skip|skip (?:it|this|that)|i'd rather not(?: say)?|rather not|not now|later|nothing|it doesn't matter)", _plain(said).lower()) is not None


def effort(said):
    lowered = said.lower()
    if _NEGATED.search(lowered) or lowered.strip().endswith("?"):
        return None
    return next((name for name, pattern in EFFORT if pattern.search(lowered)), None)


# What a phone writes for the answers to "per side or total?". Only used while that question is open.
_HEARD_BASIS = (("per_hand", re.compile(r"(?:(?:it's|its|it is|that's|oh|yeah|yes) )*(?:(?:per|her|purr|pur|pair|pear|pro|for|by|each|a|1) (?:hands?|hens?|aunts?|ants?|and|ham|heads?|end|sides?|sights?|sites?|cider|slide|sign)|comprehend(?:s|ed)?|apprehend|hands?|sides?|beside)(?: please)?")),
                ("total", re.compile(r"(?:(?:it's|its|it is|that's|in|the|oh|yeah|yes) )*(?:totals?|totaled|totally|toto|tote all)(?: please)?")))


def heard_basis(said):
    """The answer to an open "per side or total?", also as "her hand" or "comprehend"."""
    line = " ".join(tokens(said))
    return stated_basis(said) or next((name for name, pattern in _HEARD_BASIS if pattern.fullmatch(line)), None)


def stated_basis(said):
    return next((name for name, pattern in BASIS if pattern.search(said.lower())), None)


COMPLETED = re.compile(r"\b(finished|just did|did|done|got)\b")


def tokens(text):
    """Lower-case words with spoken numbers turned into digits."""
    words = re.findall(r"\d+(?:\.\d+)?|[a-z']+", text.lower().replace("\u2019", "'"))
    out, i = [], 0
    while i < len(words):
        word = words[i]
        if word in _TENS:
            value = _TENS[word]
            if i + 1 < len(words) and words[i + 1] in _ONES[1:10]:
                value += _ONES.index(words[i + 1])
                i += 1
            out.append(str(value))
        else:
            out.append(str(_ONES.index(word)) if word in _ONES else word)
        i += 1
    return _hundreds(out)


def _hundreds(words):
    """"one hundred thirty five" is 135."""
    out, i = [], 0
    while i < len(words):
        if i + 1 < len(words) and words[i + 1] == "hundred" and (words[i] == "a" or words[i] in map(str, range(1, 10))):
            value = (1 if words[i] == "a" else int(words[i])) * 100
            i += 2
            after = i + 1 if i + 1 < len(words) and words[i] == "and" else i
            if after < len(words) and words[after].isdigit() and 0 < int(words[after]) < 100:
                value += int(words[after])
                i = after + 1
            out.append(str(value))
        else:
            out.append(words[i])
            i += 1
    return out


def numbers(text):
    return [float(t) for t in tokens(text) if t[0].isdigit()]


def canonical(text):
    """Words with number and unit spellings unified. Nothing else is forgiven."""
    text = re.sub("\u00a3\\s*(\\d+(?:\\.\\d+)?)", r"\1 pounds", text)  # the recognizer's spelling of "65 pounds"
    for symbol, word in _SYMBOLS:
        text = text.replace(symbol, word)
    return [_SAME.get(word, word) for word in tokens(text)]


def matches(heard, expected):
    return bool(expected) and canonical(heard) == canonical(expected)


def needs_grounding(said):
    """True if speech states a quantity or claims something was saved."""
    words = tokens(said)
    if any(word[0].isdigit() and word != "1" for word in words):
        return True
    return bool(_CLAIMS.search(said.lower())) or any(w in unit for w in words for unit in UNIT_WORDS.values())


_OWN_CLAIM = re.compile(r"\b(i(?:'ve| have)? (saved|logged|recorded|noted|updated)|(saved|logged|recorded) (it|that|your)|got (it|that) down|locked (it )?in|"
                        r"new (personal )?record|personal (record|best)|you(?:r|'ve)?\b[^.!?]*\b(record|pr)|you(?:'ve)? (just )?(lifted|benched|squatted|pressed|deadlifted)|"
                        r"your (?:heaviest|max|best (?:lift|set|weight|is|was))|last time,? you (?:did|hit|got|went)|you(?:'ve| have| are|'re)?\b[^.!?]{0,20}\b(?:heavier|stronger) than)\b")
# "You did 60 for 8" has no unit to notice.
_BARE_SET = re.compile(r"\byou(?:'ve| have)? (?:just )?(?:did|done|hit|got|went|crushed|pushed|moved|managed|repped)\b(?: [a-z']+){0,3} \d+(?:\.\d+)? (?:for|times|x|last)\b")


def claims_workout(said):
    """In chat: does the companion state something about this user's training or records?

    Stories and jokes may use numbers. Weights, reps, sets and "I saved it" may not.
    """
    lowered, words = said.lower(), tokens(said)
    if any(word in unit for word in words for unit in UNIT_WORDS.values()):
        return True
    if any(a[0].isdigit() and b.startswith(("rep", "set")) for a, b in zip(words, words[1:])):
        return True
    return bool(_OWN_CLAIM.search(lowered) or _BARE_SET.search(" ".join(words)))


_SAVE_TALK = re.compile(r"\b(?:sav(?:e|ed|ing)|log(?:ged|ging)?|record\w*|keep (?:that|it|this)|wr(?:ite|ote|itten)|not(?:e|ed) (?:it|that)|pr|personal best|locked in|got (?:it|that) down)\b")


def talks_of_saving(said):
    return bool(_SAVE_TALK.search(said.lower()))


def is_plain_remark(said, allow_numbers=False):
    """May this be heard after a set was handled silently? Never talk of saving, records or the set's numbers."""
    return not _SAVE_TALK.search(said.lower()) and not (claims_workout(said) if allow_numbers else needs_grounding(said))


def about_training(said):
    return bool(_WORKOUT.search(said.lower()))


def is_factual(said):
    """Might the reply to this state workout data? Errs toward yes."""
    return bool(_WORKOUT.search(said.lower())) or any(n != 1 for n in numbers(said))


def addressed(said):
    """While quiet, only requests and workout reports are answered."""
    lowered = said.lower().strip()
    return lowered.endswith("?") or is_factual(lowered) or lowered.startswith(("hey", "what", "can you", "tell me", "give me"))
