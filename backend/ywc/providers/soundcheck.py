"""Offline sound check: the scripted mock voice with real, audible test clips. A diagnostic mode, never the product's voice.

The clips are made on this PC by a Windows voice (client/sound_clips.py) for a fixed list of made-up sentences.
Nothing is sent anywhere. The call stays marked as a mock call; only the clips themselves are marked as sound, so the
app plays them through its normal audio path. A clip's "transcript" is what the local recognizer really heard when the
clip was made, so the speech gate judges the sound and not the intended words. Any other sentence stays silent.
"""
import hashlib
import json
import pathlib
import re

from .. import fixtures
from .. import sentences as phrases
from .. import text as rules
from .mock import REPLIES, MockProvider, mock_audio

COUNT = "Counting for the sound check. " + " ".join(f"{word.capitalize()}." for word in
        "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()) + " That was the end."
STORY = ("Here is a made up story for the sound check. A lighthouse keeper named Oskar had a robot that was afraid of the dark. Every evening the robot asked for a night light, "
         "and every evening Oskar pointed at the lighthouse. One stormy night the big lamp went out. The robot was so scared that it lit up all over, bright as the moon. "
         "Three ships found their way home. Since then, the robot has been the night light. The end.")
# Words that would do something if the phone took its own sound for the user.
ECHO = "This is the echo test. Yes. Log it. Save that. Ten. Moving on to squats. Actually it was ninety. The echo test is over."
ASKED = ((re.compile(r"\b(?:sound|audio) (?:test|check)\b|\bcount for me\b"), COUNT), (re.compile(r"\becho\b"), ECHO), (re.compile(r"\bstory\b"), STORY))


def sentences():
    """Everything that can be heard in this mode."""
    sets = [phrases.read_back({"exercise": "incline dumbbell press", "weight": weight, "unit": "lb", "load_basis": "per_hand", "reps": reps}, False)
            for weight in (45, 50, 55, 60, 65) for reps in (8, 9, 10, 12)]
    asked = [phrases.unclear_exercise(name) for name in ("incline dumbbell press", "squat", "bench press")]
    asked += [phrases.alike(meant, unit) for meant, unit in ((60, "lb"), (50, "lb"), (15, "reps"))] + [phrases.timer(s) for s in (5, 10, 20, 30, 60, 90)]
    bench = {"exercise": "bench press", "weight": 50, "unit": "lb", "load_basis": "total", "reps": 10}  # the set whose exercise is corrected in the checklist
    asked += [phrases.new_exercise("good mornings"), phrases.new_exercise("kettlebell swings"), phrases.alike(8, "reps"), phrases.which_rename(bench), phrases.basis_for({**bench, "exercise": "incline dumbbell press"}), phrases.basis_for({**bench, "exercise": "squat"}),
              phrases.read_back({**bench, "exercise": "incline dumbbell press", "load_basis": "per_hand"}, True), phrases.read_back({**bench, "exercise": "squat"}, True), phrases.read_back(bench, False)]
    script = [spec[key] for spec in fixtures.mock_script().values() for key in ("reply", "then") if spec.get(key)]
    return list(dict.fromkeys((*phrases.FIXED, *asked, *sets, "60 pounds per hand, 8 and 7 reps.", "I hear you.", *REPLIES, *script, COUNT, STORY, ECHO)))


def path(folder, sentence):
    return pathlib.Path(folder) / (hashlib.sha256(sentence.encode()).hexdigest()[:20] + ".pcm")


def load(folder):
    """{sentence: (sound, what the recognizer heard)}. Raises if there are no clips yet."""
    folder = pathlib.Path(folder)
    index = folder / "clips.json"
    if not index.exists():
        raise RuntimeError("no test sounds yet; run: python -m client.sound_clips")
    heard = json.loads(index.read_text("utf-8"))
    return {s: (path(folder, s).read_bytes(), heard[s]) for s in sentences() if s in heard and path(folder, s).exists()}


class SoundCheckProvider(MockProvider):
    name = "sound-check"

    def __init__(self, script, clips, faults=None, show_heard=False):
        super().__init__(script, faults, show_heard)
        self.clips = {tuple(rules.canonical(s)): pcm for s, (pcm, _) in clips.items()}
        self.heard = {hashlib.sha256(pcm).digest(): text for pcm, text in clips.values()}

    def sound(self, words):
        return self.clips.get(tuple(rules.canonical(words))) or mock_audio(words)

    def audible(self, pcm):
        return hashlib.sha256(pcm).digest() in self.heard

    def transcribe(self, pcm):
        known = self.heard.get(hashlib.sha256(pcm).digest())
        return super().transcribe(pcm) if known is None else known

    def _spec(self, text):
        lowered = text.lower()
        return next(({"reply": clip} for pattern, clip in ASKED if pattern.search(lowered)), None) or super()._spec(text)
