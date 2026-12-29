"""The only way model tool calls reach records. Arguments are untrusted.

Numbers, units and exercises must be traceable to what was said, to the previous
set of this call, or to the record. Profile, session, set numbers, timestamps,
idempotency keys and record status never come from the model.

A reported set is first a candidate: kept with the call (sessions.pending), never in
the sets table, so history and records cannot see it. It becomes a row when the user
asks to save it, or when it is clearly a new record. Nothing here asks for permission.
"""
import json
import re
import time
from datetime import datetime, timezone

from . import db as database
from . import text as rules
from .records import Records, Rejected, normalize_exercise


def _schema(required=(), **properties):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


_NUMBER, _INTEGER, _STRING = {"type": "number"}, {"type": "integer"}, {"type": "string"}
_BASIS = {"type": "string", "enum": ["per_hand", "total", "unspecified"]}
TOOLS = {
    "log_completed_set": ("Report a set the user says they ALREADY completed. The app decides whether it is saved. Never for plans, failed attempts, "
                          "stories, or other people's lifts. Omit anything not said. If the user is unsure of a number, give their best figure. "
                          "unit is what was said, or not_said. For identical sets reported together, call once with sets.",
                          _schema(["exercise", "unit"], exercise=_STRING, weight=_NUMBER, unit={"type": "string", "enum": ["lb", "kg", "not_said"]},
                                  load_basis=_BASIS, reps=_INTEGER, sets=_INTEGER)),
    "correct_set": ("Change a set the user already told you about, saved or not. Give only what changes. Omit set_id unless you know it.",
                    _schema([], set_id=_INTEGER, weight=_NUMBER, unit={"type": "string", "enum": ["lb", "kg"]}, load_basis=_BASIS, reps=_INTEGER)),
    "get_exercise_history": ("Look up recorded sets before answering about past lifts.",
                             _schema(["exercise"], exercise=_STRING, scope={"type": "string", "enum": ["current", "previous", "all"]})),
    "get_personal_record": ("Look up the heaviest recorded set before answering about records or bests. Omit exercise if none was named.",
                            _schema([], exercise=_STRING)),
    "get_rest_timer": ("Look up how much rest time is left.", _schema([])),
    "start_rest_timer": ("Start a rest timer the user asked for.", _schema(["seconds"], seconds=_INTEGER)),
}
WRITES = ("log_completed_set", "correct_set", "start_rest_timer")
_EQUIPMENT = {"dumbbell", "barbell", "cable", "machine"}
_PLACES = ("first", "second", "third", "fourth", "fifth")
_LIFTS = {"press", "squat", "deadlift", "row", "curl", "bench", "lunge", "pulldown", "pullup", "chinup", "dip", "raise", "fly", "extension", "thrust", "shrug"}
MAX_CANDIDATES = 10


_STARTED = {}  # created_at -> monotonic time, for timers started by this process: a changed PC clock cannot bend them
STALE_TIMER_S = 120  # after this, "your rest is up" is no longer worth saying


def seconds_left(timer):
    """Negative once it is over. After a server restart only the PC clock is left; if that ran backwards, nothing is assumed to have passed."""
    started = _STARTED.get(timer["created_at"])
    if started is not None:
        return timer["seconds"] - (time.monotonic() - started)
    return timer["seconds"] - max((datetime.now(timezone.utc) - datetime.fromisoformat(timer["created_at"])).total_seconds(), 0)


def declarations():
    return [{"name": n, "description": d, "parameters_json_schema": s, "behavior": "BLOCKING"} for n, (d, s) in TOOLS.items()]


def _words(value):
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in rules.tokens(value)]


_LIFT_WORDS = {_words(w)[0] for w in _LIFTS}


def _place(said):
    return next((i for i, word in enumerate(_PLACES, 1) if re.search(rf"\b{word}\b", said.lower())), None)


class Operations:
    def __init__(self, connection, profile_id, session_id):
        self.db, self.profile_id, self.session_id = connection, profile_id, session_id
        self.records = Records(connection, profile_id)

    # the call's own memory ------------------------------------------------------
    def _load(self):
        """{"sets": candidates, "latest": the set talked about last, "question": what the app asked}"""
        row = self.db.execute("SELECT pending FROM sessions WHERE id=? AND profile_id=?", (self.session_id, self.profile_id)).fetchone()
        state = json.loads(row["pending"]) if row and row["pending"] else {}
        if "sets" not in state:
            state = {"sets": [], "latest": None, "question": None, "next": 1}
        if state["latest"] is None:
            saved = self.last_set()
            state["latest"] = {"set_id": saved["set_id"]} if saved else None
        return state

    def _store(self, state):
        self.db.execute("UPDATE sessions SET pending=? WHERE id=? AND profile_id=?", (json.dumps(state), self.session_id, self.profile_id))

    def _candidate(self, state, number):
        return next((c for c in state["sets"] if c["id"] == number), None)

    def _latest(self, state):
        """The set talked about last, as values: a candidate or a row."""
        latest = state["latest"] or {}
        if "candidate" in latest:
            return self._candidate(state, latest["candidate"])
        return self.records.describe(latest["set_id"]) if "set_id" in latest else None

    def _names(self, state):
        return sorted({*self.records.exercise_names(), *(c["exercise"] for c in state["sets"])})

    def last_set(self):
        row = self.db.execute("SELECT id FROM sets WHERE profile_id=? AND session_id=? ORDER BY id DESC LIMIT 1",
                              (self.profile_id, self.session_id)).fetchone()
        return self.records.describe(row["id"]) if row else None

    # entry points ----------------------------------------------------------------
    def execute(self, utterance_id, ordinal, name, args, said):
        """Run one tool call. Writes commit before this returns; failures write nothing."""
        def work():
            checked = self._checked_shape(name, args)
            return getattr(self, f"_{name}")(checked, said, utterance_id)
        return self._run(utterance_id, f"{ordinal}:{name}", work, writes=name in WRITES)

    def save_spoken(self, utterance_id, said):
        """"Save that set": the application does this itself, without the model."""
        def work():
            state = self._load()
            state["question"] = None
            chosen = self._select(state, said)
            if chosen is None:
                return {"saved": True, "already": True}
            return self._save(state, chosen)
        return self._run(utterance_id, "0:save", work)

    def answer_question(self, utterance_id, said):
        """The reply to something the app asked, or None if this is not one. A question waits for one utterance only."""
        question = self._load()["question"]
        if not question:
            return None

        def work():
            state = self._load()
            state["question"] = None
            return self._answered(state, question, said)
        if self._fits(question, said):
            return self._run(utterance_id, "0:answer", work)
        state = self._load()
        state["question"] = None
        self._store(state)
        return None

    def drop_question(self):
        """Something else was asked since: a later "yes" must not save a set."""
        state = self._load()
        if state["question"]:
            state["question"] = None
            self._store(state)

    def asks_for_unit(self):
        """"Use pounds" may be the answer to "pounds or kilograms?" for one set."""
        question = self._load()["question"]
        return bool(question) and question["kind"] == "unit"

    def busy(self):
        """Resting, or in the middle of sets: not the moment for small talk nobody asked for."""
        timer = self.db.execute("SELECT 1 FROM timers WHERE session_id=? AND profile_id=? AND state='running'", (self.session_id, self.profile_id)).fetchone()
        return bool(timer or self._load()["latest"])

    def saved_status(self):
        latest = self._load()["latest"]
        return None if not latest else "saved" if "set_id" in latest else "unsaved"

    def _run(self, utterance_id, key, work, writes=True):
        """One transaction per call. The same utterance and key again gets the stored result."""
        try:
            if not writes:
                return {"ok": True, **work()}
            with database.transaction(self.db):
                row = self.db.execute("SELECT result FROM applied WHERE profile_id=? AND session_id=? AND utterance_id=? AND call_key=?",
                                      (self.profile_id, self.session_id, utterance_id, key)).fetchone()
                if row:
                    return {**json.loads(row["result"]), "duplicate": True}
                result = {"ok": True, **work()}
                self.db.execute("INSERT INTO applied VALUES (?,?,?,?,?)",
                                (self.profile_id, self.session_id, utterance_id, key, json.dumps(result)))
            return result
        except Rejected as error:
            if error.code == "which_set" and key == "0:save":  # "the first one" may follow
                state = self._load()
                state["question"] = {"kind": "which"}
                self._store(state)
            return {"ok": False, "saved": False, "code": error.code, "error": str(error)}
        except Exception:  # storage failure: rolled back, and never reported as success
            return {"ok": False, "saved": False, "code": "save_failed", "error": "the record could not be saved"}

    def _checked_shape(self, name, args):
        if name not in TOOLS:
            raise Rejected("unknown_tool", "unknown tool")
        schema = TOOLS[name][1]
        args = {k: v for k, v in dict(args or {}).items() if v is not None}
        if set(args) - set(schema["properties"]) or set(schema["required"]) - set(args):
            raise Rejected("bad_arguments", "unexpected or missing arguments")
        return args

    def _spoken(self, value, said, previous):
        """A number must have been said, or be 'same' as the previous set."""
        if value is None or float(value) in rules.numbers(said):
            return
        if previous is not None and float(value) == float(previous) and re.search(r"\bsame\b|\bagain\b", said.lower()):
            return
        raise Rejected("number_not_said", "that number was not said")

    def _unit_known(self, unit, said, exercise):
        if unit is None or rules.UNIT_WORDS[unit] & set(rules.tokens(said)):
            return
        if unit != self._usual_unit(exercise):
            raise Rejected("unit_missing", "was that pounds or kilograms?")

    def _usual_unit(self, exercise):
        """The unit to assume when none is said, or None to ask.

        The profile's preference and what this exercise was recorded in must not disagree.
        """
        preferred = self.db.execute("SELECT preferred_unit FROM profiles WHERE id=?", (self.profile_id,)).fetchone()["preferred_unit"]
        target = self.records.find_exercise(exercise)
        used = {r["unit"] for r in self.db.execute("SELECT DISTINCT unit FROM sets WHERE profile_id=? AND exercise_id=? AND unit IS NOT NULL",
                                                   (self.profile_id, target["id"]))} if target else set()
        candidates = used | ({preferred} if preferred else set())
        return candidates.pop() if len(candidates) == 1 else None

    # candidates and rows ---------------------------------------------------------
    def _log_completed_set(self, args, said, utterance_id):
        state = self._load()
        candidate = {"id": state["next"], "uid": utterance_id, **self._resolve(args, said, state), "unsure": rules.unsure(said)}
        state["next"] += 1
        state["question"] = None
        state["sets"] = [*state["sets"], candidate][-MAX_CANDIDATES:]
        state["latest"] = {"candidate": candidate["id"]}
        if rules.save_request(said):
            return self._save(state, [candidate])
        return self._consider(state, candidate, rules.clearly_done(rules.own_report(said)))

    def _consider(self, state, candidate, clear):
        """Nobody asked to save this: a clear new record is saved, and one that is not quite clear is asked about."""
        if candidate["weight"] is not None and candidate["unit"] is None:  # the unit decides whether it is a record
            return self._ask(state, "unit", "unit_missing", [candidate], save=False, clear=clear)
        if self._would_be_record(candidate):
            if clear and not candidate["unsure"]:
                return self._save(state, [candidate])
            return self._ask(state, "sure", "unsure_save", [candidate], save=[candidate["id"]])
        self._store(state)
        return {"saved": False, "candidate": True}

    def _ask(self, state, kind, code, candidates, **more):
        """Not saved yet; what is known stays with the call until the answer."""
        state["question"] = {"kind": kind, "ids": [c["id"] for c in candidates], **more}
        self._store(state)
        result = {"ok": False, "saved": False, "code": code}
        return {**result, "confirm": self._values(candidates[0])} if kind == "sure" else result

    @staticmethod
    def _values(candidate):
        return {k: candidate[k] for k in ("exercise", "weight", "unit", "load_basis", "reps")}

    def _write(self, candidate):
        return self.records.log_sets(self.session_id, *(candidate[k] for k in ("exercise", "weight", "unit", "load_basis", "reps", "count")))

    def _would_be_record(self, candidate):
        """The records' own rule on a trial write that is taken back. A first weight counts even before "per side or total" is known."""
        if candidate["weight"] is not None and not self.records.has_weights(candidate["exercise"]):
            return True
        self.db.execute("SAVEPOINT trial")
        try:
            return any(self.records.personal_record(i)["is_record"] for i in self._write(candidate))
        finally:
            self.db.execute("ROLLBACK TO trial")
            self.db.execute("RELEASE trial")

    def _save(self, state, candidates):
        """Turn candidates into rows, or ask the one thing that is missing. All or nothing."""
        without_unit = [c for c in candidates if c["weight"] is not None and c["unit"] is None]
        if without_unit:
            return self._ask(state, "unit", "unit_missing", without_unit, save=[c["id"] for c in candidates])
        doubtful = [c for c in candidates if c["unsure"]]
        for candidate in doubtful:
            if self._would_be_record(candidate):  # doubt must never become a verified record
                return self._ask(state, "sure", "unsure_save", [candidate], save=[c["id"] for c in candidates])
        ids = [i for c in candidates for i in self._write(c)]
        chosen = {c["id"] for c in candidates}
        state["sets"] = [c for c in state["sets"] if c["id"] not in chosen]
        state["latest"] = {"set_id": ids[-1]}
        sets = [self.records.describe(i) for i in ids]
        last = sets[-1]
        ask = None
        if last["weight"] is not None and last["load_basis"] == "unspecified" and last["set_number"] == 1:
            ask, state["question"] = "basis_not_said", {"kind": "basis", "set_id": ids[-1]}
        self._store(state)
        return {"saved": True, "sets": sets, "ask": ask, "best_guess": bool(doubtful)}

    def _fits(self, question, said):
        kind, words = question["kind"], rules.tokens(said)
        if len(words) > 6 or said.strip().endswith("?") or rules.numbers_of_a_set(said):
            return False
        if kind == "unit":
            return len([u for u, spelled in rules.UNIT_WORDS.items() if spelled & set(words)]) == 1 and not rules.unsure(said)
        if kind == "basis":
            return rules.stated_basis(said) is not None
        if kind == "sure":
            return rules.answer(said) is not None
        return bool(_place(said) or re.search(r"\b(last|latest|both|all|them)\b", said.lower()) or set(_words(said)) & self._lift_words(self._load()))

    def _answered(self, state, question, said):
        kind = question["kind"]
        if kind == "basis":
            changed = self.records.correct_set(question["set_id"], load_basis=rules.stated_basis(said))
            self._store(state)
            return {"saved": True, "set": self.records.describe(question["set_id"]), "changed": changed}
        if kind == "which":
            chosen = self._select(state, said, asked=True)
            return self._save(state, chosen) if chosen else {"saved": True, "already": True}
        chosen = [c for c in state["sets"] if c["id"] in question["ids"]]
        if kind == "sure":
            if rules.answer(said) == "no":
                self._store(state)
                return {"saved": False, "candidate": True}
            for candidate in chosen:
                candidate["unsure"] = False
        else:
            unit = next(u for u, spelled in rules.UNIT_WORDS.items() if spelled & set(rules.tokens(said)))
            for candidate in chosen:
                candidate["unit"] = unit
            if not question["save"]:
                return self._consider(state, chosen[0], question["clear"])
        return self._save(state, [c for c in state["sets"] if c["id"] in question["save"]])

    def _lift_words(self, state):
        """Words that name an exercise, so "save the curls" never means the press."""
        return _LIFT_WORDS | {w for n in self._names(state) for w in _words(n)} - _EQUIPMENT

    def _select(self, state, said, asked=False):
        """The candidates a save request means. None if that set is already saved. Unclear: rejected."""
        lowered, spoken = said.lower(), set(_words(said))
        named = spoken & self._lift_words(state)
        pool = [c for c in state["sets"] if not named or named <= set(_words(c["exercise"]))]
        latest = self._latest(state)
        saved_last = bool(latest) and "set_id" in latest and (not named or named <= set(_words(latest["exercise"])))
        if not pool:
            if saved_last:
                return None
            raise Rejected("which_set" if state["sets"] or latest else "nothing_to_save", "which set should be saved?")
        if re.search(r"\bboth\b", lowered):
            if len(pool) != 2:
                raise Rejected("which_set", "which two sets?")
            return pool
        if re.search(r"\b(those|these|all|them|sets|everything)\b", lowered):
            return pool
        if asked and _place(said):
            if _place(said) > len(pool):
                raise Rejected("which_set", "which set should be saved?")
            return [pool[_place(said) - 1]]
        if len(pool) == 1 and (named or not saved_last):
            return pool
        if re.search(r"\b(last|latest)\b", lowered) and not saved_last:
            return [pool[-1]]
        if named or not re.search(r"\b(that|this|it)\b", lowered):
            raise Rejected("which_set", "which set should be saved?")
        if saved_last:
            return None
        together = [c for c in pool if c["uid"] == latest["uid"]]
        if len(together) > 1:  # two sets reported in one breath
            raise Rejected("which_set", "which set should be saved?")
        return together

    def _resolve(self, args, said, state):
        """Values that were really said. The unit may stay unknown; it is asked for when it matters."""
        own = rules.own_report(said)
        lowered = own.lower()
        if not own or rules.INTENTION.search(lowered) and not rules.COMPLETED.search(lowered):
            raise Rejected("not_completed", "that was a plan, a failed attempt or somebody else's set")
        previous = self._latest(state)
        names = self._names(state)
        name = self._known_as(normalize_exercise(args["exercise"]), names)
        said_words = set(_words(said))
        named = said_words & self._lift_words(state)
        goes_on = previous and previous["exercise"] == name and named <= set(_words(name))  # "same weight, nine reps"
        if not set(_words(name)) <= said_words and not goes_on and not self._only_match(name, said_words, names):
            raise Rejected("exercise_missing", "which exercise was it?")
        unit = None if args["unit"] == "not_said" else args["unit"]
        weight, reps, count = args.get("weight"), args.get("reps"), args.get("sets", 1)
        if unit is None and weight is not None and previous and previous["exercise"] == name and re.search(r"\bsame\b", lowered):
            unit = previous["unit"]
        if unit is None and weight is not None:
            unit = self._usual_unit(name)
        if reps is None and weight is None:
            raise Rejected("details_missing", "how many reps, and what weight?")
        self._spoken(weight, own, previous and previous["weight"])
        self._spoken(reps, own, previous and previous["reps"])
        if count != 1 and float(count) not in rules.numbers(own):
            raise Rejected("number_not_said", "the number of sets was not said")
        if weight is None:
            unit = None
        elif unit is not None and not (previous and previous["unit"] == unit and re.search(r"\bsame\b", lowered)):
            self._unit_known(unit, own, name)
        basis = rules.stated_basis(own) or self.records.load_basis(name)  # never the model's guess
        self.records.check(weight, unit or ("lb" if weight is not None else None), basis, reps, count)
        return {"exercise": name, "weight": weight, "unit": unit, "load_basis": basis, "reps": reps, "count": count}

    def _only_match(self, name, said_words, names):
        """'incline press' names 'incline dumbbell press' if nothing else this profile has fits."""
        spoken = set(_words(name)) & said_words
        return len(spoken) >= 2 and [n for n in names if spoken <= set(_words(n))] == [name]

    def _known_as(self, name, names):
        """'incline press' is the 'incline dumbbell press' already on record, if only one fits.

        Only an equipment word may be missing: 'bench press' is not 'incline bench press'.
        """
        found = self.records.find_exercise(name)
        if found or name in names:
            return found["name"] if found else name
        wanted = set(_words(name))
        fits = [n for n in names if wanted < set(_words(n)) and set(_words(n)) - wanted <= _EQUIPMENT]
        return fits[0] if len(fits) == 1 else name

    def _correct_set(self, args, said, utterance_id):
        own = rules.own_report(said)
        state = self._load()
        if rules.new_report(said):
            return self._reported_as_change(args, said, utterance_id, state)
        state["question"] = None
        kind, target = self._target(args.get("set_id"), said, state)
        current = self.records.row(target) if kind == "saved" else self._candidate(state, target)
        # Models repeat fields that are not changing; those need not have been said.
        changes = {k: v for k, v in args.items() if k != "set_id" and v != current[k]}
        for field in ("weight", "reps"):
            if changes.get(field) is not None and float(changes[field]) not in rules.numbers(own):
                raise Rejected("number_not_said", "that number was not said")
        if changes.get("unit"):
            self._unit_known(changes["unit"], own, current["exercise"])
        if changes.get("load_basis") and changes["load_basis"] != rules.stated_basis(own):
            raise Rejected("basis_not_said", "per side or total?")
        if not changes:
            raise Rejected("nothing_to_change", "what should it be instead?")
        if kind == "saved":
            return self._change_row(state, target, changes, rules.unsure(said))
        new = {**current, **changes, "uid": utterance_id, "unsure": current["unsure"] or rules.unsure(said)}
        self.records.check(new["weight"], new["unit"] or ("lb" if new["weight"] is not None else None), new["load_basis"], new["reps"], new["count"])
        state["sets"] = [new if c["id"] == target else c for c in state["sets"]]
        state["latest"] = {"candidate": target}
        if rules.save_request(said):
            return self._save(state, [new])
        return self._consider(state, new, clear=False)  # a changed figure is confirmed before it becomes a record

    def _reported_as_change(self, args, said, utterance_id, state):
        """The model asked for a change, but a new set was told: it must never overwrite an earlier one."""
        if any(c["uid"] == utterance_id for c in state["sets"]) or self.db.execute(
                "SELECT 1 FROM applied WHERE profile_id=? AND session_id=? AND utterance_id=? AND call_key LIKE '%:log_completed_set'",
                (self.profile_id, self.session_id, utterance_id)).fetchone():
            return {"saved": False, "candidate": True}  # already taken from this same sentence
        latest, named = self._latest(state), set(_words(said)) & self._lift_words(state)
        fits = [n for n in self._names(state) if named and named <= set(_words(n))]
        if latest and named <= set(_words(latest["exercise"])):
            name = latest["exercise"]
        elif len(fits) == 1:
            name = fits[0]
        else:
            raise Rejected("exercise_missing", "which exercise was it?")
        same = re.search(r"\bsame\b|\bagain\b", said.lower()) and latest and latest["exercise"] == name
        weight = args.get("weight", latest["weight"] if same else None)
        reps = args.get("reps", latest["reps"] if same and re.search(r"\bsame reps\b|\bagain\b|\banother set\b", said.lower()) else None)
        unit = args.get("unit") or (latest["unit"] if same and weight == latest["weight"] else None)
        return self._log_completed_set({"exercise": name, "weight": weight, "unit": unit or "not_said", "reps": reps}, said, utterance_id)

    def _change_row(self, state, set_id, changes, unsure):
        changed = self.records.correct_set(set_id, changes.get("weight"), changes.get("unit"), changes.get("load_basis"), changes.get("reps"))
        after = self.records.describe(set_id)
        if unsure and after["record"]["is_record"]:
            raise Rejected("unsure_change", "an unsure figure cannot become a record")
        state["latest"] = {"set_id": set_id}
        self._store(state)
        return {"saved": True, "set": after, "changed": changed, "best_guess": unsure}

    def _target(self, set_id, said, state):
        """("saved", row id) or ("candidate", id): the one set this correction can mean, or rejected. The model's set_id is only a hint."""
        unclear = Rejected("which_set", "which set should change?")
        hinted = self.records.row(set_id) if set_id is not None else None
        latest = self._latest(state)
        if latest is None and hinted is None:
            raise unclear
        rows = self.records.session_sets(self.session_id)
        named = set(_words(said)) & self._lift_words(state)

        def fits(item):
            return named <= set(_words(item["exercise"])) if named else latest is not None and item["exercise"] == latest["exercise"]
        waiting = [c for c in state["sets"] if fits(c)]
        if hinted and hinted["session_id"] != self.session_id:  # an earlier call: only if it was named and had one such set
            same = [s for s in self.records.session_sets(hinted["session_id"]) if s["exercise"] == hinted["exercise"]]
            if named and fits(hinted) and len(same) == 1 and re.search(r"\blast (time|session)\b", said.lower()):
                return "saved", hinted["id"]
            raise unclear
        if _place(said):
            matching = [r for r in rows if fits(r) and r["set_number"] == _place(said)]
            if waiting or len(matching) != 1:  # unsaved sets make "the first one" mean something else
                raise unclear
            found = matching[0]
        elif latest is not None and fits(latest):
            if "set_id" not in latest:
                if len([c for c in state["sets"] if c["uid"] == latest["uid"]]) > 1 and not named:
                    raise unclear
                return "candidate", latest["id"]
            found = latest
        elif waiting:
            if len(waiting) > 1 or any(fits(r) for r in rows):
                raise unclear
            return "candidate", waiting[0]["id"]
        else:
            matching = [r for r in rows if fits(r)]
            if not matching:
                raise unclear
            found = matching[-1]
        if hinted and hinted["id"] != found["set_id"]:
            raise unclear
        return "saved", found["set_id"]

    # timers ----------------------------------------------------------------------
    def _start_rest_timer(self, args, said, utterance_id):
        seconds = args["seconds"]
        if not isinstance(seconds, int) or isinstance(seconds, bool) or not 5 <= seconds <= 3600:
            raise Rejected("bad_seconds", "a rest timer runs from 5 seconds to an hour")
        stated = rules.numbers(said)
        if stated and not any(seconds in (n, n * 60) for n in stated):
            raise Rejected("bad_seconds", "that length was not said")
        replaced = [r["id"] for r in self.db.execute("SELECT id FROM timers WHERE profile_id=? AND session_id=? AND state='running'", (self.profile_id, self.session_id))]
        self.db.execute("UPDATE timers SET state='cancelled' WHERE profile_id=? AND session_id=? AND state='running'", (self.profile_id, self.session_id))
        created = database.now()
        cursor = self.db.execute("INSERT INTO timers (profile_id, session_id, seconds, state, created_at) VALUES (?,?,?,'running',?)",
                                 (self.profile_id, self.session_id, seconds, created))
        _STARTED[created] = time.monotonic()
        return {"timer_id": cursor.lastrowid, "seconds": seconds, "replaced": replaced}

    def _get_rest_timer(self, args, said, utterance_id):
        """Rounded to 5 seconds: the phone owns the exact countdown and the answer takes a moment to be spoken."""
        row = self.db.execute("SELECT seconds, created_at FROM timers WHERE profile_id=? AND session_id=? AND state='running' ORDER BY id DESC LIMIT 1",
                              (self.profile_id, self.session_id)).fetchone()
        if not row:
            return {"remaining": None}
        left = seconds_left(row)
        return {"remaining": max(5, round(left / 5) * 5) if left > 0 else None}

    def running_timers(self):
        """For a client that (re)connects: how much is left by the server's count. One that ended long ago is closed without a word."""
        found = []
        for row in self.db.execute("SELECT id, seconds, created_at FROM timers WHERE profile_id=? AND session_id=? AND state='running'", (self.profile_id, self.session_id)).fetchall():
            if self.overdue(row["id"]):
                self.finish_timer(row["id"], "expired")
            else:
                found.append({"timer_id": row["id"], "seconds": row["seconds"], "created_at": row["created_at"], "remaining_ms": int(max(seconds_left(row), 0) * 1000)})
        return found

    def overdue(self, timer_id):
        row = self.db.execute("SELECT seconds, created_at FROM timers WHERE id=? AND profile_id=? AND session_id=?", (timer_id, self.profile_id, self.session_id)).fetchone()
        return bool(row) and seconds_left(row) < -STALE_TIMER_S

    def finish_timer(self, timer_id, state):
        """True only the first time, so a redelivered expiry is announced once."""
        cursor = self.db.execute("UPDATE timers SET state=? WHERE id=? AND profile_id=? AND session_id=? AND state='running'",
                                 (state, timer_id, self.profile_id, self.session_id))
        return cursor.rowcount == 1

    # questions -------------------------------------------------------------------
    def _asked(self, exercise, said, names):
        """(name, None), or (None, names it could be): the model may have chosen for the user."""
        asked = normalize_exercise(exercise)
        heard = set(_words(said))
        wanted = _words(asked)
        spoken = [w for w in wanted if w in heard]
        if not (len(spoken) == len(wanted) and asked in names):
            matches = [n for n in names if set(spoken or wanted) <= set(_words(n))]
            if len(matches) > 1 and (spoken or asked not in names):
                return None, matches
            if asked not in names and len(matches) == 1:
                asked = matches[0]
        return asked, None

    def question_names(self, said, exercise):
        """Did the user name this exercise, and could only it be meant? Otherwise the answer must name it."""
        heard, name = set(_words(said)), set(_words(exercise))
        spoken = heard & name
        others = [n for n in self.records.exercise_names() if normalize_exercise(n) != normalize_exercise(exercise)]
        return bool(name - _EQUIPMENT) and name - _EQUIPMENT <= heard and not any(spoken <= set(_words(n)) for n in others)

    def _get_personal_record(self, args, said, utterance_id):
        state = self._load()
        latest = self._latest(state)
        named = args.get("exercise") if set(_words(said)) & self._lift_words(state) else None
        if not named and not latest:
            raise Rejected("exercise_missing", "which exercise?")
        name, several = self._asked(named, said, self.records.exercise_names()) if named else (latest["exercise"], None)
        if several:
            return {"ambiguous": several, "found": False}
        kept = [r for r in self.records.records_held() if r["exercise"] == name]
        basis = rules.stated_basis(said) or self.records.load_basis(name)
        best = next((r for r in kept if r["load_basis"] == basis), None)
        if best is None and self.records.has_weights(name):
            raise Rejected("basis_unknown", "records need to know if this is per side or total")
        today = bool(best) and best["session_id"] == self.session_id
        asked_new = bool(re.search(r"\b(did|is|was|have|new)\b.*\b(record|pr|best)\b", said.lower())) and not re.search(r"\bwhat\b", said.lower())
        return {"exercise": name, "found": best is not None, "set": best, "today": today, "asked_new": asked_new,
                "new": today and best["record"]["is_record"]}

    def _get_exercise_history(self, args, said, utterance_id):
        asked, several = self._asked(args["exercise"], said, self.records.exercise_names())
        if several:
            return {"ambiguous": several, "found": False}
        lowered = said.lower()
        previous = re.search(r"last time|previous|before today", lowered)
        current = re.search(r"\btoday\b|so far|this session", lowered.replace("before today", ""))
        scope = ("all" if previous and current else "previous" if previous else "current") if previous or current else args.get("scope", "all")
        return {**self.records.history(self.session_id, asked, scope), "may_omit_empty": not (previous or current)}
