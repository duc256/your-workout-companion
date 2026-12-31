"""Personal memory during one call: spoken requests, recall, follow-ups, and dropping what is no longer allowed.

The app understands requests about the memory itself, without the model. The model may only propose a fact (memory.py
decides) and read out checked sentences.
"""
import re

from . import memory_speech as speech
from . import memory_text as reading
from . import sentences as phrases
from . import text as rules
from .providers.base import RECALL

TOOL = "remember_fact"
DECLARATION = {
    "name": TOOL, "behavior": "BLOCKING",
    "description": "Propose keeping one lasting fact the user plainly stated about their own life: an event, a person they know, a like or dislike, a goal, or how they feel. "
                   "Never for sets or workouts, guesses, jokes, stories, quotes, hypotheticals or anything you said. The app decides whether it is kept.",
    "parameters_json_schema": {"type": "object", "additionalProperties": False, "required": ["quote", "category", "sensitive"], "properties": {
        "quote": {"type": "string", "description": "the user's exact words for this one fact"},
        "category": {"type": "string", "enum": ["event", "person", "preference", "goal", "feeling"]},
        "sensitive": {"type": "boolean", "description": "true for health, mental health, money, family or relationship problems, or if you are unsure"}}}}
INSTRUCTION = f"""When the user plainly states a lasting fact about their own life, call {TOOL} with their exact words, then simply answer what they said.
Never say that you will remember, keep or save something, and never claim to know anything from an earlier call. Only the app can look that up."""
NOT_RELEASED = "That memory was changed or removed."
RESTART = "Memory changed during this call. Please end the call and start a new one, so the voice service no longer has it."


class CallMemory:
    def __init__(self, call, store, ask_ticket):
        self.call, self.store, self.ask_ticket = call, store, ask_ticket
        self.question = None      # what the app asked about the memory; waits for one utterance
        self.last = None          # the utterance before this one: (id, text, consent when it was heard)
        self.focus = []           # ids just kept or just recalled: what "that" means
        self.context = {}         # id -> words the voice service was given in this call
        self.stale = False        # it was given something that has since been changed or removed, and cannot forget it
        self.played = {}          # utterance id -> ids of the memories it speaks
        self.said = set()         # words the user used in this call

    # state -------------------------------------------------------------------------------------
    def state(self):
        return {**self.store.public_settings(), "paused": self.store.paused(self.call.session_id)}

    async def send_state(self):
        await self.call.send("memory.state", **self.state())

    def consent(self):
        """The consent in force right now, or -1. An utterance keeps the one it was heard under."""
        now = self.store.settings()
        return now["consent"] if now["on"] and not self.store.paused(self.call.session_id) else -1

    def may_send(self):
        """A live service may only get fictional memories, like every other text."""
        call = self.call
        return call.live_texts is None or bool(call.db.execute("SELECT fixture_only FROM profiles WHERE id=?", (call.profile_id,)).fetchone()["fixture_only"])

    def allowed(self, item):
        return not item.memory or self.may_send() and self.store.current(item.memory)

    async def changed(self, ids, settings=False):
        """Something was deleted, corrected or switched off: silence and drop everything built on it."""
        call, ids = self.call, set(ids)
        for utterance_id, used in list(self.played.items()):
            if ids & used:
                await call.send("audio.stop", utterance_id=utterance_id)
                del self.played[utterance_id]
        for item in call._unfinished():
            if ids & set(item.memory) and not item.silenced:
                item.silenced = True  # its own check before playback ends the turn
        if ids & set(self.context):
            if call.provider.forget():
                self.context.clear()
            else:
                self.stale = True
        self.focus = [i for i in self.focus if i not in ids]
        if self.question and ids & {self.question.get("id"), *self.question.get("ids", ())}:
            self.question = None
        if settings:
            await self.send_state()

    # speaking ------------------------------------------------------------------------------------------
    async def _say(self, item, sentence, status="memory"):
        self.call.ops.drop_question()  # a later "yes" can only mean this
        item.tools_done.set()
        await self.call.send("screen", utterance_id=item.id, text=sentence, status=status)
        await self.call._say_fixed(item, sentence)
        return True

    async def _ask(self, item, sentence, **question):
        self.question = question
        return await self._say(item, sentence, "question")

    async def _quietly(self, item, text=""):
        self.call.ops.drop_question()
        item.tools_done.set()
        if text:
            await self.call.send("screen", utterance_id=item.id, text=text, status="state")
        await self.call.done(item, "silent")
        return True

    async def _card(self, item, result):
        """After the commit: one silent card. The call screen never shows a sensitive memory's content."""
        kept = result["item"]
        self.focus = [kept["id"]]
        if result["action"] == "updated":
            await self.changed([kept["id"]])
            self.focus = [kept["id"]]
        await self.call.send("memory.updated", utterance_id=item.id, action=result["action"], items=[self.store.describe(kept, hide=True)])

    # one utterance -----------------------------------------------------------------------------------------
    async def handle(self, item):
        """True if this utterance was about the memory itself and is finished."""
        question, self.question = self.question, None
        self.said |= set(reading.words(item.text))
        if question and await self._answered(item, question):
            return True
        name, rest = reading.command(item.text)
        if name and await getattr(self, f"_{name}")(item, rest):
            return True
        ask = reading.recall(item.text)
        if ask and await self._recall(item, ask):
            self.last = None
            return True
        self.last = (item.id, item.text, item.consent)
        return False

    async def _answered(self, item, question):
        kind, reply = question["kind"], rules.answer(item.text)
        if kind == "consent" and reply:
            if reply == "yes":
                self.store.switch(True)
                await self.send_state()
                return await self._say(item, phrases.MEMORY_ON)
            return await self._quietly(item)
        if kind == "session" and reply:
            return await self._delete(item, question["ids"]) if reply == "yes" else await self._quietly(item)
        if kind == "keep" and reply:
            return await self._keep(item, question["candidate"], question["sensitive"]) if reply == "yes" else await self._quietly(item)
        if kind == "same" and reply:
            return await self._keep(item, question["candidate"], question["sensitive"], target=question["id"] if reply == "yes" else 0, source=question["source"])
        if kind == "which":
            chosen = self._choose(item.text, question["ids"])
            if chosen is not None:
                if question["candidate"] is None:
                    return await self._delete(item, [chosen])
                return await self._keep(item, question["candidate"], question["sensitive"], target=chosen)
        if kind in ("remember", "fix") and not reading.command(item.text)[0] and not item.text.strip().endswith("?"):
            target = question.get("id")
            if reading.sensitivity(item.text) == "secret":
                return await self._say(item, phrases.MEMORY_SECRET)
            candidate = reading.explicit(item.text, self.store.today)
            if candidate:
                return await self._keep(item, candidate, reading.sensitivity(item.text) != "plain", target=target)
        return False

    def _choose(self, said, ids):
        items = [i for i in map(self.store.get, ids) if i]
        spoken = set(reading.words(said))
        scores = [len(spoken & set(reading.words(self.store.text(i)))) for i in items]
        best = max(scores, default=0)
        return items[scores.index(best)]["id"] if best and scores.count(best) == 1 else None

    async def _keep(self, item, candidate, sensitive, target=None, source="asked", correcting=False):
        """Save what the user asked for, or ask the one thing that is unclear."""
        if not self.store.settings()["on"]:
            return await self._say(item, phrases.MEMORY_OFF)
        if self.store.paused(self.call.session_id):
            return await self._say(item, phrases.MEMORY_PAUSED_NOW)
        result = self.store.save(candidate, self.call.session_id, item.id, "asked", source, sensitive, item.consent, correcting, target)
        if result["action"] == "ask":
            return await self._which(item, candidate, sensitive, result["matches"], source)
        if result["action"] == "none":
            return await self._quietly(item, "I already have that." if result.get("item") else "")
        await self._card(item, result)
        return await self._quietly(item)

    def _same(self, candidate):
        fact = candidate["fact"]
        return f"Is that the same {fact['name'] if fact['kind'] == 'person' else fact.get('noun', 'one')}?"

    async def _which(self, item, candidate, sensitive, matches, source):
        if len(matches) == 1:
            return await self._ask(item, self._same(candidate), kind="same", id=matches[0]["id"], candidate=candidate, sensitive=sensitive, source=source)
        return await self._ask(item, phrases.MEMORY_WHICH, kind="which", ids=[m["id"] for m in matches], candidate=candidate, sensitive=sensitive)

    async def _delete(self, item, ids):
        gone = [i for i in ids if self.store.delete(i)]
        await self._removed(gone)
        return await self._say(item, phrases.MEMORY_FORGOTTEN)

    async def _removed(self, ids):
        await self.changed(ids)
        await self.call.send("memory.removed", memory_ids=ids)

    # requests about the memory ------------------------------------------------------------------------------------
    async def _on(self, item, rest):
        if self.store.settings()["on"]:
            return await self._say(item, phrases.MEMORY_ON)
        return await self._ask(item, phrases.MEMORY_CONSENT, kind="consent")

    async def _off(self, item, rest):
        ids = [i["id"] for i in self.store._rows()]
        was_on = self.store.settings()["on"]
        self.store.switch(False)
        await self.changed(ids, settings=True)
        if was_on and ids:  # nothing is deleted unless this is answered with a tap
            await self.call.send("memory.confirm", utterance_id=item.id, action="turn_off", confirm_id=self.ask_ticket(), count=len(ids))
        return await self._say(item, phrases.MEMORY_OFF)

    async def _pause(self, item, rest):
        if not self.store.settings()["on"]:
            return await self._say(item, phrases.MEMORY_OFF)
        self.store.pause(self.call.session_id, True)
        await self.send_state()
        return await self._say(item, phrases.MEMORY_PAUSED)

    async def _pause_all(self, item, rest):
        kept = [i["id"] for i in self.store.from_session(self.call.session_id)]
        if not kept or not self.store.settings()["on"]:
            return await self._pause(item, rest)
        self.store.pause(self.call.session_id, True)
        await self.send_state()
        return await self._ask(item, phrases.MEMORY_ALSO, kind="session", ids=kept)

    async def _resume(self, item, rest):
        if not self.store.settings()["on"]:
            return await self._say(item, phrases.MEMORY_OFF)
        self.store.pause(self.call.session_id, False)
        await self.send_state()
        return await self._say(item, phrases.MEMORY_RESUMED)

    async def _not_that(self, item, rest):
        if not self.store.settings()["on"]:
            return False
        if rest:  # said together with the detail
            self.store.block(self.call.session_id, item.id)
            return await self._say(item, phrases.MEMORY_NOT_KEPT)
        if not self.last:
            return await self._say(item, phrases.MEMORY_WHICH)
        self.store.block(self.call.session_id, self.last[0])
        kept = [i["id"] for i in self.store.from_utterance(self.call.session_id, self.last[0])]
        if len(kept) > 1:
            return await self._ask(item, phrases.MEMORY_WHICH, kind="which", ids=kept, candidate=None)
        for memory_id in kept:
            self.store.delete(memory_id)
        if kept:
            await self._removed(kept)
        return await self._say(item, phrases.MEMORY_NOT_KEPT)

    async def _forget_that(self, item, rest):
        if not self.store.count():
            return False
        if len(self.focus) > 1:
            return await self._ask(item, phrases.MEMORY_WHICH, kind="which", ids=list(self.focus), candidate=None)
        return await self._delete(item, list(self.focus)) if self.focus else await self._say(item, phrases.MEMORY_WHICH)

    async def _forget(self, item, rest):
        if not self.store.count():
            return False
        wanted = {w for w in reading.words(rest) if w not in reading._STOP}
        scored = [(len(wanted & set(reading.terms(i["fact"]))), i["id"]) for i in self.store._rows()]
        best = max(s for s, _ in scored)
        ids = [i for s, i in scored if best and s == best]
        if not ids:
            return await self._say(item, phrases.MEMORY_NOTHING)
        if len(ids) > 1:
            return await self._ask(item, phrases.MEMORY_WHICH, kind="which", ids=ids, candidate=None)
        return await self._delete(item, ids)

    async def _forget_all(self, item, rest):
        """Only asks for a tap. No spoken word and no model can confirm it."""
        count = self.store.count()
        if not count:
            return False if not self.store.settings()["on"] else await self._say(item, phrases.MEMORY_NOTHING)
        await self.call.send("memory.confirm", utterance_id=item.id, action="delete_all", confirm_id=self.ask_ticket(), count=count)
        return await self._say(item, phrases.MEMORY_CONFIRM)

    async def _wrong(self, item, rest):
        if len(self.focus) != 1 or not self.store.settings()["on"]:
            return False
        return await self._ask(item, phrases.MEMORY_FIX, kind="fix", id=self.focus[0])

    async def _correct(self, item, rest):
        if not self.store.settings()["on"] or reading.sensitivity(rest) == "secret":
            return False
        found = reading.parse(rest, self.store.today)
        if len(found) != 1:
            return False  # most likely about a set, or just talk
        candidate = found[0]
        known = [i for i in self.store._rows() if i["subject"] == candidate["subject"]]
        target = None
        if not known:
            focus = self.store.get(self.focus[0]) if len(self.focus) == 1 else None
            if not focus or focus["category"] != candidate["category"]:
                return False
            target = focus["id"]
        return await self._keep(item, candidate, reading.sensitivity(rest) != "plain", target=target, correcting=True)

    async def _remember(self, item, rest):
        if reading.sensitivity(rest) == "secret":
            return await self._say(item, phrases.MEMORY_SECRET)
        candidate = reading.explicit(rest, self.store.today)
        if not candidate:
            return await self._again(item)
        return await self._keep(item, candidate, reading.sensitivity(rest) != "plain")

    async def _again(self, item):
        if not self.store.settings()["on"]:
            return await self._say(item, phrases.MEMORY_OFF)
        return await self._ask(item, phrases.MEMORY_AGAIN, kind="remember")

    async def _remember_that(self, item, rest):
        """It points back at the last sentence. A sensitive or unusual one is read back first."""
        if not self.last or self.last[2] != item.consent or item.consent == -1:
            return await self._again(item)
        said = self.last[1]
        level = reading.sensitivity(said)
        if level == "secret":
            return await self._say(item, phrases.MEMORY_SECRET)
        plain = reading.parse(said, self.store.today)
        if level == "plain" and len(plain) == 1:
            return await self._keep(item, plain[0], False)
        candidate = reading.explicit(said, self.store.today)
        if not candidate or len(plain) > 1:
            return await self._again(item)
        return await self._ask(item, f"Should I remember that {reading.mirror(candidate['clause'])}?", kind="keep", candidate=candidate, sensitive=level != "plain")

    # recall -----------------------------------------------------------------------------------------------------------
    async def _recall(self, item, ask):
        if not self.store.settings()["on"]:
            return await self._say(item, phrases.MEMORY_OFF) if self.store.count() else False
        found = self.store.search(ask)
        if not found:
            return await self._say(item, phrases.MEMORY_NOTHING)
        self.focus = [i["id"] for i in found]
        await self._speak(item, found, [self.store.text(i) for i in found], [speech.wordings(i, self.store.today) for i in found], "memory",
                          " More is on the Memory page." if ask["all"] and self.store.count() > len(found) else "")
        return True

    async def _speak(self, item, items, texts, wordings, status, extra=""):
        """Held until the recognizer hears exactly these facts; dropped if one of them changes meanwhile."""
        call, sentence = self.call, " ".join(texts)
        item.factual = item.no_tools = True
        item.memory = {i["id"]: i["revision"] for i in items}
        item.facts = [{"kind": "memory", "sentence": sentence, "wordings": wordings}]
        call.ops.drop_question()
        item.tools_done.set()
        if status:
            await call.send("screen", utterance_id=item.id, text=sentence + extra, status=status)
            await call._clip(item, phrases.LOOKUP, "opener")
        if not self.allowed(item):
            return await self.gone(item)
        for i in items:
            dates = reading.words(self.store.text(i))
            own = set(reading.terms(i["fact"]))
            self.context[i["id"]] = own | {w for w in dates if w in _DATES} | {_DAY + w for w in dates if w[0].isdigit() and w not in own}
        self.played[item.id] = set(item.memory)
        await call._converse(item, RECALL + sentence)
        await call._release(item)

    async def gone(self, item):
        await self.call.send("screen", utterance_id=item.id, text=NOT_RELEASED, status="state")
        await self.call.done(item, "withheld", "memory changed")

    # chat ----------------------------------------------------------------------------------------------------------------
    def discloses(self, *spoken):
        """Would this chat reply state a memory, or claim one? Only words the user has not used in this call count."""
        text = " ".join(spoken)
        heard = set(reading.words(text))
        private = (set().union(*self.context.values()) | _DATES) - self.said if self.context else set()  # any day nobody named could be a wrong one
        days = {w[len(_DAY):] for w in private if w.startswith(_DAY)} - self.said
        return reading.claims_memory(text) or bool(heard & private) or any(_may_be_a_date(text, day) for day in days)

    def hint(self, item):
        """A like or dislike may shape a story or joke. It is passed on as a wish for this reply, not as a fact about the user."""
        if not reading.WANTS_CONTENT.search(item.text) or not self.may_send():
            return ""
        like, dislikes = self.store.tastes()
        parts = ([f"If it fits, make this one about {like['fact']['object']}."] if like else []) + ([f"Keep out: {', '.join(d['fact']['object'] for d in dislikes)}."] if dislikes else [])
        used = [i for i in (like, *dislikes) if i]
        for i in used:
            self.context.setdefault(i["id"], set())  # no private words: nothing was said about the user
        return "\n(app) " + " ".join(parts) + " Do not mention this request." if parts else ""

    async def propose(self, item, args):
        results = self.store.propose(args, item.text, self.call.session_id, item.id, item.consent)
        for result in results:
            if result["action"] in ("saved", "updated"):
                item.kept = True
                await self._card(item, result)
            elif result["action"] == "ask" and not item.memory_question:
                item.memory_question = result
        return [r["action"] for r in results]

    async def after_chat(self, item):
        """A question about an unclear repeat comes after the reply, never into it."""
        result = item.memory_question
        if not result or item.silenced or self.call.quiet:
            return False
        matches = result["matches"]
        await self._which(item, result["candidate"], False, matches, "auto")
        return True

    def follow_up_due(self, item):
        """A natural opening: a greeting at the start of a call, with nothing else going on."""
        call = self.call
        if not reading.GREETING.search(item.text) or rules.wants_reply(item.text) and "?" in item.text or call.quiet or call.muted or item.silenced or not self.may_send():
            return None
        if call.effort == "pr" or call.current is not item or call.ops.busy():
            return None
        return self.store.due(call.session_id)


_DATES = set(reading.WEEKDAYS) | set(reading.MONTHS)
_DAY = "day:"  # marks the day number of a memory's date, so that it is not taken for any number
_LEADS_TO_A_DATE = {"the", "on", "by", "until", "till", "since", "before", "after", "from", "of", "is", "was", "for", "this", "next", "last"} | _DATES
_NOT_COUNTED = {"st", "nd", "rd", "th", "of", "at", "in", "on", "for", "and", "or", "is", "was", "to", "if", "then", "so", "but", "o'clock", "am", "pm", "this", "next", "it", "i", "you", "we"} | _DATES


def _may_be_a_date(text, day):
    """Every use of the number counts as the memory's date, except one that plainly counts things: "a robot with 1 radio"."""
    for sentence in re.split(r"[.!?,;:]+(?!\d)", text):
        said = reading.words(sentence)
        for i, word in enumerate(said):
            after = said[i + 1] if i + 1 < len(said) else ""
            if word == day and (not after.isalpha() or after in _NOT_COUNTED or i and said[i - 1] in _LEADS_TO_A_DATE):
                return True
    return False
