"""A scripted stand-in for the voice model. Its "audio" is the words as bytes.

It is not speech and says nothing about Gemini.
"""
import re

from .. import text as rules
from .. import unfinished
from .base import RECALL, SAMPLE_RATE, SAY, Provider, Turn

# A phone hears "60 pounds" where the script says "sixty pounds,", and people do not read word for word.
_EXERCISES = ("incline dumbbell press", ("incline", "inclined", "client")), ("bench press", ("bench",)), ("barbell curl", ("curl", "curls")), \
             ("barbell rows", ("row", "rows")), ("deadlift", ("deadlift", "deadlifts")), ("squat", ("squat", "squats"))
_SET = re.compile(r"\b(\d+(?:\.\d+)?) (?:(lb|kg) )?(?:(?:per|each|a) (?:hand|side|arm) )?(?:(?:for|with|by|times|x) )?(\d+)\b(?! (?:lb|kg|\d+)\b)")
_REST = re.compile(r"\b(\d+) (second|minute)s?\b")


def mock_audio(words):
    data = words.encode()
    return data + bytes(max(SAMPLE_RATE // 5 * 2 - len(data), 0) + len(data) % 2)


def mock_words(pcm):
    return pcm.rstrip(b"\0").decode(errors="ignore")


REPLIES = ("Can you say the exercise, the weight and the reps in one go?",
           "I only got a number. Say the weight and the reps together.",
           "No question is open right now. You can say the set again.")
# The logger has nothing to say to these, but silence would leave the user guessing.
_ONLY_FIGURES = re.compile(r"(?:(?:it's|its|that|is|just|for|with|and|now) )*\d+(?:\.\d+)?(?: \d+)?")
_ONLY_AN_ANSWER = re.compile(r"(?:it's |its |the )?(?:total|in total|(?:per|her|a) (?:hand|side|arm|aunt)|comprehend|(?:same|steam|some) weight|same again|yes|yeah|yep)")


def understood(text, names=()):
    """What a spoken line outside the script asks for, or None. Numbers are only ever taken from the words."""
    words = rules.canonical(text)
    line = " ".join(words)
    exercise = next((name for name, spelled in _EXERCISES if set(words) & set(spelled)), None)
    done, rest = _SET.search(line), _REST.search(line)
    named = unfinished.read(text, names)["exercise"]  # any common lift, in the user's words: "leg curls" are not barbell curls
    if exercise and (not named or set(named.split()) <= set(unfinished.lift_words(exercise))):
        named = exercise
    own = rules.own_report(text)  # not a plan, and not someone else's
    if done and named and own and len(rules.numbers_of_a_set(text)) == 2 and not rules.INTENTION.search(line) and not re.search(r"\b(?:actually|i mean|i meant|correct\w*|change)\b", line):
        return {"tool": "log_completed_set", "then": "", "args": {"exercise": named, "weight": float(done[1]), "unit": done[2] or "not_said", "reps": int(done[3])}}
    alone = unfinished.read(own, []) if own else {}
    if alone.get("exercise") and set(alone["exercise"].split()) & unfinished.BODYWEIGHT and alone["only"] and alone["reps"] and alone["weight"] is None and rules.clearly_done(own) and not rules.INTENTION.search(line):
        return {"tool": "log_completed_set", "then": "", "args": {"exercise": alone["exercise"], "reps": alone["reps"], "unit": "not_said"}}  # "I finished pull ups 10 reps"
    if re.search(r"\b(?:actually|i mean|i meant|correct\w*|change|sorry|make (?:it|that)|should be|no it was)\b", line) and len(rules.numbers(text)) == 1:
        number = rules.numbers(text)[0]
        return {"tool": "correct_set", "then": "", "args": {"reps": int(number)} if "rep" in words else {"weight": number}}
    if re.search(r"\b(?:actually|i mean|i meant|correct\w*|change|sorry|make (?:it|that)|should be|no it was)\b", line) and own and done and not named and len(rules.numbers_of_a_set(text)) == 2:
        return {"tool": "correct_set", "then": "", "args": {"weight": float(done[1]), **({"unit": done[2]} if done[2] else {}), "reps": int(done[3])}}
    if rest and "timer" in words:
        return {"tool": "start_rest_timer", "args": {"seconds": int(rest[1]) * (60 if rest[2] == "minute" else 1)}}
    if named and re.match(r"(?:and |so |okay |hey )*(?:what|how|did i|show)\b", line):
        if "last time" in line:
            return {"tool": "get_exercise_history", "args": {"exercise": named, "scope": "previous"}}
        if re.search(r"\b(?:heaviest|best|max|pr|record)\b", line):
            return {"tool": "get_personal_record", "args": {"exercise": named}}
        if re.search(r"\b(?:today|so far|this session)\b", line):
            return {"tool": "get_exercise_history", "args": {"exercise": named, "scope": "current"}}
    if re.search(r"\bhow (?:much|long)\b.*\b(?:rest|timer)\b", line):
        return {"tool": "get_rest_timer", "args": {}}
    alone = unfinished.read(own, names) if own else {}
    if own and (done or alone.get("only") and alone["weight"] is not None or {"rep", "wraps", "breaths"} & set(words) or exercise and (rules.numbers_of_a_set(text) or rules.clearly_done(text))) and not text.rstrip().endswith("?"):  # half a sentence, or misheard
        return {"reply": REPLIES[0]}
    if _ONLY_FIGURES.fullmatch(line) or own and len(words) <= 6 and {"lb", "kg"} & set(words) and not re.search(r"\b(?:lost|lose|gained|gain|weigh|weighs|lighter|heavier|cost|costs)\b", line) and not text.rstrip().endswith("?"):
        return {"reply": REPLIES[1]}
    if _ONLY_AN_ANSWER.fullmatch(line):
        return {"reply": REPLIES[2]}
    return None


class MockProvider(Provider):
    name, mock = "mock", True

    def __init__(self, script, faults=None, show_heard=False):
        """script: {text: {"tool", "args", "then"?} | {"reply"}}. "then" is what it says after the result, asked for or not;
        without it, it says the facts it was given. faults is for tests."""
        self.script, self.faults = script, faults if faults is not None else {}
        self.spoken = {tuple(rules.canonical(line)): spec for line, spec in script.items()}
        self.sent, self.calls, self.responses = [], 0, []
        self.show_heard = show_heard  # on the PC's screen only, for finding out what a phone recognized
        self.pending = {}

    async def open(self):
        if self.faults.get("open"):
            raise ConnectionError("mock provider unavailable")

    async def close(self):
        pass

    async def start(self, text):
        self.sent.append(text)
        turn = Turn()
        fault = self.faults.pop(text, None)
        if fault == "disconnect":
            turn.put("error", ConnectionError("mock connection lost"))
        elif fault == "silent":
            turn.put("done")
        elif fault == "hang":
            pass
        elif text.startswith(SAY) and not isinstance(fault, dict):
            self._speak(turn, text[len(SAY):])
        elif text.startswith(RECALL) and not isinstance(fault, dict):
            self._speak(turn, self.faults.get("recall", lambda w: w)(text[len(RECALL):]))
        else:
            spec = fault if isinstance(fault, dict) else self._spec(text.split("\n(app)")[0])
            if "tool" in spec:
                self.calls += 1
                self.pending = spec
                calls = [spec, *spec.get("also", [])]
                turn.put("tool", [(f"mock-{self.calls}-{i}", c["tool"], c.get("args", {})) for i, c in enumerate(calls)])
            else:
                turn.put("transcript", spec["reply"])
                turn.put("audio", self.sound(spec["reply"]))
                turn.put("done")
        return turn

    def _spec(self, text):
        return self.script.get(text) or self.spoken.get(tuple(rules.canonical(text))) or understood(text, self.exercises()) or {"reply": "I hear you."}

    def sound(self, words):
        return mock_audio(words)

    def _speak(self, turn, words):
        words = self.faults.get("alter", lambda w: w)(words)
        if words:
            turn.put("transcript", words)
            turn.put("audio", self.sound(words))
        turn.put("done")

    async def respond(self, turn, responses):
        self.responses = responses
        facts = " ".join(r["facts"] for *_, r in responses if r.get("facts"))
        self._speak(turn, self.pending.get("then", facts))

    async def cancel(self, turn):
        pass

    def forget(self):
        return True  # it keeps no context

    def transcribe(self, pcm):
        return mock_words(pcm)
