"""Application-owned sentences, built only from committed results.

Numbers are phrased "65 pounds, 8 reps": "pounds for 9" was once read as a price.
"""
import itertools

from .records import default_load_basis

EFFORT_REPLY = {"pr": "Let's get it! I am with you.", "normal": "Okay, a normal day.", "light": "Easy day. I am right here."}
LOOKUP = "Let me check."
TIMER_DONE = "Your rest is up."
QUIET_ON = "Okay, I will stay quiet."
QUIET_OFF = "I am back."
BASIS_QUESTION = "Is that per side or total?"
NOT_CAUGHT = "I did not catch that set. Can you say it again?"
LEFT_IT = "Okay, I left it as it is."
CHANGED_SINCE = "That set has changed. Please say it again."
SAVE_FAILED = "That did not save. Please say it again."
ALREADY_SAVED = "That set is already saved."
IS_SAVED = {"saved": "Yes, that set is saved.", "unsaved": "No, that set is not saved.", None: "You have not told me about a set yet."}
_ERRORS = {"unit_missing": "Pounds or kilograms?", "basis_not_said": BASIS_QUESTION, "basis_unknown": "I cannot tell yet. Is that per side or total?",
           "exercise_missing": "Which exercise was it?", "reps_missing": "How many reps?", "weight_missing": "What weight?", "left": LEFT_IT, "weight_or_none": "What weight, or no weight?", "changed_since": CHANGED_SINCE, "details_missing": "What weight, and how many reps?", "which_set": "Which set do you mean?", "unknown_set": "Which set do you mean?",
           "nothing_to_save": "Which set do you mean?", "nothing_to_change": "What should it be instead?", "save_failed": SAVE_FAILED,
           "unsure_change": "You were not sure, so I left it. What should it be?", "bad_seconds": "How long should the timer be?"}
INTRO = "Hey, I am your AI workout companion. What should I call you? You can skip this."
INTRO_KNOWN = "Hey, I am your AI workout companion. What are we doing today?"
INTRO_NAMED = "Nice to meet you. What are we doing today?"
INTRO_SKIPPED = "No problem. What are we doing today?"
NAME_SAVED = "Okay, got it."
NAME_CLEARED = "Okay, I will not use a name."
UNIT_SAVED = {"lb": "Okay, pounds it is.", "kg": "Okay, kilograms it is.", "ask": "Okay, I will ask you."}
_ABOUT_YOU = (INTRO, INTRO_KNOWN, INTRO_NAMED, INTRO_SKIPPED, NAME_SAVED, NAME_CLEARED, *UNIT_SAVED.values())
MEMORY_OFF = "Memory is off."
MEMORY_ON = "Okay, memory is on."
MEMORY_CONSENT = "I would keep things you tell me on your computer, and use them when you ask. Turn memory on?"
MEMORY_PAUSED = "Okay, I will not keep anything else from this call."
MEMORY_PAUSED_NOW = "Memory is paused for this call."
MEMORY_RESUMED = "Okay, I can remember things again."
MEMORY_ALSO = "Okay. Should I also forget what I kept from this call?"
MEMORY_NOT_KEPT = "Okay, I will not keep that."
MEMORY_FORGOTTEN = "Okay, forgotten."
MEMORY_NOTHING = "I have nothing saved about that."
MEMORY_WHICH = "Which one do you mean?"
MEMORY_AGAIN = "What should I remember? One short sentence, please."
MEMORY_SECRET = "I do not keep passwords or numbers like that."
MEMORY_CONFIRM = "Please confirm that on the screen."
MEMORY_FIX = "What should it be?"
_MEMORY = (MEMORY_OFF, MEMORY_ON, MEMORY_CONSENT, MEMORY_PAUSED, MEMORY_PAUSED_NOW, MEMORY_RESUMED, MEMORY_ALSO, MEMORY_NOT_KEPT, MEMORY_FORGOTTEN, MEMORY_NOTHING, MEMORY_WHICH,
           MEMORY_AGAIN, MEMORY_SECRET, MEMORY_CONFIRM, MEMORY_FIX)
# Prepared and checked once, so they can be said at once and cost no generation.
FIXED = tuple(dict.fromkeys((*EFFORT_REPLY.values(), LOOKUP, TIMER_DONE, QUIET_ON, QUIET_OFF, NOT_CAUGHT, *IS_SAVED.values(), *_ERRORS.values(), *_ABOUT_YOU, *_MEMORY)))


def alike(meant, unit):
    return f"Did you mean {meant:g} {_UNIT.get(unit, unit or '')}".rstrip() + "?"


def which_rename(item):
    """Before the exercise of a saved set is changed and it could be another set."""
    return f"Do you mean {item['exercise']}, {one_set(item, item['exercise'])}?"


def basis_for(item):
    """The number stays as it was said; only the user knows how it counts for the other exercise."""
    return f"Is {_weight(item)} {'per hand' if 'dumbbell' in item['exercise'] else 'per side'} or total?"


def already_on(exercise):
    return f"That set is already {exercise}."


def same_value(same):
    """A correction to the value it already has: tell which value that is."""
    return f"I have {one_set({'weight': None, 'reps': None, **same})}. What should it be?"


def now_on(exercise):
    """Shown, not said, so that the user sees at once that a new exercise was understood."""
    return f"Exercise: {exercise}"


def recognized(item):
    """The screen's text for a set that is understood and not saved."""
    text = f"{item['exercise']}, {_times(item)}{one_set(item, item['exercise'])}."
    return text[0].upper() + text[1:]


def read_back(item, name_it):
    """Said once after something unclear was cleared up. Only the facts: whether it is saved is on the screen."""
    return recognized(item) if name_it else f"{_times(item)}{one_set(item, item['exercise'])}."


def _times(item):
    return f"{item['count']} sets of " if item.get("count", 1) > 1 else ""


def unclear_exercise(guess):
    return f"Was that {guess}?"


_UNIT = {"lb": "pounds", "kg": "kilograms"}


def _basis(item, exercise):
    """How the weight is counted, unless the name already says it: a barbell weight is the total."""
    if item["load_basis"] == "per_hand":
        return " per hand" if "dumbbell" in exercise else " per side"
    return " in total" if item["load_basis"] == "total" and default_load_basis(exercise) != "total" else ""


def _weight(item, exercise=None):
    if item.get("weight") is None:
        return None
    return f"{item['weight']:g} {_UNIT[item['unit']]}" + (_basis(item, exercise) if exercise else "")


def _reps(values):
    text = [str(v) for v in values]
    joined = text[0] if len(text) == 1 else f"{', '.join(text[:-1])} and {text[-1]}"
    return f"{joined} rep{'' if values == [1] else 's'}"


def one_set(item, exercise=None):
    """With an exercise, the load basis is stated too."""
    weight, reps = _weight(item, exercise), item.get("reps")
    if weight and reps:
        return f"{weight}, {_reps([reps])}"
    return weight or (_reps([reps]) if reps else "a set without details")


def set_list(items, exercise=None):
    """Neighbouring sets of one weight share it: '60 pounds, 8 and 7 reps'."""
    parts = []
    for (weight, has_reps), group in itertools.groupby(items, key=lambda i: (_weight(i, exercise), bool(i.get("reps")))):
        group = list(group)
        parts.append(f"{weight}, {_reps([i['reps'] for i in group])}" if weight and has_reps
                     else ", then ".join(one_set(i, exercise) for i in group))
    return ", then ".join(parts)


def new_exercise(name):
    """The name is only used after a yes."""
    return f"New exercise, {name}?"


def error(code):
    return _ERRORS.get(code, NOT_CAUGHT)


def confirm(item):
    """For a set that would be a record but was changed, unsure or not clearly finished."""
    return f"Just to be sure, was it {one_set(item)}?"


def best_guess(sets):
    text = one_set(sets[0])
    return f"Saved as your best guess: {f'{len(sets)} sets of ' if len(sets) > 1 else ''}{text}."


def history(result):
    """The full sentence, for the screen."""
    name = result["exercise"]
    if not result["found"]:
        return f"I have no record of {name}."
    parts = []
    if result["scope"] in ("current", "all"):
        parts.append(f"Today on {name}: {set_list(result['current'], name)}." if result["current"] else f"Nothing saved for {name} today.")
    if result["scope"] in ("previous", "all"):
        label = "Last time" if parts else f"Last time on {name}"
        previous = result["previous"]
        parts.append(f"{label}: {set_list(previous['sets'], name)}." if previous else f"I have no earlier session for {name}.")
    return " ".join(parts)


def short_history(result, name_it=True, date_it=True):
    """The spoken answer. The exercise and the time are left out only when the question already said them."""
    name, both = result["exercise"], result["scope"] == "all"
    if not result["found"]:
        return f"Nothing recorded for {name}."
    today, before = result["current"], result["previous"]
    sessions = [("Today", today, "Nothing saved{} today.")] if result["scope"] != "previous" else []
    if result["scope"] != "current":
        sessions.append(("Last time", before and before["sets"], "No earlier session{}."))
    if both and result.get("may_omit_empty"):
        sessions = [s for s in sessions if s[1]]
    parts = []
    for label, sets, empty in sessions:
        named = name_it and not parts
        if not sets:
            parts.append(empty.format(f" for {name}" if named else ""))
            continue
        lead = " ".join(filter(None, (label if both or date_it else "", f"on {name}" if named else "")))
        parts.append(f"{lead}: {set_list(sets, name)}." if lead else f"{set_list(sets, name)}.")
    text = " ".join(parts)
    return text[0].upper() + text[1:]


def record(result):
    """The full sentence, for the screen."""
    if not result["found"]:
        return f"I have no record of {result['exercise']}."
    start = "" if not result["asked_new"] else "Yes, a new record. " if result["new"] else "No new record. "
    return f"{start}Your heaviest on {result['exercise']} is {one_set(result['set'], result['exercise'])}."


def short_record(result, name_it=True, say_heaviest=True):
    """The spoken answer. "Heaviest" is left out only when the question asked for exactly that."""
    name = result["exercise"]
    if not result["found"]:
        return f"Nothing recorded for {name}."
    best, on = one_set(result["set"], name), f" on {name}" if name_it else ""
    if result["asked_new"] and result["new"]:
        return f"Yes, a new record{on}. {best}."
    start = "No new record. " if result["asked_new"] else ""
    return f"{start}Your heaviest{on} is {best}." if start or on or say_heaviest else f"{best}."


def rest(seconds):
    if seconds is None:
        return "No rest timer is running."
    minutes, rest_of = divmod(seconds, 60)
    parts = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in ((minutes, "minute"), (rest_of, "second")) if n]
    return f"About {' '.join(parts)} left."


def timer(seconds):
    return f"Rest timer, {seconds} seconds."


def ambiguous(names):
    return f"{' or '.join(names)}?".capitalize()
