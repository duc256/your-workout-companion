"""Records, operations and sign-in, without a server."""
import unittest

from tests.support import TempDatabase
from ywc import auth, fixtures, sentences
from ywc import db as database
from ywc import text as rules
from ywc.operations import Operations
from ywc.records import Records, Rejected

PRESS = "incline dumbbell press"
SAID = "Save this set: I finished incline dumbbell press, sixty five pounds for eight reps."
ARGS = {"exercise": PRESS, "weight": 65, "unit": "lb", "reps": 8}


class Base(TempDatabase):
    def setUp(self):
        super().setUp()
        self.profile = fixtures.seed(self.db)
        self.session(self.profile, "now")
        self.records = Records(self.db, self.profile)
        self.ops = Operations(self.db, self.profile, "now")

    def log(self, uid="u1", said=SAID, args=None, ordinal=0):
        return self.ops.execute(uid, ordinal, "log_completed_set", args or ARGS, said)


class Storage(Base):
    def test_migration_repeats_safely_and_keeps_data(self):
        self.log()
        self.db.close()
        self.assertEqual((database.migrate(self.path), database.migrate(self.path)), (6, 6))
        self.db = database.connect(self.path)
        self.assertEqual(len(Records(self.db, self.profile).session_sets("now")), 1)

    def test_redelivery_writes_once_and_separate_utterances_are_separate(self):
        first, again = self.log(), self.log()
        self.assertEqual((again["duplicate"], again["sets"][0]["set_id"]), (True, first["sets"][0]["set_id"]))
        for uid in ("u2", "u3"):
            self.log(uid)
        self.assertEqual([s["set_number"] for s in self.records.session_sets("now")], [1, 2, 3])

    def test_a_failed_write_is_never_reported_as_saved_and_leaves_nothing(self):
        self.db.execute("CREATE TRIGGER full BEFORE INSERT ON applied BEGIN SELECT RAISE(ABORT, 'disk full'); END")
        result = self.log()
        self.assertEqual((result["ok"], result["saved"], result["code"]), (False, False, "save_failed"))
        self.assertEqual(self.records.session_sets("now"), [])

    def test_unknown_is_not_zero(self):
        result = self.ops.execute("u1", 0, "log_completed_set", {"exercise": PRESS, "unit": "not_said", "reps": 8}, "Incline dumbbell press, eight reps, done, save it.")
        self.assertEqual((result["sets"][0]["weight"], result["sets"][0]["record"]["reason"]), (None, "not_comparable"))


class Validation(Base):
    def refused(self, code, said=SAID, args=None, name="log_completed_set"):
        before = self.records.session_sets("now")
        result = self.ops.execute(f"bad {code} {said} {args}", 0, name, args or ARGS, said)
        self.assertEqual((result["ok"], result["code"]), (False, code), result)
        self.assertEqual(self.records.session_sets("now"), before)

    def test_plans_and_failed_attempts_are_not_completed_sets(self):
        self.refused("not_completed", "Next set I am going up to sixty five pounds on incline dumbbell press for eight.")
        self.refused("not_completed", "I could not get incline dumbbell press at sixty five pounds for eight.")

    def test_missing_or_invented_details(self):
        self.refused("unit_missing", "I did a back squat, sixty five for eight, save it.", {**ARGS, "exercise": "back squat", "unit": "not_said"})
        self.refused("number_not_said", args={**ARGS, "weight": 75})
        self.refused("number_not_said", args={**ARGS, "sets": 3})
        self.refused("exercise_missing", args={**ARGS, "exercise": "back squat"})
        self.refused("details_missing", args={"exercise": PRESS, "unit": "not_said"})
        self.refused("bad_reps", "incline dumbbell press sixty five pounds, zero reps", {**ARGS, "reps": 0})

    def test_model_cannot_supply_server_fields(self):
        for extra in ({"profile_id": "x"}, {"set_number": 9}, {"is_record": True}, {"performed_at": "2001"}):
            self.refused("bad_arguments", args={**ARGS, **extra})
        self.refused("unknown_tool", name="drop_table", args={})

    def test_fabricated_or_ambiguous_correction_changes_nothing(self):
        first = self.log()["sets"][0]["set_id"]
        self.log("u2")
        self.refused("unknown_set", "Actually it was seventy.", {"set_id": 999, "weight": 70}, "correct_set")
        self.refused("which_set", "Actually it was seventy.", {"set_id": first, "weight": 70}, "correct_set")
        self.refused("number_not_said", "Actually that was wrong.", {"set_id": first + 1, "weight": 70}, "correct_set")

    def test_timer_length_must_be_the_one_said(self):
        self.refused("bad_seconds", "Start a two minute timer.", {"seconds": 300}, "start_rest_timer")
        self.assertTrue(self.ops.execute("t", 0, "start_rest_timer", {"seconds": 120}, "Start a two minute timer.")["ok"])


class Units(Base):
    def prefer(self, unit):
        self.db.execute("UPDATE profiles SET preferred_unit=? WHERE id=?", (unit, self.profile))

    def lunge(self, uid="u"):
        return self.log(uid, "I did lunges, forty for ten, save it.", {"exercise": "lunges", "weight": 40, "unit": "not_said", "reps": 10})

    def test_the_preferred_unit_is_used_when_none_is_said(self):
        self.assertEqual(self.lunge("a")["code"], "unit_missing")
        self.prefer("kg")
        self.assertEqual(self.lunge("b")["sets"][0]["unit"], "kg")

    def test_it_asks_when_the_preference_and_the_exercise_disagree(self):
        self.prefer("kg")
        said = "I did incline dumbbell press, sixty five for eight."  # it may be a record, depending on the unit
        self.assertEqual(self.log("c", said, {**ARGS, "unit": "not_said"})["code"], "unit_missing")

    def test_the_answer_to_the_unit_question_finishes_the_save(self):
        self.lunge("a")
        self.assertIsNone(self.ops.answer_question("b", "What do you mean?"))
        self.assertIsNone(self.ops.answer_question("c", "Pounds."))  # the question waited for one utterance only
        self.assertEqual(self.ops.save_spoken("d", "Save that set.")["code"], "unit_missing")
        saved = self.ops.answer_question("e", "Pounds.")
        self.assertEqual([(s["weight"], s["unit"]) for s in saved["sets"]], [(40, "lb")])


class SeenWithGemini(Base):
    """What a live model actually did that the mock never does."""

    def test_a_shortened_name_is_the_exercise_already_on_record(self):
        said = "I finished incline press, sixty five pounds for eight reps. Log it."
        saved = self.log("a", said, {**ARGS, "exercise": "incline press"})["sets"][0]
        self.assertEqual(saved["exercise"], PRESS)
        self.assertEqual(self.records.exercise_names(), [PRESS])

    def test_a_shortened_name_on_a_follow_up_means_the_same_exercise(self):
        self.log()
        said = "Same weight, nine reps this time, save it."
        saved = self.log("b", said, {**ARGS, "exercise": "incline press", "reps": 9})["sets"][0]
        self.assertEqual((saved["exercise"], saved["reps"]), (PRESS, 9))

    def test_a_different_movement_is_not_merged(self):
        self.records.ensure_exercise("incline bench press")
        said = "I finished bench press, sixty five pounds for eight reps. Log it."
        self.assertEqual(self.log("a", said, {**ARGS, "exercise": "bench press"})["sets"][0]["exercise"], "bench press")

    def test_unchanged_fields_in_a_correction_are_accepted(self):
        first = self.log()["sets"][0]
        args = {"set_id": first["set_id"], "weight": 70, "reps": 8, "unit": "lb", "load_basis": "per_hand"}
        self.assertEqual(self.ops.execute("b", 0, "correct_set", args, "Actually it was seventy.")["set"]["weight"], 70)
        changed = self.ops.execute("c", 0, "correct_set", {**args, "weight": 70, "reps": 12}, "Actually it was seventy.")
        self.assertEqual(changed["code"], "number_not_said")


class Machines(Base):
    def pulldown(self, uid, said, **extra):
        return self.log(uid, said, {"exercise": "cable pulldown", "weight": 70, "unit": "lb", "reps": 8, **extra})

    def test_it_asks_once_how_a_machine_is_counted_then_remembers(self):
        said = "I did cable pulldown, seventy pounds for eight, save it."
        first = self.pulldown("a", said, load_basis="total")  # the model's guess is ignored
        self.assertEqual((first["sets"][0]["load_basis"], first["ask"]), ("unspecified", "basis_not_said"))
        fixed = self.ops.answer_question("b", "Per side.")
        self.assertEqual(fixed["set"]["load_basis"], "per_hand")
        again = self.pulldown("c", said)
        self.assertEqual((again["sets"][0]["load_basis"], again["ask"]), ("per_hand", None))

    def test_the_answer_must_be_what_was_said(self):
        first = self.pulldown("a", "I did cable pulldown, seventy pounds for eight, save it.")["sets"][0]
        result = self.ops.execute("b", 0, "correct_set", {"set_id": first["set_id"], "load_basis": "total"}, "Per side.")
        self.assertEqual(result["code"], "basis_not_said")


class Chat(unittest.TestCase):
    def test_stories_may_use_numbers_but_not_claim_your_training(self):
        for said in ("Two friends walk into a gym.", "He waited three years, then the dog came home.", "She saved the cat at 2 in the morning."):
            self.assertFalse(rules.claims_workout(said), said)
        for said in ("You lifted a lot today.", "That is a new record!", "I saved it for you.", "Nice, 8 reps.", "90 pounds is heavy."):
            self.assertTrue(rules.claims_workout(said), said)


class Tone(unittest.TestCase):
    def test_the_day_is_only_what_the_user_states(self):
        self.assertEqual(rules.effort("I am going for a PR today."), "pr")
        self.assertEqual(rules.effort("Light day today."), "light")
        for said in ("I am not going for a PR.", "Was that going for a record?", "That felt heavy."):
            self.assertIsNone(rules.effort(said), said)


class Candidates(Base):
    """What was said stays with the call; only a request or a clear record makes it a row."""

    def report(self, uid, said, weight, reps, unit="lb", **extra):
        return self.log(uid, said, {"exercise": PRESS, "weight": weight, "unit": unit, "reps": reps, **extra})

    def rows(self):
        return [(s["weight"], s["reps"], s["revision"]) for s in self.records.session_sets("now")]

    def test_an_ordinary_set_is_kept_out_of_history_and_records_until_asked(self):
        for uid, weight, words in (("a", 60, "sixty"), ("b", 55, "fifty five")):
            result = self.report(uid, f"I finished incline press, {words} pounds for eight.", weight, 8)
            self.assertEqual((result["ok"], result["saved"], self.rows()), (True, False, []))
        self.assertEqual(self.records.history("now", PRESS, "current")["current"], [])
        self.assertEqual([r["weight"] for r in self.records.records_held()], [60])
        saved = self.ops.save_spoken("c", "Save that set.")
        self.assertEqual((saved["saved"], self.rows()), (True, [(55, 8, 1)]))
        self.assertTrue(self.ops.save_spoken("d", "Save that set.")["already"])
        self.assertEqual(self.ops.save_spoken("e", "Save all those sets.")["sets"][0]["weight"], 60)
        self.assertEqual(len(self.rows()), 2)

    def test_redelivery_keeps_one_candidate(self):
        for _ in range(2):
            self.report("a", "I finished incline press, sixty pounds for eight.", 60, 8)
        self.assertEqual(len(self.ops.save_spoken("b", "Save all those sets.")["sets"]), 1)
        self.assertTrue(self.ops.save_spoken("b", "Save all those sets.")["duplicate"])
        self.assertEqual(len(self.rows()), 1)

    def test_a_clear_record_saves_itself_and_a_mere_claim_does_not(self):
        claim = self.report("a", "I just hit a record on incline press, sixty pounds for ten!", 60, 10)
        self.assertEqual((claim["saved"], self.rows()), (False, []))
        real = self.report("b", "I just did incline press, sixty five pounds for one.", 65, 1)
        self.assertEqual((real["sets"][0]["record"]["is_record"], self.rows()), (True, [(65, 1, 1)]))
        kilos = self.report("c", "I just did incline press, twenty nine kilos for five.", 29, 5, unit="kg")  # 63.9 lb
        self.assertFalse(kilos["saved"])

    def test_what_is_never_saved_by_itself(self):
        self.assertTrue(self.report("total", "I did incline press, ninety pounds in total, for five.", 90, 5)["candidate"])
        for uid, said in (("doubt", "I think I did incline press, ninety pounds for five."), ("bare", "Incline press, ninety pounds for five.")):
            self.assertEqual(self.report(uid, said, 90, 5)["code"], "unsure_save", said)  # it could be a record, so it asks
        for uid, said in (("plan", "I am going to do ninety pounds for five on incline press."), ("friend", "My friend did incline press, ninety pounds for five."),
                          ("if", "If I did ninety pounds for five on incline press I would cry."), ("old", "Last week I did incline press, ninety pounds for five.")):
            self.assertEqual(self.report(uid, said, 90, 5)["code"], "not_completed", said)
        self.assertEqual(self.rows(), [])

    def test_the_first_set_of_an_exercise_is_a_record_and_the_next_ordinary_one_is_not(self):
        curl = {"exercise": "barbell curl", "weight": 40, "unit": "lb", "reps": 10}
        first = self.log("a", "I finished barbell curl, forty pounds for ten.", curl)
        self.assertEqual((first["saved"], first["sets"][0]["record"]["kind"]), (True, "first_set"))
        self.assertTrue(self.log("b", "I finished barbell curl, forty pounds for ten.", curl)["candidate"])
        machine = self.log("c", "I finished leg extension, ninety pounds for five.", {**curl, "exercise": "leg extension", "weight": 90, "reps": 5})
        self.assertEqual((machine["saved"], machine["ask"]), (True, "basis_not_said"))
        self.assertTrue(self.ops.answer_question("d", "In total.")["set"]["record"]["is_record"])
        asked = self.log("e", "I think I did barbell rows, fifty pounds for five.", {**curl, "exercise": "barbell rows", "weight": 50, "reps": 5})
        self.assertEqual((asked["code"], len(self.rows())), ("unsure_save", 2))
        self.assertTrue(self.ops.answer_question("f", "No.")["candidate"])
        self.assertEqual(len(self.rows()), 2)

    def test_a_plan_after_a_set_does_not_lend_its_number(self):
        said = "I did incline press, sixty pounds for eight, and I am going up to seventy next."
        self.assertEqual(self.report("a", said, 70, 8)["code"], "number_not_said")

    def test_correcting_an_unsaved_set_changes_only_what_is_kept(self):
        self.report("a", "I finished incline press, sixty pounds for eight.", 60, 8)
        fixed = self.ops.execute("b", 0, "correct_set", {"weight": 55}, "Actually it was fifty five.")
        self.assertEqual((fixed["candidate"], self.rows()), (True, []))
        record = self.ops.execute("b2", 0, "correct_set", {"weight": 65}, "Sorry, it was sixty five.")
        self.assertEqual((record["code"], record["confirm"]["weight"], self.rows()), ("unsure_save", 65, []))
        self.assertEqual(self.ops.answer_question("c", "Yes.")["sets"][0]["weight"], 65)
        self.ops.execute("d", 0, "correct_set", {"weight": 70}, "Actually it was seventy.")
        self.assertEqual(self.rows(), [(70, 8, 2)])

    def test_a_stale_set_id_does_not_change_the_wrong_set(self):
        saved = self.report("a", "I finished incline press, sixty pounds for eight, save it.", 60, 8)["sets"][0]["set_id"]
        self.report("b", "I finished incline press, fifty pounds for ten.", 50, 10)
        self.ops.execute("c", 0, "correct_set", {"set_id": saved, "weight": 55}, "Actually it was fifty five.")
        self.assertEqual(self.rows(), [(60, 8, 1)])
        self.assertEqual(self.ops.execute("d", 0, "correct_set", {"weight": 40}, "My first incline set was forty.")["code"], "which_set")

    def test_an_unclear_save_asks_and_the_answer_settles_it(self):
        self.records.log_sets("now", "rows", 50, "lb", reps=10)
        two = "I did incline press, sixty pounds for eight, and rows, fifty pounds for ten."
        self.log("a", two, {"exercise": PRESS, "weight": 60, "unit": "lb", "reps": 8})
        self.log("a", two, {"exercise": "rows", "weight": 50, "unit": "lb", "reps": 10}, ordinal=1)
        self.assertEqual(self.ops.save_spoken("b", "Save that set.")["code"], "which_set")
        self.assertEqual(self.ops.answer_question("c", "The rows.")["sets"][0]["exercise"], "rows")
        self.assertEqual(self.ops.save_spoken("d", "Save my curls.")["code"], "which_set")
        self.assertEqual(self.ops.save_spoken("e", "Save my incline set.")["sets"][0]["exercise"], PRESS)
        self.assertEqual(len(self.rows()), 3)

    def test_a_possible_record_is_kept_apart_until_it_is_confirmed(self):
        self.records.log_sets("now", "barbell curl", 40, "lb", reps=10)
        sure = ("I think I did barbell curls, fifty pounds for eight reps.", {"exercise": "barbell curl", "weight": 50, "unit": "lb", "reps": 8})
        for n, reply in enumerate(("No.", "What a day, honestly.")):
            before = len(self.rows())
            self.assertEqual(self.log(f"q{n}", *sure)["code"], "unsure_save")
            result = self.ops.answer_question(f"r{n}", reply)
            self.assertTrue(result is None or result["candidate"])
            self.assertIsNone(self.ops.answer_question(f"late{n}", "Yes."))  # the question is over
            self.assertEqual((len(self.rows()), [r["weight"] for r in self.records.records_held() if r["exercise"] == "barbell curl"]), (before, [40]))
        self.assertEqual(self.log("q", *sure)["code"], "unsure_save")
        self.assertTrue(self.ops.answer_question("r", "Yes.")["sets"][0]["record"]["is_record"])

    def test_a_new_set_never_overwrites_an_earlier_one_even_if_the_model_calls_it_a_correction(self):
        curl = {"exercise": "barbell curl", "weight": 40, "unit": "lb", "reps": 10}
        self.log("a", "I finished barbell curls, forty pounds for ten reps.", curl)
        def change(uid, said, **args):
            return self.ops.execute(uid, 0, "correct_set", args, said)
        asked = change("live", "I think I did barbell curls, fifty pounds for eight reps.", weight=50, unit="lb", reps=8)  # as Gemini did
        self.assertEqual((asked["code"], asked["confirm"]["weight"], len(self.rows())), ("unsure_save", 50, 1))
        self.assertEqual(self.ops.answer_question("yes", "Yeah, keep it.")["sets"][0]["weight"], 50)
        self.assertTrue(change("b", "Just finished thirty pounds for twelve reps.", weight=30, unit="lb", reps=12)["candidate"])
        self.assertTrue(change("c", "Same weight, nine reps this time.", reps=9)["candidate"])
        self.assertEqual([(r["weight"], r["reps"]) for r in self.records.session_sets("now")], [(40, 10), (50, 8)])  # nothing changed
        self.assertEqual([(c["weight"], c["reps"]) for c in self.ops._load()["sets"]], [(30, 12), (30, 9)])
        self.assertTrue(change("d", "I did barbell curls, sixty pounds for five reps.", weight=60, unit="lb", reps=5)["saved"])
        self.assertEqual(len(self.rows()), 3)
        self.assertEqual(change("e", "I did leg press, ninety pounds for five reps.", weight=90, unit="lb", reps=5)["code"], "exercise_missing")
        self.assertEqual(change("f", "Actually it was sixty five.", weight=65)["set"]["weight"], 65)  # a real correction still works
        self.assertEqual(len(self.rows()), 3)

    def test_both_calls_for_one_sentence_count_once(self):
        said = "I did incline press, fifty pounds for eight reps."
        self.log("x", said, {"exercise": "incline dumbbell press", "weight": 50, "unit": "lb", "reps": 8})
        self.assertTrue(self.ops.execute("x", 1, "correct_set", {"weight": 50, "reps": 8}, said)["candidate"])
        self.assertEqual(len(self.ops._load()["sets"]), 1)

    def test_when_the_question_itself_names_the_exercise(self):
        self.records.log_sets("now", "incline dumbbell press", 60, "lb", reps=8)
        asks = lambda said: self.ops.question_names(said, "incline dumbbell press")  # noqa: E731
        self.assertTrue(asks("What did I lift last time on incline press?"))
        self.assertFalse(asks("What did I lift last time?"))
        self.assertFalse(asks("What is my heaviest press?"))
        self.records.log_sets("now", "incline barbell press", 90, "lb", reps=8)
        self.assertFalse(asks("What did I lift last time on incline press?"))
        self.assertTrue(asks("What did I lift last time on incline dumbbell press?"))

    def test_nothing_to_save_is_said(self):
        self.assertEqual(self.ops.save_spoken("a", "Save that set.")["code"], "nothing_to_save")

    def test_doubt_is_never_stored_silently_or_as_a_record(self):
        plain = self.report("a", "I think I did incline press, fifty pounds for eight, save it.", 50, 8)
        self.assertEqual((plain["saved"], plain["best_guess"]), (True, True))
        heavy = self.report("b", "I think I did incline press, ninety pounds for eight, save it.", 90, 8)
        self.assertEqual((heavy["ok"], heavy["code"], len(self.rows())), (False, "unsure_save", 1))
        self.assertTrue(self.ops.answer_question("c", "Yes.")["sets"][0]["record"]["is_record"])
        self.assertEqual(self.ops.execute("d", 0, "correct_set", {"weight": 95}, "I think it was ninety five.")["code"], "unsure_change")
        self.assertEqual(self.rows()[-1], (90, 8, 1))

    def test_a_failed_save_keeps_the_set_for_another_try(self):
        self.report("a", "I finished incline press, sixty pounds for eight.", 60, 8)
        self.db.execute("CREATE TRIGGER full BEFORE INSERT ON sets BEGIN SELECT RAISE(ABORT, 'disk full'); END")
        self.assertEqual((self.ops.save_spoken("b", "Save that set.")["code"], self.rows()), ("save_failed", []))
        self.db.execute("DROP TRIGGER full")
        self.assertTrue(self.ops.save_spoken("b", "Save that set.")["saved"])

    def test_candidates_stay_with_their_profile_and_call(self):
        self.report("a", "I finished incline press, sixty pounds for eight.", 60, 8)
        other = auth.create_profile(self.db)
        self.session(other, "theirs")
        self.session(self.profile, "later")
        for profile, session in ((other, "theirs"), (self.profile, "later"), (other, "now")):
            self.assertFalse(Operations(self.db, profile, session).save_spoken("x", "Save that set.")["ok"])

    def test_record_questions_use_saved_sets_only(self):
        self.report("a", "I think I did incline press, ninety pounds for five.", 90, 5)
        asked = self.ops.execute("b", 0, "get_personal_record", {"exercise": "incline press"}, "Did I hit a record on incline press?")
        self.assertEqual((asked["set"]["weight"], asked["new"], asked["asked_new"]), (60, False, True))
        none = self.ops.execute("c", 0, "get_personal_record", {"exercise": "deadlift"}, "What is my best deadlift?")
        self.assertFalse(none["found"])


class PersonalRecords(Base):
    def test_correction_recomputes_later_records_of_the_same_kind(self):
        a = self.records.log_sets("now", PRESS, 65, "lb", reps=8)[0]
        b = self.records.log_sets("now", PRESS, 70, "lb", reps=8)[0]
        self.assertTrue(self.records.personal_record(b)["is_record"])
        changed = self.records.correct_set(a, weight=75)
        self.assertEqual([(c["set_id"], c["record"]["is_record"]) for c in changed], [(b, False)])
        self.records.correct_set(a, weight=55)
        self.assertTrue(self.records.personal_record(b)["is_record"])

    def test_only_a_heavier_weight_is_a_record_even_for_one_rep(self):
        more_reps = self.records.log_sets("now", PRESS, 60, "lb", reps=12)[0]
        single = self.records.log_sets("now", PRESS, 65, "lb", reps=1)[0]
        self.records.log_sets("now", PRESS, 65, "lb", reps=8)
        self.assertFalse(self.records.personal_record(more_reps)["is_record"])
        self.assertTrue(self.records.personal_record(single)["is_record"])
        self.assertEqual([r["set_id"] for r in self.records.records_held()], [single])

    def test_units_are_compared_and_load_bases_are_not_mixed(self):
        same = self.records.log_sets("now", PRESS, 27.22, "kg", reps=8)[0]  # 60 lb
        self.assertFalse(self.records.personal_record(same)["is_record"])
        total = self.records.log_sets("now", PRESS, 200, "lb", load_basis="total", reps=5)[0]
        self.assertEqual(self.records.personal_record(total)["reason"], "first_comparable_set")
        self.records.log_sets("now", "lunge", 50, "lb", reps=8)
        unknown = self.records.log_sets("now", "lunge", 90, "lb", reps=8)[0]
        self.assertEqual(self.records.personal_record(unknown)["reason"], "not_comparable")


class History(Base):
    def test_sessions_are_told_apart(self):
        self.records.log_sets("now", PRESS, 65, "lb", reps=8)
        self.records.log_sets("now", PRESS, 65, "lb", reps=9)
        result = self.records.history("now", PRESS)
        self.assertEqual([(s["weight"], s["reps"]) for s in result["current"]], [(65, 8), (65, 9)])
        self.assertEqual([(s["weight"], s["reps"]) for s in result["previous"]["sets"]], [(60, 8), (60, 7)])
        spoken = sentences.history(result)
        self.assertNotIn("65 pounds, 7", spoken)
        self.assertIn("I have no record of back squat.", sentences.history(self.records.history("now", "back squat")))

    def test_another_profile_sees_and_changes_nothing(self):
        mine = self.records.log_sets("now", PRESS, 65, "lb", reps=8)[0]
        other = auth.create_profile(self.db)
        self.session(other, "theirs")
        ops = Operations(self.db, other, "theirs")
        self.assertFalse(ops.records.history("theirs", PRESS)["found"])
        self.assertEqual(ops.records.session_sets("now"), [])
        with self.assertRaises(Rejected):
            ops.records.describe(mine)
        self.assertEqual(ops.execute("u", 0, "correct_set", {"set_id": mine, "weight": 5}, "Actually five.")["code"], "unknown_set")
        self.assertEqual(self.records.describe(mine)["revision"], 1)


class Spoken(unittest.TestCase):
    def test_earlier_failures_stay_fixed(self):
        wanted = "65 pounds, 9 reps."
        self.assertTrue(rules.matches("sixty-five pounds, nine reps", wanted))
        for wrong in ("65 pounds for $9", "$65, 9 reps", "65 kilograms, 9 reps", "65 pounds, 9 reps. New record!"):
            self.assertFalse(rules.matches(wrong, wanted), wrong)
        self.assertTrue(rules.needs_grounding("That is a new record for you!"))


class SignIn(TempDatabase):
    def test_codes_work_once_and_expire_and_tokens_can_be_revoked(self):
        profile = auth.create_profile(self.db)
        code = auth.new_code(self.db, profile)
        device = auth.enroll(self.db, code, "d")
        self.assertIsNone(auth.enroll(self.db, code, "d"))
        self.assertIsNone(auth.enroll(self.db, auth.new_code(self.db, profile, clock=lambda: 0), "d"))
        header = f"Bearer {device['token']}"
        self.assertEqual(auth.device_for(self.db, header)["profile_id"], profile)
        stored = str([tuple(r) for r in self.db.execute("SELECT * FROM devices")])
        self.assertNotIn(device["token"], stored)
        auth.revoke(self.db, device["device_id"])
        self.assertIsNone(auth.device_for(self.db, header))
