"""Workout records. Every query is bound to one profile chosen by the server.

Deterministic rules live here; no SDK, transport or model knowledge.
"""
import re

from . import db as database

KG_PER_LB = 0.45359237
SAME_KG = 0.05  # weights closer than this are the same weight
LOAD_BASES = ("per_hand", "total", "unspecified")


class Rejected(ValueError):
    """Invalid or ambiguous request. Nothing was written."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def normalize_exercise(name):
    cleaned = " ".join(re.sub(r"[^a-z0-9]+", " ", name.lower()).split()) if isinstance(name, str) else ""
    if not cleaned or len(cleaned) > 80:
        raise Rejected("exercise_missing", "which exercise was it?")
    return cleaned


def default_load_basis(name):
    """Conventions, not facts: a dumbbell weight is said per hand, a barbell weight is the total."""
    if "dumbbell" in name:
        return "per_hand"
    return "total" if "barbell" in name else "unspecified"


def _number(value, name, low, high, integer=False):
    if integer and isinstance(value, float) and value.is_integer():
        value = int(value)
    kinds = (int,) if integer else (int, float)
    if isinstance(value, bool) or not isinstance(value, kinds) or not low <= value <= high:
        raise Rejected(f"bad_{name}", f"{name} must be a number from {low} to {high}")
    return value


def _checked(weight, unit, load_basis, reps):
    if reps is not None:
        reps = _number(reps, "reps", 1, 200, integer=True)
    if weight is not None:
        weight = float(_number(weight, "weight", 0.5, 2000))
        if unit not in ("lb", "kg"):
            raise Rejected("unit_missing", "was that pounds or kilograms?")
    elif unit is not None:
        raise Rejected("weight_missing", "a unit was given without a weight")
    if load_basis not in LOAD_BASES:
        raise Rejected("bad_load_basis", "load basis must be per_hand, total or unspecified")
    weight_kg = None if weight is None else weight * (KG_PER_LB if unit == "lb" else 1.0)
    return weight, unit, weight_kg, load_basis, reps


class Records:
    def __init__(self, connection, profile_id):
        self.db, self.profile_id = connection, profile_id

    # exercises ---------------------------------------------------------------
    def exercise_names(self):
        rows = self.db.execute("SELECT name FROM exercises WHERE profile_id=? ORDER BY name", (self.profile_id,))
        return [r["name"] for r in rows]

    def find_exercise(self, name):
        name = normalize_exercise(name)
        row = self.db.execute(
            "SELECT e.* FROM exercises e LEFT JOIN exercise_aliases a ON a.profile_id=e.profile_id AND a.exercise_id=e.id "
            "WHERE e.profile_id=? AND (e.name=? OR a.alias=?) LIMIT 1", (self.profile_id, name, name)).fetchone()
        return dict(row) if row else None

    def ensure_exercise(self, name):
        found = self.find_exercise(name)
        if found:
            return found
        name = normalize_exercise(name)
        self.db.execute("INSERT INTO exercises (profile_id, name, load_basis) VALUES (?,?,?)", (self.profile_id, name, default_load_basis(name)))
        return self.find_exercise(name)

    def load_basis(self, name):
        found = self.find_exercise(name)
        return found["load_basis"] if found else default_load_basis(normalize_exercise(name))

    def has_weights(self, name):
        found = self.find_exercise(name)
        return bool(found) and self.db.execute("SELECT 1 FROM sets WHERE profile_id=? AND exercise_id=? AND weight_kg IS NOT NULL LIMIT 1",
                                               (self.profile_id, found["id"])).fetchone() is not None

    @staticmethod
    def check(weight, unit, load_basis, reps, count):
        """Raise Rejected if these could not be stored."""
        _checked(weight, unit, load_basis, reps)
        _number(count, "sets", 1, 10, integer=True)

    def add_alias(self, alias, exercise):
        target = self.find_exercise(exercise)
        if not target:
            raise Rejected("unknown_exercise", "no such exercise")
        self.db.execute("INSERT INTO exercise_aliases VALUES (?,?,?)", (self.profile_id, normalize_exercise(alias), target["id"]))

    def _learn_basis(self, exercise, load_basis):
        """The first time the user says how an exercise is counted, it is remembered, earlier sets included."""
        if exercise["load_basis"] == "unspecified" and load_basis != "unspecified":
            self.db.execute("UPDATE exercises SET load_basis=? WHERE id=? AND profile_id=?", (load_basis, exercise["id"], self.profile_id))
            self.db.execute("UPDATE sets SET load_basis=?, revision=revision+1, updated_at=? WHERE exercise_id=? AND profile_id=? "
                            "AND load_basis='unspecified'", (load_basis, database.now(), exercise["id"], self.profile_id))

    # sets ----------------------------------------------------------------------
    def row(self, set_id):
        row = self.db.execute(
            "SELECT s.*, e.name AS exercise FROM sets s JOIN exercises e ON e.id=s.exercise_id WHERE s.id=? AND s.profile_id=?",
            (set_id, self.profile_id)).fetchone()
        if row is None:
            raise Rejected("unknown_set", "there is no such set")
        return dict(row)

    def describe(self, set_id):
        row = self.row(set_id)
        keep = ("session_id", "exercise", "weight", "unit", "load_basis", "reps", "set_number", "revision", "performed_at")
        return {"set_id": set_id, **{k: row[k] for k in keep}, "record": self.personal_record(set_id)}

    def session_sets(self, session_id):
        rows = self.db.execute("SELECT id FROM sets WHERE profile_id=? AND session_id=? ORDER BY id", (self.profile_id, session_id))
        return [self.describe(r["id"]) for r in rows.fetchall()]

    def log_sets(self, session_id, exercise, weight=None, unit=None, load_basis=None, reps=None, count=1):
        """Call inside a transaction. Set numbers are counted here."""
        target = self.ensure_exercise(exercise)
        if load_basis in (None, "unspecified"):
            load_basis = target["load_basis"]
        weight, unit, weight_kg, load_basis, reps = _checked(weight, unit, load_basis, reps)
        self._learn_basis(target, load_basis)
        count = _number(count, "sets", 1, 10, integer=True)
        stamp, ids = database.now(), []
        for _ in range(count):
            done = self.db.execute("SELECT COUNT(*) FROM sets WHERE profile_id=? AND session_id=? AND exercise_id=?",
                                   (self.profile_id, session_id, target["id"])).fetchone()[0]
            cursor = self.db.execute(
                "INSERT INTO sets (profile_id, session_id, exercise_id, weight, unit, weight_kg, load_basis, reps, set_number, performed_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (self.profile_id, session_id, target["id"], weight, unit, weight_kg, load_basis, reps, done + 1, stamp, stamp))
            ids.append(cursor.lastrowid)
        return ids

    def correct_set(self, set_id, weight=None, unit=None, load_basis=None, reps=None, exercise=None):
        """Call inside a transaction. Returns later sets whose record status changed, of both exercises if the exercise was wrong.

        The set keeps its id and the time it was done.
        """
        old = self.row(set_id)
        if weight is None and unit is None and load_basis is None and reps is None and exercise is None:
            raise Rejected("nothing_to_change", "what should it be instead?")
        target = self.ensure_exercise(exercise) if exercise is not None else self.find_exercise(old["exercise"])
        later = [r["id"] for r in self.db.execute("SELECT id FROM sets WHERE profile_id=? AND exercise_id IN (?,?) AND id>? ORDER BY id",
                                                  (self.profile_id, old["exercise_id"], target["id"], set_id)).fetchall()]
        before = {i: self.personal_record(i)["is_record"] for i in later}
        values = _checked(old["weight"] if weight is None else weight, old["unit"] if unit is None else unit,
                          old["load_basis"] if load_basis is None else load_basis, old["reps"] if reps is None else reps)
        if load_basis is not None:
            self._learn_basis(target, values[3])
        self.db.execute("UPDATE sets SET exercise_id=?, weight=?, unit=?, weight_kg=?, load_basis=?, reps=?, revision=revision+1, updated_at=? "
                        "WHERE id=? AND profile_id=?", (target["id"], *values, database.now(), set_id, self.profile_id))
        if target["id"] != old["exercise_id"]:
            for exercise_id in (old["exercise_id"], target["id"]):
                self._renumber(old["session_id"], exercise_id, set_id)
        return [self.describe(i) for i in later if self.personal_record(i)["is_record"] != before[i]]

    def _renumber(self, session_id, exercise_id, moved):
        """A set that changed its exercise leaves a gap in one and joins the other: both are counted again in the order they were done."""
        rows = self.db.execute("SELECT id, set_number FROM sets WHERE profile_id=? AND session_id=? AND exercise_id=? ORDER BY id",
                               (self.profile_id, session_id, exercise_id)).fetchall()
        for number, row in enumerate(rows, 1):
            if row["set_number"] != number:
                self.db.execute("UPDATE sets SET set_number=?, revision=revision+?, updated_at=? WHERE id=? AND profile_id=?",
                                (number, row["id"] != moved, database.now(), row["id"], self.profile_id))

    # records -------------------------------------------------------------------
    def personal_record(self, set_id):
        """A record is a heavier weight than ever before, at any rep count, and so is an exercise's first weight.

        Compared with earlier sets of the same exercise and load basis, in kilograms.
        """
        current = self.row(set_id)
        if current["weight_kg"] is None or current["load_basis"] == "unspecified":
            return {"is_record": False, "reason": "not_comparable"}
        earlier = self.db.execute(
            "SELECT weight_kg FROM sets WHERE profile_id=? AND exercise_id=? AND load_basis=? AND id<? "
            "AND weight_kg IS NOT NULL",
            (self.profile_id, current["exercise_id"], current["load_basis"], set_id)).fetchall()
        if not earlier:
            other = self.db.execute("SELECT 1 FROM sets WHERE profile_id=? AND exercise_id=? AND id<? AND weight_kg IS NOT NULL LIMIT 1",
                                    (self.profile_id, current["exercise_id"], set_id)).fetchone()
            # Only counted another way before ("total" after "per side"): neither first nor comparable.
            return {"is_record": False, "reason": "first_comparable_set"} if other else {"is_record": True, "kind": "first_set"}
        if current["weight_kg"] > max(r["weight_kg"] for r in earlier) + SAME_KG:
            return {"is_record": True, "kind": "heaviest_weight"}
        return {"is_record": False, "reason": "does_not_beat_best"}

    def records_held(self):
        """The heaviest set of each exercise and load basis; the first time it was reached."""
        rows = self.db.execute("SELECT id, exercise_id, load_basis, weight_kg FROM sets WHERE profile_id=? AND weight_kg IS NOT NULL "
                               "AND load_basis != 'unspecified' ORDER BY id", (self.profile_id,)).fetchall()
        best = {}
        for row in rows:
            key = (row["exercise_id"], row["load_basis"])
            if key not in best or row["weight_kg"] > best[key]["weight_kg"] + SAME_KG:
                best[key] = row
        return [self.describe(row["id"]) for row in best.values()]

    # history -------------------------------------------------------------------
    def history(self, session_id, exercise, scope="all"):
        """'current' is this call. 'previous' is the latest earlier call that has the exercise."""
        if scope not in ("current", "previous", "all"):
            raise Rejected("bad_scope", "scope must be current, previous or all")
        target = self.find_exercise(exercise)
        result = {"exercise": target["name"] if target else normalize_exercise(exercise), "scope": scope,
                  "found": False, "current": [], "previous": None}
        if not target:
            return result
        rows = self.db.execute(
            "SELECT s.id AS set_id, s.session_id, s.weight, s.unit, s.load_basis, s.reps, x.started_at FROM sets s "
            "JOIN sessions x ON x.id=s.session_id WHERE s.profile_id=? AND s.exercise_id=? ORDER BY s.id",
            (self.profile_id, target["id"])).fetchall()
        result["found"] = bool(rows)
        keep = ("set_id", "weight", "unit", "load_basis", "reps")
        if scope != "previous":
            result["current"] = [{k: r[k] for k in keep} for r in rows if r["session_id"] == session_id]
        earlier = [r for r in rows if r["session_id"] != session_id]
        if scope != "current" and earlier:
            latest = max(earlier, key=lambda r: (r["started_at"], r["set_id"]))["session_id"]
            chosen = [r for r in earlier if r["session_id"] == latest]
            result["previous"] = {"date": chosen[0]["started_at"][:10], "sets": [{k: r[k] for k in keep} for r in chosen]}
        return result
