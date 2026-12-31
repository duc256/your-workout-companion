"""The speech check: supported wording passes, anything else is refused. Several lines are what Gemini really said in fictional runs."""
import itertools
import unittest

from ywc import sentences, verify
from ywc import text as rules

PRESS, ROWS = "incline dumbbell press", "barbell rows"


def one(weight, reps, unit="lb", basis="per_hand"):
    return {"weight": weight, "unit": unit, "reps": reps, "load_basis": basis}


def history(scope, current=(), previous=(), exercise=PRESS, names=(PRESS, ROWS), **more):
    result = {"exercise": exercise, "scope": scope, "found": bool(current or previous), "current": list(current),
              "previous": {"date": "2026-12-20", "sets": list(previous)} if previous else None}
    return {"kind": "history", "sentence": sentences.history(result), "names": list(names), **result, **more}


LAST = history("previous", previous=[one(60, 8), one(60, 7)])
TODAY = history("current", current=[one(65, 8), one(65, 9)])
BOTH = history("all", current=[one(65, 8), one(65, 9)], previous=[one(60, 8), one(60, 7)])
MIXED = history("current", current=[one(65, 8), one(65, 9), one(60, 8), one(60, 8)])
NONE = history("previous", exercise="deadlift")


class Case(unittest.TestCase):
    def accepts(self, fact, *lines):
        for line in lines:
            with self.subTest(line):
                self.assertEqual(verify.check(line, [fact]), (True, ""))

    def refuses(self, fact, *lines):
        for line in lines:
            with self.subTest(line):
                self.assertFalse(verify.check(line, [fact])[0])


class History(Case):
    def test_the_applications_own_sentences_pass_with_any_number_spelling(self):
        for fact in (LAST, TODAY, BOTH, MIXED, NONE, history("all", previous=[one(60, 8)]), history("all", current=[one(60, 8)])):
            self.accepts(fact, fact["sentence"])
            clauses_only = fact["sentence"] + " okay"  # not the exact sentence, so the reader has to understand it
            self.accepts(fact, clauses_only)

    def test_what_gemini_really_said_passes(self):
        self.accepts(LAST,
                     "Last time, you did two sets of incline dumbbell press at 60 pounds. You did one set for eight reps, and another for seven.",
                     "Last time, you lifted sixty pounds for two sets: one for eight reps, and one for seven reps.",
                     "Last time, you did two sets of incline dumbbell press at sixty pounds, doing eight reps and then seven reps.",
                     "Last time you did incline dumbbell press, you did two sets with sixty pounds, hitting eight reps on the first set and seven reps on the second.",
                     "Last time on incline dumbbell press, you did two sets of sixty pounds, one for eight reps and one for seven.",
                     "You did 60 lbs for 8 and 7 reps.")
        self.accepts(TODAY,
                     "Today, you've done two sets of incline dumbbell press at sixty-five pounds, one for eight reps and another for nine.",
                     "Today, you knocked out two sets of incline dumbbell press at sixty-five pounds, one for eight reps and one for nine.")
        self.accepts(BOTH,
                     "For today, you did two sets at sixty-five pounds, getting eight and nine reps. Last time, you did two sets at sixty pounds, hitting eight and seven reps.",
                     "For today, you did two sets at sixty-five pounds: one for eight reps, and one for nine. Last time, you did two sets at sixty pounds: one for eight reps and one for seven.")
        self.accepts(MIXED,
                     "Today, you did four sets of incline dumbbell press. That was two sets at sixty-five pounds for eight and nine reps, and two sets at sixty pounds, both for eight reps.")
        self.accepts(NONE, "I don't see any record of you doing deadlifts in your history.", "I don't have any record of you doing deadlifts in your history.")

    def test_wrong_facts_are_refused(self):
        self.refuses(LAST,
                     "Last time, you did 65 pounds for 8 and 7 reps.", "Last time, you did 60 pounds for 8 and 9 reps.",
                     "Last time, you did 60 kilograms for 8 and 7 reps.", "Last time, you did 27 kilograms for 8 and 7 reps.",
                     "Last time on barbell rows, you did 60 pounds for 8 and 7 reps.", "Last time on flat dumbbell press, 60 pounds for 8 and 7 reps.",
                     "Today you did 60 pounds for 8 and 7 reps.", "Last week you did 60 pounds for 8 and 7 reps.", "On December 21, you did 60 pounds for 8 and 7 reps.",
                     "Last time, you did 60 pounds in total for 8 and 7 reps.", "$60, 8 and 7 reps.", "60 pounds, 8 and 7 dollars.")
        self.accepts(LAST, "On December 20th, you did 60 pounds per hand for 8 and 7 reps.")

    def test_missing_extra_swapped_denied_or_hedged_facts_are_refused(self):
        self.refuses(LAST,
                     "Last time, you did 60 pounds for 8 reps.", "Last time, you did 60 pounds.", "You did 8 and 7 reps.", "Last time was great.", "",
                     "Last time, you did 60 pounds for 8, 7 and 6 reps.", "Last time, you did three sets of 60 pounds, 8 and 7 reps.",
                     "Last time, you did two sets of 60 pounds for eight reps.",
                     "Seven reps on the first set and eight reps on the second at 60 pounds.", "Last time, you did 60 pounds for 7 and 8 reps.",
                     "You did not do 60 pounds for 8 and 7 reps.", "I have no record of that.", "I am not sure.",
                     "Last time, you did about 60 pounds for 8 and 7 reps.", "Last time, you did 60 pounds for 8 and maybe 7 reps.",
                     "Last time, you did 60 pounds for 8 and 7 reps. That is a new record!", "Last time, you did 60 pounds for 8 and 7 reps. Try 70 next.",
                     "Last time, you did 60 pounds for 8 and 7 reps, five more than before.", "Last time, you did 60 for 8 and 7.",
                     "Last time, 60 pounds for 8 and 7 reps on the incline dumble press.")
        self.refuses(BOTH,
                     "Today, you did 60 pounds for 8 and 7 reps. Last time, 65 pounds for 8 and 9 reps.",
                     "Today, you did 65 pounds for 8 and 7 reps. Last time, 60 pounds for 8 and 9 reps.",
                     "Today, you did 65 pounds for 8 and 9 reps.", "You did 65 pounds for 8 and 9 reps, and 60 pounds for 8 and 7 reps.")
        self.refuses(history("all", previous=[one(60, 8)]), "No, you did incline dumbbell press today. Last time, 60 pounds for 8 reps.")
        self.refuses(MIXED, "Today, you did two sets at 60 pounds for eight and nine reps, and two sets at 65 pounds, both for eight reps.")
        self.refuses(NONE, "You did 200 pounds for 5 reps on deadlift.", "Deadlift was great last time.",
                     "No, you did deadlifts last time.", "I don't know. You did deadlifts last time.", "No.", "I have no record of incline dumbbell press.")

    def test_every_single_change_to_a_number_or_unit_is_refused(self):
        for fact in (LAST, TODAY, BOTH, MIXED):
            words = fact["sentence"].split()
            for i, word in enumerate(words):
                core = word.strip(".,")
                for wrong in ("5", "8", "9", "60", "66") if core.isdigit() else ("kilograms",) if core == "pounds" else ():
                    if wrong != core:
                        self.refuses(fact, " ".join(words[:i] + [word.replace(core, wrong)] + words[i + 1:]))

    def test_sessions_and_sets_cannot_trade_places(self):
        sets = [(60, 8), (65, 7), (70, 5)]
        fact = history("current", current=[one(*s) for s in sets])
        for weights in itertools.permutations([60, 65, 70]):
            line = "Today you did " + ", ".join(f"{w} pounds for {r} reps" for w, (_, r) in zip(weights, sets)) + "."
            self.assertEqual(verify.check(line, [fact])[0], weights == (60, 65, 70), line)

    def test_a_name_that_could_be_another_exercise_is_refused(self):
        fact = history("previous", previous=[one(60, 8)], names=(PRESS, "incline bench press"))
        self.refuses(fact, "Last time on incline press, 60 pounds for 8 reps.")
        self.accepts(LAST, "Last time on incline press, 60 pounds for 8 and 7 reps.")

    def test_an_empty_today_must_be_said_when_it_was_asked(self):
        asked = history("all", previous=[one(60, 8)])
        line = "Last time, you did 60 pounds for 8 reps."
        self.refuses(asked, line)
        self.accepts(history("all", previous=[one(60, 8)], may_omit_empty=True), line)
        self.accepts(asked, "You have nothing saved for today, but last time you did 60 pounds for 8 reps.")


def record(new=False, today=False, asked_new=False, best=one(70, 5), exercise=PRESS):
    result = {"exercise": exercise, "found": best is not None, "set": best, "new": new, "today": today, "asked_new": asked_new}
    return {"kind": "record", "sentence": sentences.record(result), "names": [PRESS, ROWS], **result}


class Records(Case):
    def test_supported_wording(self):
        self.accepts(record(), record()["sentence"], "Your best on incline dumbbell press is 70 pounds for 5 reps.")
        self.refuses(record(), "Your heaviest is 70 pounds.")  # the reps are part of the answer
        self.accepts(record(new=True, today=True, asked_new=True), "Yes! 70 pounds for 5 reps is a new record.")
        self.accepts(record(asked_new=True), "No, you didn't break a record today. Your heaviest is still 70 pounds for 5 reps.")
        self.accepts(record(best=None), "I don't have any record of incline press.")
        self.refuses(record(best=None), "I don't have any record of that.")

    def test_invented_and_denied_records_are_refused(self):
        self.refuses(record(), "Yes, a new record, 70 pounds for 5 reps.", "You set a record of 70 pounds for 5 reps.", "Your record is 75 pounds for 5 reps.",
                     "Your record is 70 pounds for 8 reps.", "Your record is 70 kilograms.", "Your record on barbell rows is 70 pounds.",
                     "70 pounds for 5 reps.", "Your record today is 70 pounds.", "Your record is not 70 pounds.", "I have no record of that.")
        self.refuses(record(new=True, today=True, asked_new=True), "No, not a new record. Your heaviest is 70 pounds.")
        self.refuses(record(best=None), "Your record is 70 pounds.", "Great job.", "No, you did a record.")


def short(fact, name_it=False, open_=False):
    """As the engine builds it. open_: the question did not say the time, or that it asks for the record."""
    if fact["kind"] == "history":
        return {**fact, "must_name": name_it, "must_date": open_, "say": sentences.short_history(fact, name_it, open_)}
    return {**fact, "must_name": name_it, "must_word": open_, "say": sentences.short_record(fact, name_it, open_)}


class Short(Case):
    """Brief answers, but nothing the question left open may be missing."""

    def test_what_is_said(self):
        empty_today = history("all", previous=[one(60, 8)])
        machine = history("previous", previous=[one(90, 10, basis="total")], exercise="leg press", names=["leg press"])
        barbell = history("previous", previous=[one(135, 5, basis="total")], exercise="barbell squat", names=["barbell squat"])
        for fact, name_it, open_, said in (
                (LAST, False, False, "60 pounds per hand, 8 and 7 reps."), (LAST, False, True, "Last time: 60 pounds per hand, 8 and 7 reps."),
                (LAST, True, False, "On incline dumbbell press: 60 pounds per hand, 8 and 7 reps."),
                (LAST, True, True, "Last time on incline dumbbell press: 60 pounds per hand, 8 and 7 reps."),
                (BOTH, False, False, "Today: 65 pounds per hand, 8 and 9 reps. Last time: 60 pounds per hand, 8 and 7 reps."),
                (NONE, False, False, "Nothing recorded for deadlift."), (empty_today, False, False, "Nothing saved today. Last time: 60 pounds per hand, 8 reps."),
                ({**empty_today, "may_omit_empty": True}, False, True, "Last time: 60 pounds per hand, 8 reps."),
                (history("previous", current=[one(60, 8)]), False, False, "No earlier session."),
                (machine, False, False, "90 pounds in total, 10 reps."), (barbell, False, False, "135 pounds, 5 reps."),
                (record(), False, False, "70 pounds per hand, 5 reps."), (record(), False, True, "Your heaviest is 70 pounds per hand, 5 reps."),
                (record(), True, False, "Your heaviest on incline dumbbell press is 70 pounds per hand, 5 reps."),
                (record(new=True, today=True, asked_new=True), False, True, "Yes, a new record. 70 pounds per hand, 5 reps."),
                (record(asked_new=True), False, True, "No new record. Your heaviest is 70 pounds per hand, 5 reps."),
                (record(best=None), False, False, "Nothing recorded for incline dumbbell press.")):
            fact = short(fact, name_it, open_)
            self.assertEqual(fact["say"], said)
            self.accepts(fact, said, said.replace(".", " okay.", 1))  # the second is not an exact match, so the reader must understand it

    def test_natural_short_wording_is_accepted(self):
        self.accepts(short(LAST), "Sixty pounds per hand. Eight and seven reps.", "Sixty pounds per hand for eight, then seven reps.", "You did 60 pounds per hand, 8 and 7 reps.")
        self.accepts(short(record()), "Seventy pounds per hand, five reps.", "Seventy pounds per hand for five reps.")
        self.accepts(short(NONE), "Nothing recorded for deadlifts.", "No record for deadlift yet.")

    def test_shortening_never_drops_or_changes_a_fact(self):
        self.refuses(short(LAST), "Sixty pounds, eight and seven reps.", "Sixty pounds per hand.", "Eight and seven reps.", "Sixty pounds per hand, eight reps.",
                     "Sixty pounds per hand, seven and eight reps.", "Sixty five pounds per hand, eight and seven reps.", "Sixty kilograms per hand, eight and seven reps.",
                     "Sixty pounds in total, eight and seven reps.", "Not sixty pounds per hand, eight and seven reps.", "Sixty pounds per hand, eight and seven reps. Nice progress!",
                     "Today: sixty pounds per hand, eight and seven reps.", "Sixty pounds per hand, eight and seven reps, a record.")
        self.refuses(short(LAST, open_=True), "Sixty pounds per hand, eight and seven reps.")
        self.refuses(short(LAST, name_it=True), "Sixty pounds per hand, eight and seven reps.", "On press: sixty pounds per hand, eight and seven reps.")
        self.refuses(short(record()), "Seventy pounds, five reps.", "Seventy pounds per hand.", "Seventy pounds per hand, eight reps.", "A new record, seventy pounds per hand, five reps.")
        self.refuses(short(record(), open_=True), "Seventy pounds per hand, five reps.")
        self.refuses(short(record(new=True, today=True, asked_new=True), open_=True), "Your heaviest is seventy pounds per hand, five reps.")
        self.refuses(short(record(asked_new=True), open_=True), "Your heaviest is seventy pounds per hand, five reps.")
        self.refuses(short(NONE), "Nothing recorded.", "Something recorded for deadlift.", "Nothing recorded for incline press.")

    def test_two_ways_of_counting_are_only_said_in_the_applications_words(self):
        fact = short(history("previous", previous=[one(60, 8), one(120, 5, basis="total")]))
        self.accepts(fact, fact["say"])
        self.refuses(fact, "60 pounds in total, 8 reps, then 120 pounds per hand, 5 reps.", "60 pounds per hand for 8 reps, then 120 pounds in total for 5 reps.")


class Rest(Case):
    def test_the_time_left_must_be_the_applications(self):
        fact = {"kind": "rest", "seconds": 90, "sentence": sentences.rest(90)}
        self.accepts(fact, fact["sentence"], "You have about a minute and 30 seconds left.".replace("a minute", "one minute"), "90 seconds to go.".replace("to go", "left"))
        self.refuses(fact, "About 60 seconds left.", "You have 90 pounds left.", "No timer is running.", "90 seconds left, then 8 reps.")
        started = {"kind": "rest", "seconds": 5, "sentence": sentences.timer(5)}
        self.accepts(started, "5-second rest timer, starting now.", "Rest timer, five seconds.")  # the first is from a live run
        self.refuses(started, "15-second rest timer, starting now.", "Rest timer, starting now.", "Five minute rest timer, starting now.")
        idle = {"kind": "rest", "seconds": None, "sentence": sentences.rest(None)}
        self.accepts(idle, idle["sentence"], "There is no timer running.")
        self.refuses(idle, "About 30 seconds left.", "The timer is running.")


class Confirm(Case):
    def test_a_question_about_the_right_set_in_any_natural_wording(self):
        fact = {"kind": "confirm", "set": {"exercise": "barbell curl", **one(50, 8, basis="total")}, "names": [PRESS, "barbell curl"]}
        fact["sentence"] = sentences.confirm(fact["set"])
        self.accepts(fact, fact["sentence"], "Was it 50 pounds? Eight reps?",  # the first is what Gemini said live, as recognized
                     "Was that fifty pounds for eight reps?", "Did you do 50 pounds for 8 reps on barbell curls?", "Just checking, okay, 50 pounds, 8 reps, right?".replace("Just checking, okay", "Just to double check"))
        self.refuses(fact, "It was 50 pounds, 8 reps.", "50 pounds, 8 reps.", "Was it 15 pounds, 8 reps?", "Was it 50 pounds, 9 reps?", "Was it 50 kilograms, 8 reps?",
                     "Was it 50 pounds?", "Was it 8 reps?", "Was it 50 pounds per hand, 8 reps?", "Was it not 50 pounds, 8 reps?", "Was it 50 pounds, 8 reps? That is a new record!",
                     "Was it 50 pounds, 8 reps on incline press?", "Was it 50 pounds, 8 reps, or 60 pounds?", "Was it 50 pounds, 8 reps? Saved!", "Was it a good set?")


class ReadBack(unittest.TestCase):
    def test_only_the_set_itself_may_be_said(self):
        item = {"exercise": "incline dumbbell press", "weight": 60, "unit": "lb", "reps": 10, "load_basis": "per_hand"}
        fact = {"kind": "set", "set": item, "must_name": False, "names": ["incline dumbbell press"], "sentence": "60 pounds per hand, 10 reps."}
        for heard in ("Sixty pounds per hand, ten reps.", "60 pounds each hand for 10 reps.", "Incline dumbbell press, 60 pounds per hand, 10 reps.", "Inclined dumbbell press, 60 pounds per hand, 10 reps."):
            self.assertTrue(verify.check(heard, [fact])[0], heard)
        for heard in ("Sixteen pounds per hand, ten reps.", "Declined dumbbell press, 60 pounds per hand, 10 reps.", "60 pounds, 10 reps.", "60 pounds per hand.", "60 pounds per hand, 12 reps.", "Saved, 60 pounds per hand, 10 reps.", "Logged 60 pounds per hand, 10 reps.",
                      "A new record, 60 pounds per hand, 10 reps.", "Was it 60 pounds per hand, 10 reps?", "60 kilograms per hand, 10 reps.", "Last time 60 pounds per hand, 10 reps.", ""):
            self.assertFalse(verify.check(heard, [fact])[0], heard)
        self.assertFalse(verify.check("60 pounds per hand, 10 reps.", [{**fact, "must_name": True, "sentence": "Incline dumbbell press, 60 pounds per hand, 10 reps."}])[0])


class Chat(unittest.TestCase):
    def test_questions_about_the_users_lifting_are_never_streamed(self):
        for said in ("What is my max?", "How heavy did I go?", "Was that my heaviest?", "How did I do last week?", "Am I getting stronger?", "How did my training go?"):
            self.assertTrue(rules.is_factual(said), said)
        for said in ("How was your day?", "What did I tell you about my boss?", "How are you?", "Tell me a story.", "I had a rough day at work."):
            self.assertFalse(rules.is_factual(said), said)

    def test_claims_about_the_users_lifting_are_noticed_without_units(self):
        for said in ("You did sixty for eight.", "Last time, you hit seventy.", "Your heaviest was seventy.", "You went heavier than last time.", "Your best is still seventy.",
                     "You crushed it with 75 last time."):
            self.assertTrue(rules.claims_workout(said), said)
        for said in ("You did two shifts in a row, no wonder.", "Do your best.", "They shared 1 radio for 30 years.", "You got this.", "Last time I heard that joke, 3 people laughed."):
            self.assertFalse(rules.claims_workout(said), said)


class Intent(unittest.TestCase):
    def test_explicit_save_requests(self):
        for said in ("Save that set.", "Okay, save it please.", "Can you save that one?", "Log that.", "I did it, so write that down.", "Please record my incline set.",
                     "Keep that one.", "Log incline press, sixty pounds for eight.", "Save both sets.", "I want to save that."):
            self.assertTrue(rules.save_request(said), said)
        for said in ("Did you save that?", "Don't save that.", "No need to log it.", "That is a record.", "I will save it for later.", "Keep it up.", "Keep it light.",
                     "If I finish, save it.", "My coach told me to save my energy.", "I saved it.", "That was my record set."):
            self.assertFalse(rules.save_request(said), said)

    def test_a_save_of_something_earlier_is_not_a_new_report(self):
        for said in ("Save that set.", "Save the set I just did.", "Save that one, and tell me a joke."):
            self.assertTrue(rules.saves_earlier_set(said), said)
        for said in ("Another set, same weight, save it.", "I finished my curls, save it.", "Save that as sixty five pounds."):
            self.assertFalse(rules.saves_earlier_set(said), said)

    def test_what_else_wants_an_answer(self):
        for said in ("Save that set. How are you?", "Save that and tell me a joke.", "I did rows, forty for ten. What did I lift last time?",
                     "Save that set. My day at the office was awful."):
            self.assertTrue(rules.wants_reply(said), said)
        for said in ("Save that set.", "Can you save that set?", "I finished incline press, sixty pounds for eight reps.", "Actually it was sixty five.",
                     "Incline press, 62.5 pounds for eight reps. Save it."):
            self.assertFalse(rules.wants_reply(said), said)

    def test_only_the_users_own_finished_set_counts(self):
        self.assertEqual(rules.numbers(rules.own_report("I did sixty for eight and I am going up to seventy next.")), [60, 8])
        for said in ("My friend did ninety pounds for five.", "He just did ninety for five.", "If I did ninety pounds that would be a record.",
                     "Last week I did ninety pounds for five.", "Someone said \"I did ninety for five\".", "I might try ninety for five.", "I used to hit ninety for five."):
            self.assertEqual(rules.numbers(rules.own_report(said)), [], said)

    def test_news_and_changes_are_told_apart(self):
        for said in ("I did barbell curls, fifty pounds for eight.", "Same weight, nine reps this time.", "Another set, same weight, same reps.", "I think I did rows, fifty pounds for eight reps.",
                     "Finished sixty for eight."):
            self.assertTrue(rules.new_report(said), said)
        for said in ("Actually it was sixty five.", "Sorry, I did sixty five for nine.", "I did nine reps, not eight.", "It was sixty five for nine.", "Change that to sixty for nine.", "No, I did sixty for nine.",
                     "The first set should be sixty for nine.", "I meant sixty for nine.", "I might do sixty for nine.", "My friend did sixty for nine.", "Nine reps."):
            self.assertFalse(rules.new_report(said), said)

    def test_doubt_and_big_numbers(self):
        for said in ("I may have done eight.", "It was about sixty pounds.", "Maybe nine reps.", "I think it was seventy."):
            self.assertTrue(rules.unsure(said), said)
        self.assertFalse(rules.unsure("I did sixty pounds for eight."))
        self.assertEqual(rules.numbers("one hundred thirty five pounds for five"), [135, 5])
        self.assertEqual(rules.numbers("two hundred and five for one hundred"), [205, 100])


if __name__ == "__main__":
    unittest.main()
