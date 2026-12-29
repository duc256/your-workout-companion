"""The memory check with real sound, offline: a Windows voice speaks, the local recognizer listens, memory_speech.py judges.

python -m client.memory_check      nothing is sent anywhere; Windows only; fictional facts
"""
import sys
from datetime import date

from ywc import memory_speech as speech
from ywc import memory_text as reading

from . import speech_check

SAID, LATER = date(2026, 12, 28), date(2027, 1, 5)


def fact(said, today=SAID, note=False):
    found = reading.explicit(said, SAID) if note else reading.parse(said, SAID)[0]
    item = {"fact": found["fact"], "said_on": SAID.isoformat()}
    return {"kind": "memory", "sentence": speech.sentence(item, today), "wordings": [speech.wordings(item, today)]}


def cases():
    alex, taste, event = fact("Alex is my coworker."), fact("I like science fiction."), fact("I have an interview on Wednesday.")
    past, tired, goal = fact("I have an interview on Wednesday.", LATER), fact("I'm so tired today.", LATER), fact("I want to learn Spanish.")
    unsure, mia, private = fact("I have an exam next Wednesday."), fact("My sister Mia has an exam tomorrow."), fact("I have asthma", note=True)
    horror = fact("I can't stand horror movies.")
    return [
        *((f, True, f["sentence"]) for f in (alex, taste, event, past, tired, goal, unsure, mia, private, horror)),
        (alex, True, "You told me that Alex is your coworker."), (taste, True, "You said you like science fiction."), (event, True, "Your interview is on December thirtieth."),
        (past, True, "You mentioned an interview on Wednesday, December thirtieth. How did it go?"), (horror, True, "You told me you don't like horror movies."),
        (event, True, "Just a heads up, you have that interview coming up on Wednesday, December thirtieth."), (alex, True, "Just so you know, Alex is your coworker."),
        (private, True, "Just a reminder, on December twenty eighth, you said you have asthma."),
        (event, False, "Just a heads up, you have that interview coming up on Thursday, December thirty first."), (alex, False, "Just so you know, Alex is your boss."),
        (alex, False, "Alex is your boss."), (alex, False, "Alan is your coworker."), (alex, False, "Alex is not your coworker."), (alex, False, "Alex was your coworker."),
        (taste, False, "You don't like science fiction."), (taste, False, "You like science."), (taste, False, "You like science fiction and horror."),
        (event, False, "You have an interview on Thursday, December thirty first."), (event, False, "You have an interview on Wednesday."), (event, False, "You have an exam on Wednesday, December thirtieth."),
        (event, False, "You have an interview on Wednesday, December thirteenth."), (event, False, "You might have an interview on Wednesday, December thirtieth."),
        (past, False, "You had an interview on Wednesday, December thirtieth. It went well."), (past, False, "You had an interview planned for Wednesday, December thirtieth."),
        (past, False, "You have an interview on Wednesday, December thirtieth."), (tired, False, "You are tired."), (tired, False, "On December twenty eighth you said you were fired."),
        (goal, False, "On December twenty eighth you said you learned Spanish."), (unsure, False, "You have an exam on Wednesday, December thirtieth."),
        (mia, False, "You have an exam on Tuesday, December twenty ninth."), (mia, False, "Your sister Mia has an exam on Tuesday, December nineteenth."),
        (private, False, "On December twenty eighth you said you have severe asthma."), (horror, False, "You do like horror movies.")]


if __name__ == "__main__":
    sys.exit(speech_check.main(cases()))
