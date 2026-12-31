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
from . import newnames, unfinished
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
_EQUIPMENT = unfinished.EQUIPMENT
_IT_WAS = re.compile(r"^(?:(?:no|nope|wait|sorry|oops|oh|actually|my bad|correction|i mean)\b[ ,.]*)+(?:(?:it|that|they|those)(?: was| were|'s)|(?:i )?meant|make (?:it|that))\b|^i meant\b")
_NO_WEIGHT = re.compile(r"(?:(?:it's|it was|just|with|only|there was|my|i used|used) )*(?:no (?:added |extra )?weights?|without (?:any |a )?weights?|body ?weight(?: only)?|none|nothing)(?: please)?")
_PLACES = ("first", "second", "third", "fourth", "fifth")
_LIFTS = unfinished.LIFTS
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


_words = unfinished.lift_words
_LIFT_WORDS = {_words(w)[0] for w in _LIFTS}


def _place(said):
    return next((i for i, word in enumerate(_PLACES, 1) if re.search(rf"\b{word}\b", said.lower())), None)


class Operations:
    def __init__(self, connection, profile_id, session_id):
        self.moved_to = None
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
            return self._answered(state, question, said, utterance_id)
        if self._fits(question, said):
            return self._run(utterance_id, "0:answer", work)
        state = self._load()
        if question["kind"] == "new" and question["name"] and rules.numbers_of_a_set(said):
            state["newly"] = question["name"]  # a set told before the yes belongs to it, not to the exercise before
        about_load = question["kind"] == "basis" or question.get("step") == "basis"  # only the words for hand, side or total answer it, so it can stay open
        if about_load and question.get("repeated", 0) < 2 and unfinished.not_understood(said):
            def again():
                state["question"] = {**question, "repeated": question.get("repeated", 0) + 1}
                self._store(state)
                if question["kind"] == "basis":
                    return {"ok": False, "saved": True, "code": "basis_not_said"}
                row, changes = self.records.row(question["target"]), question["changes"]
                return {"ok": False, "saved": True, "code": "basis_new", "of": {"exercise": changes["exercise"], **{k: changes.get(k) or row[k] for k in ("weight", "unit")}}}
            return self._run(utterance_id, "0:answer", again)
        state["question"] = None
        self._store(state)
        return None

    def take_move(self):
        """The exercise the user just said they are doing now, once, to show it."""
        name, self.moved_to = self.moved_to, None
        return name

    def busy_with_a_set(self):
        """Is there an unsaved or unfinished set, or one just talked about?"""
        state = self._load()
        return bool(state["sets"] or state.get("draft") or state["latest"])

    # the exercise of the moment ----------------------------------------------------
    def _context(self, state):
        """(what the user is doing now, is that sure?). Only from this call, never from earlier workouts."""
        recent = state.get("recent") or []
        return (recent[-1] if recent else None), not (len(recent) == 3 and recent[0] == recent[2])  # back and forth: ask

    @staticmethod
    def _now_on(state, name, certain=False):
        recent = [] if certain else state.get("recent") or []
        state["recent"] = recent if recent and recent[-1] == name else [*recent, name][-3:]

    def _switched(self, state, utterance_id, said):
        """"Moving on to squats": remembered, not a set. None if nothing was asked, so the conversation goes on."""
        names = self._names(state)
        found = unfinished.switch(said, names)
        waiting = state.get("draft") and state["draft"]["exercise"] is None
        if not found or waiting and not re.search(r"\b(?:mov|switch|chang|next)", said.lower()):  # "I'm doing squats" answers "which exercise?"
            return None
        kind, name = found
        name = self._known_as(normalize_exercise(name), names) if name else None
        if kind == "sure" or name and name == self._context(state)[0]:
            self._now_on(state, name, certain=True)
            self.moved_to = name
            state["draft"] = None  # "ten" must not complete a set of the exercise before
            self._store(state)
            return None

        def work():
            state["draft"], state["question"] = None, {"kind": "exercise", "guess": name}
            before = self._context(state)[0]
            state["recent"] = [name, before, name] if before and name else []  # until it is answered, neither exercise is assumed
            self._store(state)
            return {"ok": False, "saved": False, "code": "exercise_unclear" if name else "exercise_missing", "guess": name}
        return self._run(utterance_id, "0:part", work)

    # a set in pieces ----------------------------------------------------------------
    def continue_set(self, utterance_id, said):
        """A set told in pieces or without its exercise. None if this is something else, or a whole set, which the model reports as before."""
        state = self._load()
        draft, own, newly = state.get("draft"), rules.own_report(said), state.pop("newly", None)
        if newly:
            self._store(state)
        if rules.abandons(said):
            return self._abandoned(state, utterance_id, said)
        switched = self._switched(state, utterance_id, said)
        if switched:
            return switched
        renamed = self._renamed(state, utterance_id, said)
        if renamed or self.moved_to:
            return renamed
        draft = state.get("draft")
        if not (draft and draft["exercise"] is None):
            strange = newnames.introduced(said, self._names(state))
            if strange:
                return self._run(utterance_id, "0:part", lambda: self._introduce(state, *strange[1:]))
        names, (current, sure) = self._names(state), self._context(state)
        new = unfinished.read(own, names)
        again = own and current and not draft and self._the_same(state, own, new)
        if again:
            new = again
        some_reps = new["reps"] is not None or new["maybe_reps"] is not None
        free = sure and current and (set(_words(current)) & unfinished.BODYWEIGHT or not newnames.built_in(current)) and not self.records.has_weights(current) and not self._weighed(state, current)  # "12 reps" of dips is a whole set
        whole = new["only"] and some_reps and (new["weight"] is not None or free)  # "55 pounds for 10 reps"
        if whole and not draft and state["latest"] and _IT_WAS.search(own.lower().replace("\u2019", "'")):
            return None  # "actually it was 100 pounds for 6 reps" corrects the last set; it is not another one
        more = current and new["only"] and some_reps and re.search(r"\banother\b", own.lower())  # "another 10 reps"
        half = sure and current and not draft and new["only"] and (new["weight"] is not None) != bool(some_reps) and not new["exercise"] and not new["guess"] \
            and not self._still_open(state) and not rules._CHANGES.search(own.lower())  # "40 pounds": the rest is asked for, never silence
        reports = bool(own) and (rules.clearly_done(own) or whole or more or half) and not rules.INTENTION.search(own.lower()) and not rules.wants_reply(said) and not new["odd"]
        pieces = {k: new[k] for k in ("exercise", "guess", "weight", "unit", "reps", "basis", "maybe_reps")}
        first = {"save": rules.save_request(said), "unsure": rules.unsure(said), "age": 0}
        implied = clarified = False
        strange = newnames.in_a_set(own, names) if own and (new["weight"] is not None or some_reps) and not new["odd"] and not rules.INTENTION.search(own.lower()) \
            and not rules.wants_reply(said) and not rules._CHANGES.search(said.lower()) and new["exercise"] not in [n for n in names if not newnames.built_in(n)] else None
        if strange:
            draft = {**pieces, "exercise": None, "guess": strange[1] if strange[0] == "guess" else None, "new": None if strange[0] == "guess" else strange[1], "maybe_new": strange[-1], **first}
        elif reports and new["anything"] and not (draft and new["only"] and not (new["exercise"] and new["weight"])):
            draft = pieces
            if draft["exercise"] is None and current and new["only"] and draft["guess"] in (None, current):
                if sure:
                    draft.update(exercise=current, guess=None, needs_weight=self._needs_weight(state, current))
                    implied = True
                else:
                    draft["guess"] = current
            if draft["exercise"] in names and not newnames.built_in(draft["exercise"]):
                draft["needs_weight"], mine = self._needs_weight(state, draft["exercise"]), True
            else:
                mine = False
            gap = unfinished.missing(draft)
            numbers = [draft[k] for k in ("weight", "reps", "maybe_reps") if draft[k] is not None]
            if not numbers and new["lone"] is None or gap is None and not implied and not mine or gap == "exercise_missing" and len(numbers) < 2 and not (new["only"] and new["weight"] is not None and rules.clearly_done(own)):  # "I got 5 pounds lighter" is no set
                if draft["exercise"] and not implied:
                    self._now_on(state, self._known_as(normalize_exercise(draft["exercise"]), names))
                draft = None if gap is None or implied or not (draft["exercise"] or draft["guess"]) else {**draft, **first}
                return self._keep(state, draft)  # complete, or only an exercise: that may be the start of a chat
            if not numbers:
                return self._keep(state, None)
            if gap == "exercise_missing" and newly:
                draft.update(new=newly, maybe_new=newly, guess=None)
            elif gap == "exercise_missing" and (current or self._latest(state)):
                draft["guess"] = current or self._latest(state)["exercise"]  # most likely the same one again, but that is asked
            draft.update(first)
        elif draft:
            merged = self._merged(state, draft, new, own, said)
            if merged is None:
                return self._keep(state, {**draft, "new": None, "age": draft["age"] + 1} if draft["age"] + 1 < unfinished.LASTS else None)
            draft = {**merged, "save": draft["save"] or first["save"], "unsure": draft["unsure"] or first["unsure"],
                     "age": draft["age"] + 1 if merged.get("repeated") and not draft.get("repeated") else 0,  # not understood: asked again, but it still ages
                     "named": draft.get("named") or draft["exercise"] is None and new["exercise"] is not None}
            clarified = True
        elif self._still_open(state) and own and new["only"] and (not some_reps) != (new["weight"] is None) and not new["exercise"] and not new["guess"] \
                and not rules.wants_reply(said) and not re.search(r"\b(?:another|again|more)\b", own.lower()):
            known = self._still_open(state)  # "10 reps" once more, or "12 reps" instead
            state["sets"] = [c for c in state["sets"] if c["id"] != known["id"]]
            draft = {**{k: known[k] for k in ("exercise", "weight", "unit", "reps", "unsure")}, "basis": known["load_basis"], "guess": None, "save": first["save"], "age": 0}
            draft = {**draft, **{k: new[k] for k in ("weight", "unit", "reps") if new[k] is not None}}
            if new["reps"] is None and new["maybe_reps"]:
                draft.update(reps=None, maybe_reps=new["maybe_reps"])
            clarified = True
        else:
            return None

        def work():
            state["draft"], state["question"] = draft, None
            if draft.pop("register", False):  # the user said yes to this name
                draft["exercise"] = self.records.ensure_exercise(draft["exercise"])["name"]
                self._now_on(state, draft["exercise"], certain=True)
            if draft["exercise"] and not newnames.built_in(draft["exercise"]):
                draft["needs_weight"] = not draft.get("no_weight") and self._needs_weight(state, draft["exercise"])
            gap = unfinished.missing(draft)
            if gap:
                self._store(state)
                if gap == "reps_unclear":
                    return {"ok": False, "saved": False, "code": "alike", "meant": draft["maybe_reps"], "unit": "reps"}
                if gap == "exercise_new":
                    state["recent"] = []  # not the exercise before
                    self._store(state)
                    return {"ok": False, "saved": False, "code": gap, "new": draft["new"]}
                if gap == "weight_missing" and not newnames.built_in(draft["exercise"]) and not self._known_sets(state, draft["exercise"]):
                    return {"ok": False, "saved": False, "code": "weight_or_none"}
                return {"ok": False, "saved": False, "code": gap, **({"guess": draft["guess"]} if gap == "exercise_unclear" else {})}
            state["draft"] = None
            return self._take(state, draft, utterance_id, clarified, implied)
        return self._run(utterance_id, "0:part", work)

    def _merged(self, state, draft, new, own, said):
        """The unfinished set with what was said now, or None if this was about something else."""
        if draft["exercise"] is None and not rules.saves_earlier_set(said):
            if draft.get("new") and rules.confirms(said):
                return {**draft, "exercise": draft["new"], "new": None, "guess": None, "register": True, "named": True}
            known, guess, name = newnames.answered(said, self._names(state))
            if known or name:
                return {**draft, "exercise": known and self._known_as(normalize_exercise(known), self._names(state)), "guess": guess, "new": None if guess else name, "maybe_new": name}
            if draft.get("new") and rules.answer(said) == "no":
                return {**draft, "new": None, "maybe_new": None}
            if draft["guess"] and draft.get("maybe_new") and rules.answer(said) == "no":  # not the known one it resembles
                return {**draft, "guess": None, "new": draft["maybe_new"]}
        if unfinished.missing(draft) == "weight_missing" and _NO_WEIGHT.fullmatch(" ".join(rules.tokens(said))):
            return {**draft, "needs_weight": False, "no_weight": True}
        reply = rules.answer(said) if draft["guess"] and not new["exercise"] else None
        if draft["guess"] and rules.saves_earlier_set(said) and not new["exercise"]:
            reply = "yes"  # "Was that incline press?" - "Save that."
        if reply:
            return {**draft, "exercise": draft["guess"] if reply == "yes" else None, "guess": None}
        if rules.saves_earlier_set(said) and not new["exercise"]:
            return draft
        gap = unfinished.missing(draft)
        if gap == "reps_unclear" and not rules.numbers_of_a_set(said) and (rules.confirms(said) or rules.answer(said) == "no"):  # "Did you mean 8 reps?"
            return {**draft, "reps": draft["maybe_reps"] if rules.confirms(said) else None, "maybe_reps": None}
        if gap in ("reps_missing", "reps_unclear") and unfinished.sounded_reps(said, alone=True):
            return {**draft, "maybe_reps": unfinished.sounded_reps(said, alone=True)}
        back = unfinished.refers_back(said)  # "last time" would otherwise count as another day
        if back and gap in ("exercise_missing", "exercise_unclear") and (self._context(state)[0] or self._latest(state)):
            return {**draft, "exercise": self._context(state)[0] or self._latest(state)["exercise"], "guess": None}
        if back and gap in ("weight_missing", "reps_missing", "details_missing") or gap == "weight_missing" and re.fullmatch(r"(?:the |at |with |it was |just )*some weight", " ".join(rules.tokens(own))):
            before = next((k for k in self._known_sets(state, draft["exercise"]) if k.get("session_id", self.session_id) == self.session_id), None)
            if not before:
                return draft
            weight = {"weight": before["weight"], "unit": before["unit"], "basis": before["load_basis"]} if gap != "reps_missing" and before["weight"] is not None else {}
            reps = {"reps": before["reps"]} if gap == "reps_missing" or gap == "details_missing" and not re.search(r"\bweight\b", own.lower()) else {}
            return {**draft, **weight, **reps}
        if own and new["only"] and new["anything"] and not new["odd"] and not said.strip().endswith("?") and not rules.INTENTION.search(own.lower()):
            return unfinished.merge(draft, new)
        if gap in ("reps_missing", "reps_unclear", "details_missing") and unfinished.garbled_reps(said):
            return draft  # ask again instead of chatting
        if gap in ("weight_missing", "reps_missing", "exercise_new") and not draft.get("repeated") and unfinished.not_understood(said):
            return {**draft, "repeated": True}
        return None

    def _the_same(self, state, own, new):
        """"Same weight, nine reps" and "same again": what "same" stands for, if the set before is of the exercise of the moment."""
        line, latest = unfinished.same_again(own), self._latest(state)
        current, sure = self._context(state)
        if not sure or not latest or latest["exercise"] != current or not re.search(r"\bsame\b", line) or rules._CHANGES.search(line):
            return None
        rest = unfinished.read(re.sub(r"\b(?:the )?same(?: (?:weight|reps|thing|again|set|as before))*\b", " ", line), self._names(state))
        everything = re.search(r"\bsame (?:again|thing|set|as before)\b|\bsame weight (?:and )?same reps\b", line)
        if not rest["only"] or rest["exercise"] or rest["guess"] or rest["odd"] or rest["lone"] is not None:
            return None
        weight = rest["weight"] is None and (everything or re.search(r"\bsame weight\b", line)) and latest["weight"] is not None
        reps = rest["reps"] is None and (everything or re.search(r"\bsame reps\b", line)) and latest["reps"] is not None
        if weight:
            rest.update(weight=latest["weight"], unit=latest["unit"], basis=rest["basis"] or latest["load_basis"])
        if reps:
            rest["reps"] = latest["reps"]
        return {**rest, "anything": True} if rest["weight"] is not None and rest["reps"] is not None else None

    # the exercise was wrong ------------------------------------------------------------
    def _renamed(self, state, utterance_id, said):
        """"Actually, that was incline press". An unsaved set is changed as before; a saved one only when set, exercise and load basis are clear."""
        names = self._names(state)
        told = unfinished.rename(said, names)
        latest = self._latest(state)
        if not told or not latest or not rules.own_report(said) or state.get("draft") and not (told["old"] or told["place"]):
            return None
        figures = {k: told[k] for k in ("weight", "unit", "reps", "basis") if told[k] is not None}
        name, options = self._exercise_meant(told["exercise"], names)
        current, steady = self._context(state)
        if told["verb"] in ("mean", "meant") and current and current != latest["exercise"]:  # "moving on to curls" - "I meant squats"
            if told["new"] and not figures:
                return self._run(utterance_id, "0:part", lambda: self._introduce(state, *((told["guess"], told["new"]) if told["guess"] else (told["new"],))))
            if not name or figures:
                return None
            self._now_on(state, name, certain=True)
            self.moved_to = name
            self._store(state)
            return None
        kind, target, sure = self._set_meant(state, told, latest, current, steady)
        if kind == "candidate" and told["new"] and not told["unclear"] and not figures.keys() - {"basis"}:
            return self._run(utterance_id, "0:part", lambda: self._introduce(state, *((told["guess"], told["new"]) if told["guess"] else (told["new"],)), candidate=target))
        if kind == "candidate" and name and not told["unclear"] and not figures and name == self._candidate(state, target)["exercise"]:
            return self._run(utterance_id, "0:part", lambda: {"saved": False, "already": True, "exercise": name})  # said again: an answer, not silence
        if kind == "candidate":
            if not name or told["unclear"] or figures.keys() - {"basis"} or name == self._candidate(state, target)["exercise"]:
                return None
            return self._run(utterance_id, "0:part", lambda: self._rename_candidate(state, target, name, said, utterance_id))
        if told["verb"] == "is" and not told["sorry"] or told["verb"] == "did" and not told["sorry"]:  # "this is curls", "I did curls": news, not a correction
            return None

        def work():
            state["question"] = None
            if told["unclear"]:
                raise Rejected("not_caught", "a number did not fit")
            changes = {"exercise": name, **{("load_basis" if k == "basis" else k): v for k, v in figures.items()}}
            asks = {"kind": "rename", "target": target, "revision": self.records.row(target)["revision"] if target else None, "changes": changes, "guess": told["guess"], "new": told["new"], "options": options,
                    "sure": sure and not told["several"] and told["verb"] != "is" and not figures.keys() - {"basis"}, "checked": [], "asked": False}
            return self._rename(state, asks)
        return self._run(utterance_id, "0:part", work)

    def _exercise_meant(self, said, names):
        """(name, None), (None, several it could be) or (None, None)."""
        if not said or said in unfinished.NEEDS_MORE:
            return None, None
        name = self._known_as(normalize_exercise(said), names)
        fits = [n for n in names if set(_words(name)) < set(_words(n)) and set(_words(n)) - set(_words(name)) <= _EQUIPMENT]
        return (None, fits) if name not in names and not self.records.find_exercise(name) and len(fits) > 1 else (name, None)

    def _set_meant(self, state, told, latest, current, steady):
        """("candidate" or "saved", id or None, is that sure?) for "that", "the first one" or "the bench press set". Only this call's sets."""
        rows, waiting = self.records.session_sets(self.session_id), state["sets"]
        if not told["old"] and told["place"] in (None, -1):
            if "set_id" not in latest:
                return "candidate", latest["id"], True
            return "saved", latest["set_id"], not waiting and steady and current in (None, latest["exercise"])
        named = set(_words(told["old"])) if told["old"] else None
        pool = [r for r in rows if (named <= set(_words(r["exercise"])) if named else r["exercise"] == latest["exercise"])]
        unsaved = [c for c in waiting if (named <= set(_words(c["exercise"])) if named else c["exercise"] == latest["exercise"])]
        if not pool:
            return ("candidate", unsaved[0]["id"], True) if len(unsaved) == 1 and not told["place"] else ("saved", None, False)
        alone = len({r["exercise"] for r in (pool if named else rows)}) == 1 and not unsaved
        if told["place"] and told["place"] > 0:
            found = [r for r in pool if r["set_number"] == told["place"]]
            return "saved", found[0]["set_id"] if len(found) == 1 else None, alone and len(found) == 1
        return "saved", pool[-1]["set_id"], alone and (len(pool) == 1 or told["place"] == -1)

    def _rename_candidate(self, state, target, name, said, utterance_id):
        candidate = self._candidate(state, target)
        self._follow_rename(state, candidate["exercise"], name)
        state["question"], state["latest"] = None, {"candidate": target}
        candidate.update(exercise=name, load_basis=rules.stated_basis(said) or self.records.load_basis(name), clarified="named", uid=utterance_id)
        result = self._settle(state, candidate, self._known_sets({"sets": [c for c in state["sets"] if c is not candidate]}, name), rules.save_request(said), True)
        return {**result, "understood": self._values(candidate)} if result.get("candidate") else result

    def _follow_rename(self, state, old, new):
        """The exercise being done now was misheard, so it changes too. If the user has moved on since, it does not."""
        if self._context(state)[0] in (None, old):
            self._now_on(state, new, certain=True)

    def _rename(self, state, asks):
        """One step: ask for the first thing that is not clear, or change the row. Nothing is written before everything is clear."""
        def ask(step, code, **more):
            state["question"] = {**asks, "step": step, "asked": True}
            self._store(state)
            return {"ok": False, "saved": True, "code": code, **more}
        if asks["target"] is None:
            return ask("which", "which_set")
        row = self.records.row(asks["target"])
        if row["session_id"] != self.session_id:
            raise Rejected("unknown_set", "there is no such set in this call")
        if row["revision"] != asks["revision"]:  # changed since it was asked about
            state["question"] = None
            self._store(state)
            return {"ok": False, "saved": True, "code": "changed_since"}
        if not asks["sure"]:
            return ask("target", "rename_target", of=self.records.describe(row["id"]))
        changes = asks["changes"]
        name = changes["exercise"]
        if not name:
            if asks["options"]:
                return ask("name", "which_exercise", options=asks["options"])
            if asks.get("new") and not asks["guess"]:
                return ask("name", "exercise_new", new=asks["new"])
            return ask("name", "exercise_unclear", guess=asks["guess"]) if asks["guess"] else ask("name", "exercise_missing")
        new = {k: changes.get(k) if changes.get(k) is not None else row[k] for k in ("weight", "unit", "reps")}
        if name == row["exercise"] and all(new[k] == row[k] for k in new):
            state["question"] = None
            self._store(state)
            return {"saved": True, "already": True, "exercise": name}
        for field in ("weight", "reps"):
            meant = unfinished.alike(changes.get(field), [row[field]]) if field not in asks["checked"] else None
            if meant is not None:
                return ask("number", "alike", field=field, meant=meant, unit=new["unit"] if field == "weight" else "reps")
        basis = changes.get("load_basis")
        if basis is None and new["weight"] is not None and name != row["exercise"]:
            usual = self.records.load_basis(name)
            if usual != row["load_basis"] or usual == "unspecified":  # 50 in total is not 50 per hand
                return ask("basis", "basis_new", of={"exercise": name, "weight": new["weight"], "unit": new["unit"]})
        latest = (state["latest"] or {}).get("set_id") == row["id"]
        changed = self.records.correct_set(row["id"], changes.get("weight"), changes.get("unit"), basis, changes.get("reps"), exercise=name)
        if latest:
            self._follow_rename(state, row["exercise"], name)
        state["question"], state["latest"] = None, {"set_id": row["id"]}
        self._store(state)
        result = {"saved": True, "set": self.records.describe(row["id"]), "changed": changed}
        return self._said_back(result, name_it=True) if asks["asked"] else result

    def _rename_fits(self, asks, said):
        step, numbers = asks["step"], rules.numbers_of_a_set(said)
        if rules.abandons(said) or re.fullmatch(r"(?:no,? )?leave (?:it|that)(?: as it is| alone)?", said.lower().strip(" .!")):
            return True
        if said.strip().endswith("?") or len(rules.tokens(said)) > 9 or rules.save_request(said):
            return False
        if step in ("target", "which"):
            if step == "target" and (rules.confirms(said) or rules.answer(said) == "no"):
                return True
            return self._row_named(said) is not None
        if step == "name":
            return bool(asks["guess"] or asks.get("new")) and (rules.confirms(said) or rules.answer(said) == "no") or not numbers and (self._name_answered(asks, said) is not None or newnames.answered(said, self._names(self._load()))[2] is not None)
        if step == "number":
            return rules.confirms(said) or not numbers and rules.answer(said) == "no" or len(numbers) == 1 and unfinished.read(said, [])["only"]
        if not numbers and (rules.heard_basis(said) or rules.answer(said) == "no"):
            return True
        return rules.stated_basis(said) is not None and len(numbers) <= 1 and unfinished.read(said, [])["only"]

    def _name_answered(self, asks, said):
        exercise, guess = unfinished.name_in(re.sub(r"^(?:no|yes|yeah|it was|that was|it's)\b[ ,]*", "", re.sub(r"^(?:no|yes|yeah)\b[ ,]*", "", said.lower())), self._names(self._load()))
        within = [n for n in asks["options"] or () if set(_words(exercise or "")) and set(_words(exercise)) <= set(_words(n))]
        if len(within) == 1:
            return within[0]
        return None if within else self._exercise_meant(exercise, self._names(self._load()))[0]

    def _row_named(self, said):
        """The one saved set of this call that "the first one", "the bench press" or "the 50 pound one" means, or None."""
        state = self._load()
        rows, numbers = self.records.session_sets(self.session_id), rules.numbers_of_a_set(said)
        weight = re.search(r"\b(\d+(?:\.\d+)?) (?:lb|kg)\b", " ".join(rules.canonical(said)))
        told = unfinished.which(re.sub(r"\b\d+(?:\.\d+)? (?:lb|kg)\b", " ", " ".join(rules.canonical(said))), self._names(state))
        if told is None or not (told["place"] or told["old"] or weight) or numbers and not weight and not told["place"]:
            return None
        pool = [r for r in rows if (not told["old"] or set(_words(told["old"])) <= set(_words(r["exercise"]))) and (not weight or r["weight"] == float(weight[1]))]
        if told["place"] == -1:
            pool = pool[-1:]
        elif told["place"]:
            pool = [r for r in pool if r["set_number"] == told["place"]] if len({r["exercise"] for r in pool}) == 1 else pool[told["place"] - 1:told["place"]]
        return pool[0]["set_id"] if len(pool) == 1 else None

    def _rename_answered(self, state, asks, said):
        asks, step = {**asks, "changes": dict(asks["changes"]), "checked": list(asks["checked"])}, asks["step"]
        stated, numbers = rules.heard_basis(said) if step == "basis" else rules.stated_basis(said), rules.numbers_of_a_set(said)
        if rules.abandons(said) or re.search(r"\bleave\b", said.lower()) or step == "basis" and not stated:
            self._store(state)
            return {"ok": False, "saved": True, "code": "left"}
        if step in ("target", "which"):
            found = self._row_named(said)
            if found is None and rules.confirms(said):
                asks["sure"] = True
            elif found is None:
                if len(self.records.session_sets(self.session_id)) < 2:
                    self._store(state)
                    return {"ok": False, "saved": True, "code": "left"}
                asks["target"] = None
            else:
                asks.update(target=found, revision=self.records.row(found)["revision"], sure=True)
        elif step == "name":
            named = self._name_answered(asks, said)
            other = newnames.answered(said, self._names(state)) if not named else (None, None, None)
            asks["changes"]["exercise"] = named or ((asks["guess"] or asks.get("new")) if rules.confirms(said) else None)
            refused = asks["guess"] and asks.get("new") and not other[2]  # not the known one: the new name is asked about next
            asks.update(new=other[2] or (asks["new"] if refused else None), guess=other[1] if other[2] else None, options=None)
            if asks["changes"]["exercise"]:
                asks["changes"]["exercise"] = self._known_as(normalize_exercise(asks["changes"]["exercise"]), self._names(state))
        elif step == "number":
            field = "weight" if "weight" in asks["changes"] and "weight" not in asks["checked"] and unfinished.alike(asks["changes"]["weight"], [self.records.row(asks["target"])["weight"]]) is not None else "reps"
            meant = unfinished.alike(asks["changes"][field], [self.records.row(asks["target"])[field]])
            value = numbers[0] if numbers else meant if rules.confirms(said) else asks["changes"][field]
            asks["changes"][field] = int(value) if field == "reps" else float(value)
            asks["checked"].append(field)
        else:
            asks["changes"]["load_basis"] = stated
            if numbers:  # "25 per hand": the weight as it counts for this exercise
                asks["changes"]["weight"] = float(numbers[0])
                asks["changes"]["unit"] = unfinished.read(said, [])["unit"] or asks["changes"].get("unit")
                asks["checked"] = [f for f in asks["checked"] if f != "weight"]
        return self._rename(state, asks)

    def _abandoned(self, state, utterance_id, said):
        """"Never mind" drops an unfinished set; "scratch that" also the last unsaved one. Saved sets are never deleted by voice."""
        latest = state["latest"] or {}
        unsaved = latest.get("candidate") if "scratch" in said.lower() or "cancel" in said.lower() else None
        if not state.get("draft") and unsaved is None:
            return None

        def work():
            if not state.get("draft"):
                state["sets"] = [c for c in state["sets"] if c["id"] != unsaved]
                state["latest"] = {"candidate": state["sets"][-1]["id"]} if state["sets"] else None
            state["draft"] = state["question"] = None
            self._store(state)
            return {"saved": False, "candidate": True}
        return self._run(utterance_id, "0:part", work)

    def _keep(self, state, draft):
        if draft != state.get("draft") or draft is None:
            state["draft"] = draft
            self._store(state)

    def _take(self, state, draft, utterance_id, clarified, implied):
        """The pieces are together: from here on it is a set like any other."""
        name = self._known_as(normalize_exercise(draft["exercise"]), self._names(state))
        weight, unit = draft["weight"], draft["unit"]
        if weight is not None and unit is None:
            unit = self._usual_unit(name)
        basis = draft["basis"] or self.records.load_basis(name)
        self.records.check(weight, unit or ("lb" if weight is not None else None), basis, draft["reps"], 1)
        candidate = {"id": state["next"], "uid": utterance_id, "exercise": name, "weight": weight, "unit": unit if weight is not None else None, "load_basis": basis,
                     "reps": draft["reps"], "count": 1, "unsure": draft["unsure"], "pieces": True}
        if clarified:
            candidate["clarified"] = "named" if draft.get("named") else "yes"
        before = self._known_sets(state, name)
        state["next"] += 1
        state["sets"] = [*state["sets"], candidate][-MAX_CANDIDATES:]
        state["latest"] = {"candidate": candidate["id"]}
        if not implied:
            self._now_on(state, name, certain=clarified)
        result = self._settle(state, candidate, before, draft["save"], True)
        return {**result, "understood": self._values(candidate)} if result.get("candidate") else result

    def _known_sets(self, state, name):
        """Recent sets of this exercise, newest first: the unsaved ones and up to 12 saved ones. Only to judge how likely a number is."""
        found = self.records.find_exercise(name)
        rows = self.db.execute("SELECT id FROM sets WHERE profile_id=? AND exercise_id=? ORDER BY id DESC LIMIT 12", (self.profile_id, found["id"])).fetchall() if found else []
        return [c for c in reversed(state["sets"]) if c["exercise"] == name] + [self.records.describe(r["id"]) for r in rows]

    def _needs_weight(self, state, name):
        """Is a set of this exercise without a weight unfinished? For a new name nobody knows yet, so it is asked once."""
        if self.records.has_weights(name) or self._weighed(state, name):
            return True
        return not newnames.built_in(name) and not self._known_sets(state, name)

    def _introduce(self, state, name, other=None, candidate=None):
        """"New exercise, good mornings?" Nothing is stored before the yes. "other": the name to use if it is not the known one it resembles."""
        state["question"] = {"kind": "new", "name": None if other else name, "guess": name if other else None, "other": other, "candidate": candidate, "before": state.get("recent") or []}
        state["draft"] = None
        if candidate is None:
            state["recent"] = []
        self._store(state)
        return {"ok": False, "saved": False, **({"code": "exercise_unclear", "guess": name} if other else {"code": "exercise_new", "new": name})}

    def _new_answered(self, state, asks, said, utterance_id):
        candidate = self._candidate(state, asks["candidate"]) if asks["candidate"] else None
        if rules.abandons(said):
            state["recent"] = asks["before"]
            self._store(state)
            return {"ok": False, "saved": False, "code": "left"}
        known, guess, name = newnames.answered(said, self._names(state))
        if rules.confirms(said):
            known = asks["guess"] or self.records.ensure_exercise(asks["name"])["name"]
        elif name:
            return self._introduce({**state, "recent": asks["before"]}, *((guess, name) if guess else (name,)), candidate=asks["candidate"])
        elif not known:  # "no"
            if asks["guess"] and asks["other"]:
                return self._introduce({**state, "recent": asks["before"]}, asks["other"], candidate=asks["candidate"])
            state["question"] = {**asks, "name": None, "guess": None, "other": None}
            self._store(state)
            return {"ok": False, "saved": False, "code": "exercise_missing"}
        known = self._known_as(normalize_exercise(known), self._names(state))
        if candidate:
            return self._rename_candidate(state, candidate["id"], known, said, utterance_id)
        self._now_on(state, known, certain=True)
        self.moved_to = known
        self._store(state)
        return {"saved": False, "candidate": True}

    def _weighed(self, state, name):
        return any(c["exercise"] == name and c["weight"] is not None for c in state["sets"])

    def _settle(self, state, candidate, before, save, clear):
        """A new set: first any number that is probably its sound-alike ("sixteen" for "sixty"), then the usual rules."""
        for field in ("weight", "reps"):
            usual = [k[field] for k in before if field == "reps" or k["unit"] == candidate["unit"]] + ([10] if field == "reps" else [])
            meant = unfinished.alike(candidate[field], usual, factor=2) if field not in candidate.get("checked", ()) else None
            if meant is not None:
                candidate["was_unsure"], candidate["unsure"] = candidate["unsure"], True  # without an answer it can not become a record
                candidate["doubt"] = [field, meant]
                return self._ask_alike(state, "new", candidate["id"], {field: candidate[field]}, field, meant, candidate["unit"], save=save, clear=clear)
        if save:
            return self._with_read_back(state, self._save(state, [candidate]), candidate)
        return self._with_read_back(state, self._consider(state, candidate, clear), candidate)

    def _ask_alike(self, state, on, target, changes, field, meant, unit, **more):
        state["question"] = {"kind": "alike", "on": on, "target": target, "changes": changes, "field": field, "meant": meant, "unit": unit, **more}
        self._store(state)
        return {"ok": False, "saved": on == "saved", "code": "alike", "meant": meant, "unit": unit if field == "weight" else "reps"}

    def _with_read_back(self, state, result, candidate):
        """Once something unclear about a set is settled, it is said back once: from the stored row if it was saved."""
        if not candidate.get("clarified") or not result.get("ok", True) or result.get("ask") or result.get("best_guess"):
            return result
        values = result["sets"][-1] if result.get("sets") else self._values(candidate)
        name_it = candidate["clarified"] == "named"
        candidate["clarified"] = None  # said once
        self._store(state)
        return {**result, "read_back": {"set": {**{k: values[k] for k in ("exercise", "weight", "unit", "load_basis", "reps")}, "count": candidate.get("count", 1)}, "name_it": name_it}}

    def _still_open(self, state):
        """The set just put together from pieces, while it is the latest and not saved."""
        latest = self._candidate(state, (state["latest"] or {}).get("candidate"))
        return latest if latest and latest.get("pieces") else None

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
        before = self._known_sets(state, candidate["exercise"])
        state["next"] += 1
        state["question"] = None
        self._now_on(state, candidate["exercise"])
        state["sets"] = [*state["sets"], candidate][-MAX_CANDIDATES:]
        state["latest"] = {"candidate": candidate["id"]}
        return self._settle(state, candidate, before, rules.save_request(said), rules.clearly_done(rules.own_report(said)))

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
        for candidate in candidates:
            if candidate.get("doubt"):  # "Did you mean 60?" was never answered: asked again, never saved by guessing
                field, meant = candidate["doubt"]
                return self._ask_alike(state, "new", candidate["id"], {field: candidate[field]}, field, meant, candidate["unit"], save=True, clear=False)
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
        if kind == "rename":
            return self._rename_fits(question, said)
        if kind == "new":
            if rules.abandons(said):
                return True
            if rules.numbers_of_a_set(said) or said.strip().endswith("?") or rules.saves_earlier_set(said) or len(words) > 9:
                return False
            return (bool(question["name"] or question["guess"]) and (rules.confirms(said) or rules.answer(said) == "no")) or bool({*newnames.answered(said, self._names(self._load()))} - {None})
        if kind == "exercise":
            return len(words) <= 6 and not rules.numbers_of_a_set(said) and (rules.answer(said) is not None or unfinished.read(said, self._names(self._load()))["exercise"] is not None)
        if kind == "value":  # "What should it be?" - "65"
            return len(rules.numbers_of_a_set(said)) == 1 and unfinished.read(said, self._names(self._load()))["only"] and not said.strip().endswith("?") and not rules.clearly_done(said)
        if kind == "alike" and rules.saves_earlier_set(said):
            return True  # asked to save before the number is clear: it is asked again
        if kind == "alike" and len(words) <= 6 and not said.strip().endswith("?") and set(rules.numbers_of_a_set(said)) <= {float(question["meant"]), float(question["changes"][question["field"]])}:
            return bool(rules.numbers_of_a_set(said)) or rules.confirms(said) or rules.answer(said) == "no"
        if len(words) > 6 or said.strip().endswith("?") or rules.numbers_of_a_set(said):
            return False
        if kind == "unit":
            return len([u for u, spelled in rules.UNIT_WORDS.items() if spelled & set(words)]) == 1 and not rules.unsure(said)
        if kind == "basis":
            return rules.heard_basis(said) is not None
        if kind == "sure":
            return rules.answer(said) is not None
        return bool(_place(said) or re.search(r"\b(last|latest|both|all|them)\b", said.lower()) or self._named(said, self._load()))

    def _answered(self, state, question, said, utterance_id):
        kind = question["kind"]
        if kind == "rename":
            return self._rename_answered(state, question, said)
        if kind == "new":
            return self._new_answered(state, question, said, utterance_id)
        if kind == "basis":
            changed = self.records.correct_set(question["set_id"], load_basis=rules.heard_basis(said))
            self._store(state)
            return self._said_back({"saved": True, "set": self.records.describe(question["set_id"]), "changed": changed})
        if kind == "exercise":  # "Was that squats?" about what is being done now
            named = unfinished.read(said, self._names(state))["exercise"]
            name = self._known_as(normalize_exercise(named), self._names(state)) if named else question["guess"] if rules.answer(said) == "yes" else None
            if name is None:
                state["question"] = {"kind": "exercise", "guess": None}
                self._store(state)
                return {"ok": False, "saved": False, "code": "exercise_missing"}
            self._now_on(state, name, certain=True)
            self.moved_to = name
            self._store(state)
            return {"saved": False, "candidate": True}
        if kind == "value":
            new, value = unfinished.read(said, self._names(state)), rules.numbers_of_a_set(said)[0]
            field = "weight" if new["weight"] is not None else "reps" if new["reps"] is not None else question["field"]
            current = self.records.row(question["target"]) if question["on"] == "saved" else self._candidate(state, question["target"])
            if field == "reps" and value != int(value):
                raise Rejected("nothing_to_change", "what should it be instead?")
            changes = {field: int(value) if field == "reps" else value, **({"unit": new["unit"]} if new["unit"] and new["unit"] != current["unit"] else {})}
            meant = unfinished.alike(changes[field], [current[field]])
            if meant is not None:
                return self._ask_alike(state, question["on"], question["target"], changes, field, meant, changes.get("unit") or current["unit"], save=False)
            return self._change(state, question["on"], question["target"], changes, said, utterance_id)
        if kind == "alike":  # "Did you mean 60?" - a yes or that number; otherwise it stays as it was heard
            if rules.saves_earlier_set(said):
                state["question"] = {**question, "save": True}
                self._store(state)
                return {"ok": False, "saved": question["on"] == "saved", "code": "alike", "meant": question["meant"], "unit": question["unit"] if question["field"] == "weight" else "reps"}
            said_number = rules.numbers_of_a_set(said)
            value = said_number[0] if said_number else question["meant"] if rules.confirms(said) else question["changes"][question["field"]]
            value = int(value) if question["field"] == "reps" else value
            if question["on"] == "new":
                candidate = self._candidate(state, question["target"])
                candidate.pop("doubt", None)
                candidate.update({question["field"]: value, "unsure": candidate.pop("was_unsure", False), "clarified": candidate.get("clarified") or "yes",
                                  "checked": [*candidate.get("checked", ()), question["field"]]})
                result = self._settle(state, candidate, self._known_sets({"sets": [c for c in state["sets"] if c["id"] != candidate["id"]]}, candidate["exercise"]), question["save"], question["clear"])
                return {**result, "understood": self._values(candidate)} if result.get("candidate") else result
            changes = {**question["changes"], question["field"]: value}
            if question["on"] == "candidate":
                self._candidate(state, question["target"])["clarified"] = "yes"
            result = self._change(state, question["on"], question["target"], changes, "save that" if question["save"] else said, utterance_id)
            return self._said_back(result) if question["on"] == "saved" else result
        if kind == "which":
            chosen = self._select(state, said, asked=True)
            if not chosen:
                return {"saved": True, "already": True}
            chosen[-1]["clarified"] = "named"
            result = self._save(state, chosen)
            return self._with_read_back(state, result, chosen[-1]) if len(chosen) == 1 else result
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
                candidate["clarified"] = candidate.get("clarified") or "yes"
            if not question["save"]:
                result = self._with_read_back(state, self._consider(state, chosen[0], question["clear"]), chosen[0])
                return {**result, "understood": self._values(chosen[0])} if result.get("candidate") else result
        saving = [c for c in state["sets"] if c["id"] in question["save"]]
        result = self._save(state, saving)
        return self._with_read_back(state, result, saving[0]) if kind == "unit" and len(saving) == 1 else result

    @staticmethod
    def _said_back(result, name_it=False):
        """A saved set whose doubt was just settled, said once from the stored row."""
        return result if result.get("best_guess") else {**result, "read_back": {"set": {k: result["set"][k] for k in ("exercise", "weight", "unit", "load_basis", "reps")}, "name_it": name_it}}

    def _named(self, said, state):
        """The words that name an exercise here, so "save the curls" never means the press. "Good" alone does not name good mornings."""
        words, names = set(_words(said)), self._names(state)
        mine = unfinished.own_name(_words(said), names)[0]
        others = {w for n in names if newnames.built_in(n) or set(_words(n)) & _LIFT_WORDS for w in _words(n)} - _EQUIPMENT
        return words & (_LIFT_WORDS | others) | (set(_words(mine)) if mine else set())

    def _select(self, state, said, asked=False):
        """The candidates a save request means. None if that set is already saved. Unclear: rejected."""
        lowered, spoken = said.lower(), set(_words(said))
        named = self._named(said, state)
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
        if name not in names and not newnames.built_in(name):
            raise Rejected("exercise_missing", "a new name needs the user's yes first")
        said_words = set(_words(said))
        named = self._named(said, state)
        current, sure = self._context(state)
        goes_on = previous and previous["exercise"] == name and named <= set(_words(name)) and (current in (None, name) or bool(named))  # "same weight, nine reps"
        goes_on = goes_on or not named and sure and current == name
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
        same = [n for n in names if newnames.key(n) == newnames.key(name)]  # "Kettle bell swing" is "kettlebell swings"
        if len(same) == 1:
            return same[0]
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
            again = next((f for f in ("weight", "reps") if args.get(f) is not None and float(args[f]) in rules.numbers_of_a_set(own)), None)
            if again:  # say what was understood, so the user knows which word went wrong
                state["question"] = {"kind": "value", "on": kind, "target": target, "field": again}
                self._store(state)
                return {"ok": False, "saved": kind == "saved", "code": "same_value", "same": {again: current[again], "unit": current["unit"]}}
            raise Rejected("nothing_to_change", "what should it be instead?")
        for field in ("weight", "reps"):
            meant = unfinished.alike(changes.get(field), [current[field]])
            if meant is not None:
                return self._ask_alike(state, kind, target, changes, field, meant, changes.get("unit") or current["unit"], save=rules.save_request(said))
        return self._change(state, kind, target, changes, said, utterance_id)

    def _change(self, state, kind, target, changes, said, utterance_id):
        if kind == "saved":
            return self._change_row(state, target, changes, rules.unsure(said))
        current = self._candidate(state, target)
        new = {**current, **changes, "uid": utterance_id, "unsure": current["unsure"] or rules.unsure(said)}
        self.records.check(new["weight"], new["unit"] or ("lb" if new["weight"] is not None else None), new["load_basis"], new["reps"], new["count"])
        state["sets"] = [new if c["id"] == target else c for c in state["sets"]]
        state["latest"] = {"candidate": target}
        if rules.save_request(said):
            return self._with_read_back(state, self._save(state, [new]), new)
        if new.get("clarified"):
            result = self._with_read_back(state, self._consider(state, new, clear=False), new)
            return {**result, "understood": self._values(new)} if result.get("candidate") else result
        result = self._consider(state, new, clear=False)  # a changed figure is confirmed before it becomes a record
        return {**result, "understood": self._values(new)} if result.get("candidate") else result  # the card must not show the old figure

    def _reported_as_change(self, args, said, utterance_id, state):
        """The model asked for a change, but a new set was told: it must never overwrite an earlier one."""
        if any(c["uid"] == utterance_id for c in state["sets"]) or self.db.execute(
                "SELECT 1 FROM applied WHERE profile_id=? AND session_id=? AND utterance_id=? AND call_key LIKE '%:log_completed_set'",
                (self.profile_id, self.session_id, utterance_id)).fetchone():
            return {"saved": False, "candidate": True}  # already taken from this same sentence
        latest, named = self._latest(state), self._named(said, state)
        fits = [n for n in self._names(state) if named and named <= set(_words(n))]
        current, sure = self._context(state)
        if not named and current:
            if not sure:
                raise Rejected("exercise_missing", "which exercise was it?")
            name = current
        elif latest and named <= set(_words(latest["exercise"])):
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
        named = self._named(said, state)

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
        named = args.get("exercise") if self._named(said, state) else None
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
