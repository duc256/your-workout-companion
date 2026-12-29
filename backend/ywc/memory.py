"""Personal memory: what is kept, for whom, and who may change it.

Every statement is bound to one profile chosen by the server. The model can only propose; the user's own words decide
(memory_text.py). Nothing here touches workout records. Every change commits before it is reported.
"""
import contextlib
import json
import secrets
import time
from datetime import date, datetime, timedelta

from . import db as database
from . import memory_speech as speech
from . import memory_text as reading

CONSENT_VERSION = 1  # the text the user agreed to; see docs/memory.md
CATEGORIES = ("event", "person", "preference", "goal", "feeling", "note")
MAX_TEXT, MAX_RECALL, CONFIRM_S = 200, 3, 60
FOLLOW_UP_DAYS = (-14, 2)  # an event up to two weeks ago or two days ahead


class MemoryError_(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def local_now():
    return datetime.now().astimezone()


class Memories:
    def __init__(self, connection, profile_id, clock=local_now):
        self.db, self.profile_id, self.clock = connection, profile_id, clock

    @property
    def today(self):
        return self.clock().date()

    # consent -------------------------------------------------------------------------------
    def settings(self):
        row = self.db.execute("SELECT memory_on, memory_followups, memory_consent FROM profiles WHERE id=?", (self.profile_id,)).fetchone()
        return {"on": bool(row["memory_on"]), "followups": bool(row["memory_on"] and row["memory_followups"]), "consent": row["memory_consent"]}

    def public_settings(self):
        now = self.settings()
        return {"on": now["on"], "followups": now["followups"], "count": self.count()}

    def switch(self, on):
        """Turning off also ends follow-ups. Turning on again never revives them."""
        with database.transaction(self.db):
            if self.settings()["on"] != on:
                self.db.execute("UPDATE profiles SET memory_on=?, memory_followups=0, memory_consent=memory_consent+1 WHERE id=?", (int(on), self.profile_id))

    def set_followups(self, on):
        with database.transaction(self.db):
            if on and not self.settings()["on"]:
                raise MemoryError_("memory_off", "turn personal memory on first")
            self.db.execute("UPDATE profiles SET memory_followups=? WHERE id=?", (int(on), self.profile_id))

    def paused(self, session_id):
        row = self.db.execute("SELECT memory_paused FROM sessions WHERE id=? AND profile_id=?", (session_id, self.profile_id)).fetchone()
        return bool(row and row["memory_paused"])

    def pause(self, session_id, on):
        self.db.execute("UPDATE sessions SET memory_paused=? WHERE id=? AND profile_id=?", (int(on), session_id, self.profile_id))

    # reading ----------------------------------------------------------------------------------
    def _item(self, row):
        return {**{k: row[k] for k in ("id", "category", "subject", "said_on", "event_from", "event_to", "mentioned_at", "revision", "session_id", "utterance_id")},
                "sensitive": bool(row["sensitive"]), "fact": json.loads(row["fact"]), "created_at": row["created_at"], "updated_at": row["updated_at"]}

    def _rows(self, where="", values=()):
        return [self._item(r) for r in self.db.execute(f"SELECT * FROM memories WHERE profile_id=? {where} ORDER BY id", (self.profile_id, *values))]

    def get(self, memory_id):
        found = self._rows("AND id=?", (memory_id,))
        return found[0] if found else None

    def count(self):
        return self.db.execute("SELECT COUNT(*) FROM memories WHERE profile_id=?", (self.profile_id,)).fetchone()[0]

    def text(self, item):
        return speech.sentence(item, self.today)

    def describe(self, item, hide=False):
        """What a client may show. On the call screen a sensitive memory is announced without its content."""
        text = None if hide and item["sensitive"] else self.text(item)
        return {"memory_id": item["id"], "category": item["category"], "sensitive": item["sensitive"], "revision": item["revision"], "text": text,
                "edit_text": None if text is None else speech.short(item, self.today),
                "created_at": item["created_at"], "updated_at": item["updated_at"]}

    def listing(self, query="", category=None):
        """The memory page. Works while memory is off: looking and deleting must stay possible."""
        wanted = set(reading.words(query))
        items = [i for i in self._rows() if (not category or i["category"] == category) and wanted <= set(reading.words(self.text(i))) | set(reading.terms(i["fact"]))]
        return [self.describe(i) for i in reversed(items)]

    def current(self, taken):
        """Are these memories, {id: revision}, still allowed in a prompt or in speech? Asked again right before use."""
        return self.settings()["on"] and all((item := self.get(i)) is not None and item["revision"] == revision for i, revision in taken.items())

    def search(self, ask):
        """The few memories a question means, newest first. Sensitive ones only if the question names them."""
        if not self.settings()["on"]:
            return []
        items = [i for i in self._rows() if not ask["category"] or i["category"] == ask["category"]]
        if ask["terms"]:
            wanted = set(ask["terms"])
            scored = [(len(wanted & set(reading.terms(i["fact"]))), i) for i in items]
            best = max((s for s, _ in scored), default=0)
            found = [i for s, i in scored if s and s == best and (not i["sensitive"] or wanted <= set(reading.terms(i["fact"])))]
        else:
            found = [i for i in items if not i["sensitive"] and (ask["like"] is None or i["fact"].get("like") == ask["like"])]
        return found[::-1][:MAX_RECALL]

    def tastes(self):
        """(a like, some dislikes) that may quietly shape content. Never sensitive, never attributed."""
        if not self.settings()["on"]:
            return None, []
        items = [i for i in reversed(self._rows("AND category='preference' AND sensitive=0"))
                 if i["fact"]["kind"] == "preference" and reading.everyday("preference", i["fact"])]
        return next((i for i in items if i["fact"]["like"]), None), [i for i in items if not i["fact"]["like"]][:2]

    # saving -------------------------------------------------------------------------------------------
    def seen(self, session_id, utterance_id):
        return self.db.execute("SELECT 1 FROM memory_ops WHERE profile_id=? AND session_id=? AND utterance_id=? AND part='block'",
                               (self.profile_id, session_id, utterance_id)).fetchone() is not None

    def block(self, session_id, utterance_id):
        """Nothing from this utterance may be kept, now or on a repeat."""
        self.db.execute("INSERT OR IGNORE INTO memory_ops VALUES (?,?,?,'block',NULL)", (self.profile_id, session_id, utterance_id))

    def from_utterance(self, session_id, utterance_id):
        return self._rows("AND session_id=? AND utterance_id=?", (session_id, utterance_id))

    def from_session(self, session_id):
        return self._rows("AND session_id=?", (session_id,))

    def _write(self, candidate, session_id, utterance_id, source, sensitive, replace=None):
        fact, stamp = candidate["fact"], database.now()
        dates = (fact.get("from"), fact.get("to")) if fact["kind"] == "event" else (None, None)
        values = (candidate["category"], candidate["subject"], json.dumps(fact), int(sensitive), source, session_id, utterance_id, self.today.isoformat(), *dates, stamp)
        if replace is not None:
            self.db.execute("UPDATE memories SET category=?, subject=?, fact=?, sensitive=?, source=?, session_id=?, utterance_id=?, said_on=?, event_from=?, event_to=?, updated_at=?, "
                            "mentioned_at=NULL, revision=revision+1 WHERE id=? AND profile_id=?", (*values, replace, self.profile_id))
            return replace
        return self.db.execute("INSERT INTO memories (category, subject, fact, sensitive, source, session_id, utterance_id, said_on, event_from, event_to, updated_at, created_at, profile_id) "
                               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (*values, stamp, self.profile_id)).lastrowid

    def _place(self, candidate, correcting):
        """("new"|"same"|"update"|"ask", memory): is this fact already here, a newer version, or unclear?"""
        fact = candidate["fact"]
        matches = self._rows("AND subject=?", (candidate["subject"],))
        if fact["kind"] == "event":
            matches = [m for m in matches if not speech.is_past(m["fact"], self.today) or m["fact"]["past"] and fact["past"]]
        if not matches:
            return "new", None
        ignore = ("definite", "words") if fact.get("from") else ("definite",)
        for match in matches:
            if {k: v for k, v in match["fact"].items() if k not in ignore} == {k: v for k, v in fact.items() if k not in ignore}:
                return "same", match
        if len(matches) > 1:
            return "ask", matches
        if correcting or fact["kind"] in ("preference", "favorite") or fact.get("definite") or fact["kind"] == "event" and not matches[0]["fact"]["from"]:
            return "update", matches[0]
        return "ask", matches

    def save(self, candidate, session_id, utterance_id, part, source, sensitive=False, consent=None, correcting=False, target=None):
        """One fact, one transaction. Returns {"action": "saved"|"updated"|"none"|"ask", "item"?}."""
        with database.transaction(self.db):
            now = self.settings()
            if not now["on"] or consent is not None and consent != now["consent"] or self.paused(session_id) or self.seen(session_id, utterance_id):
                return {"action": "none"}
            if self.db.execute("SELECT 1 FROM memory_ops WHERE profile_id=? AND session_id=? AND utterance_id=? AND part=?",
                               (self.profile_id, session_id, utterance_id, part)).fetchone():
                return {"action": "none", "repeat": True}
            if target is not None:
                place, match = ("update", self.get(target)) if target else ("new", None)
                if place == "update" and match is None:
                    return {"action": "none"}
            else:
                place, match = self._place(candidate, correcting)
            if place == "ask":
                return {"action": "ask", "matches": match}
            memory_id = match["id"] if place == "same" else self._write(candidate, session_id, utterance_id, source, sensitive, match["id"] if place == "update" else None)
            self.db.execute("INSERT INTO memory_ops VALUES (?,?,?,?,?)", (self.profile_id, session_id, utterance_id, part, memory_id))
        return {"action": {"new": "saved", "same": "none", "update": "updated"}[place], "item": self.get(memory_id)}

    def propose(self, args, said, session_id, utterance_id, consent):
        """The model thinks something is worth keeping. It is kept only if the user's words say it plainly and both agree."""
        if not isinstance(args, dict) or set(args) - {"quote", "category", "sensitive"} or not isinstance(args.get("quote"), str) or args.get("category") not in CATEGORIES:
            return []
        if args.get("sensitive") is not False or reading.sensitivity(said) != "plain":
            return []
        spoken, quote = reading.rules.tokens(said), reading.rules.tokens(args["quote"])
        if not quote or not any(spoken[i:i + len(quote)] == quote for i in range(len(spoken))):
            return []
        results = []
        for number, candidate in enumerate(reading.parse(said, self.today)):
            wanted = [w for w in reading.terms(candidate["fact"]) if w in reading.words(candidate["clause"])]
            if candidate["category"] == args["category"] and reading.everyday(candidate["category"], candidate["fact"]) and wanted and set(wanted) <= set(reading.words(args["quote"])):
                results.append({**self.save(candidate, session_id, utterance_id, f"auto{number}", "auto", consent=consent), "candidate": candidate, "part": f"auto{number}"})
        return results

    # changing and deleting ---------------------------------------------------------------------------------
    def edit(self, memory_id, text, revision):
        """Typed on the memory page."""
        text = reading.flat(text)
        if not 3 <= len(text) <= MAX_TEXT:
            raise MemoryError_("bad_text", f"use 3 to {MAX_TEXT} characters")
        level = reading.sensitivity(text)
        if level == "secret":
            raise MemoryError_("secret", "passwords and account numbers are never kept")
        with database.transaction(self.db):
            item = self.get(memory_id)
            if item is None:
                raise MemoryError_("not_found", "that memory is gone")
            if item["revision"] != revision:
                raise MemoryError_("changed", "that memory was changed in the meantime")
            if text.rstrip(".") in (self.text(item).rstrip("."), speech.short(item, self.today).rstrip(".")):
                return item
            candidate, old = reading.typed(text, self.today), item["fact"]
            if candidate["fact"]["kind"] == "event" and old["kind"] == "event" and candidate["fact"]["words"] == old["words"]:
                candidate["fact"].update({k: old[k] for k in ("from", "to", "words")})  # "next Wednesday" still means the one it meant
            if candidate["fact"]["kind"] == "feeling" and old["kind"] == "feeling":
                candidate["fact"]["on"] = old["on"]
                candidate["subject"] = f"feeling:{old['on']}:{candidate['fact']['said']}"
            self._write(candidate, None, None, "edited", item["sensitive"] or level != "plain", memory_id)
            self.db.execute("UPDATE memories SET said_on=? WHERE id=?", (item["said_on"], memory_id))
        return self.get(memory_id)

    def delete(self, memory_id, revision=None):
        with database.transaction(self.db):
            item = self.get(memory_id)
            if item is None:
                return False
            if revision is not None and item["revision"] != revision:
                raise MemoryError_("changed", "that memory was changed in the meantime")
            if item["utterance_id"]:  # a repeat of the same sentence must not bring it back
                self.block(item["session_id"], item["utterance_id"])
            self.db.execute("DELETE FROM memories WHERE id=? AND profile_id=?", (memory_id, self.profile_id))
        return True

    def delete_all(self):
        with database.transaction(self.db):
            ids = [r["id"] for r in self.db.execute("SELECT id FROM memories WHERE profile_id=?", (self.profile_id,))]
            self.db.execute("INSERT OR IGNORE INTO memory_ops SELECT profile_id, session_id, utterance_id, 'block', NULL FROM memories WHERE profile_id=? AND utterance_id IS NOT NULL",
                            (self.profile_id,))
            self.db.execute("DELETE FROM memories WHERE profile_id=?", (self.profile_id,))
        with contextlib.suppress(Exception):
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # do not leave the deleted text in the log file
        return ids

    # follow-ups -----------------------------------------------------------------------------------------------
    def due(self, session_id):
        """At most one event worth a friendly question, and at most one per call. Each memory is brought up once."""
        now = self.settings()
        row = self.db.execute("SELECT memory_followed, memory_paused FROM sessions WHERE id=? AND profile_id=?", (session_id, self.profile_id)).fetchone()
        if not now["followups"] or not row or row["memory_followed"] or row["memory_paused"]:
            return None
        first, last = (self.today + timedelta(days=d) for d in FOLLOW_UP_DAYS)
        for item in reversed(self._rows("AND category='event' AND sensitive=0 AND mentioned_at IS NULL AND event_from=event_to")):
            if first <= date.fromisoformat(item["event_from"]) <= last and item["event_from"] != self.today.isoformat() and item["session_id"] != session_id and not item["fact"]["past"]:
                return item
        return None

    def mentioned(self, item, session_id):
        with database.transaction(self.db):
            self.db.execute("UPDATE memories SET mentioned_at=? WHERE id=? AND profile_id=?", (database.now(), item["id"], self.profile_id))
            self.db.execute("UPDATE sessions SET memory_followed=1 WHERE id=? AND profile_id=?", (session_id, self.profile_id))


class Confirmations:
    """Deleting everything needs a fresh tap: a random, single-use ticket bound to one profile and device."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.open = clock, {}

    def ask(self, profile_id, device_id):
        self.open = {k: v for k, v in self.open.items() if v[2] > self.clock() and v[:2] != (profile_id, device_id)}  # a new request replaces the old one
        ticket = secrets.token_urlsafe(18)
        self.open[ticket] = (profile_id, device_id, self.clock() + CONFIRM_S)
        return ticket

    def use(self, ticket, profile_id, device_id):
        found = self.open.get(ticket)
        if not found or found[:2] != (profile_id, device_id) or found[2] <= self.clock():
            return False
        del self.open[ticket]
        return True
