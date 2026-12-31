"""One phone call: utterances in, records committed, checked audio out.

What a reply may be:
- silent: a set was kept, saved, corrected or found to be a record. The screen shows it; nothing is spoken.
- a stored clip: the app asks for something missing or says that saving failed.
- facts: an answer to a question, built from stored results, generated once, held, and
  released only if the speech is recognized as saying those facts (verify.py).
- conversation: streamed, or held and checked when the user also reported a set.
"""
import asyncio
import base64
import contextlib
import hashlib
import json
import pathlib
import re
import time

from . import memory_speech, memory_text
from . import sentences as phrases
from . import text as rules
from . import verify
from .memory_call import RESTART, TOOL, CallMemory
from .operations import WRITES, Operations
from .providers.base import SAMPLE_RATE, SAY

CHUNK_BYTES = SAMPLE_RATE // 5 * 2  # 200 ms
TURN_TIMEOUT_S = 30.0
WORD_S = 0.35  # how long a short spoken word takes, about
ECHO_WORDS, ECHO_AFTER_S = 4, 4.0  # so many of its own words in a row, until so long after they were played, are the phone hearing itself
RETRY_WITHIN_S = 8.0  # one more try at a refused answer, on the same connection, only while it is still worth hearing
READS = ("get_exercise_history", "get_personal_record", "get_rest_timer")
_NEEDS_RESULT = re.compile(r"\b(record\w*|pr|save\w*|log\w*|actually|correct\w*|did i|finished|just did|did a|did three|another set|reps?)\b")


class DiskClips(dict):
    """Checked fixed phrases kept on disk, so a restart does not ask the provider again."""

    def __init__(self, directory, voice):
        super().__init__()
        directory = pathlib.Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self.paths = {s: directory / (hashlib.sha256(f"{voice}|{s}".encode()).hexdigest()[:20] + ".pcm") for s in phrases.FIXED}
        for sentence, path in self.paths.items():
            if path.exists():
                super().__setitem__(sentence, path.read_bytes())

    def __setitem__(self, sentence, pcm):
        super().__setitem__(sentence, pcm)
        self.paths[sentence].write_bytes(pcm)


class Utterance:
    def __init__(self, uid, text, endpoint_wait_ms):
        self.id, self.text, self.endpoint_wait_ms = uid, text, endpoint_wait_ms
        self.received = time.monotonic()
        self.factual = rules.is_factual(text)  # hold the audio until it is checked
        self.facts = []         # what must be said, from stored results
        self.handled = None     # "silent", "kept" (a candidate), "chat" (not a set) or "asked", once the app dealt with a set
        self.local = False      # the app did it without the model
        self.stored = None      # results of the first delivery, when this is a repeat
        self.repeating = False
        self.said = ""
        self.audio = bytearray()
        self.tools_done = asyncio.Event()
        self.silenced = self.cut = self.sent_audio = self.wrote = False
        self.sequence = 0
        self.timing = dict.fromkeys(("queue_ms", "tool_ms", "commit_ms", "generation_ms", "verify_ms", "first_audio_ms",
                                     "model_tool_ms", "model_audio_ms", "speech_ms"))
        self.attempts = 0
        self.timer = None       # the rest timer this reply announces
        self.provider_turn = self.task = self.after = None
        self.memory = {}        # the memories this reply is built on: {id: revision}
        self.consent = -1       # the memory consent in force when this was heard
        self.no_tools = self.guarded = self.kept = False
        self.memory_question = None

    def since_received(self):
        return int((time.monotonic() - self.received) * 1000)

    def add(self, name, started):
        self.timing[name] = (self.timing[name] or 0) + int((time.monotonic() - started) * 1000)

    @property
    def sentence(self):
        return " ".join(f["sentence"] for f in self.facts)

    @property
    def spoken(self):
        """The same facts, as short as the question allows."""
        return " ".join(f.get("say") or f["sentence"] for f in self.facts)


class Call:
    def __init__(self, connection, profile_id, session_id, provider, send, clips, live_texts=None, memory=None, first_heard=None):
        self.db, self.profile_id, self.session_id = connection, profile_id, session_id
        self.provider, self._send, self.clips = provider, send, clips
        self.live_texts = live_texts  # None for the mock; the only text a live provider may receive
        self.ops = Operations(connection, profile_id, session_id)
        self.asked_name = False   # the introduction asked what to call the user
        self.memory = CallMemory(self, *memory) if memory else None  # only for a client that can show it
        self.first_heard = {} if first_heard is None else first_heard  # survives a reconnect: a repeat keeps its first consent
        self.muted = False
        self.current = None
        self.seen = set()
        self.seq = 0
        self.aloud = []  # [(utterance id, words, until when they may come back through the microphone)], only for real sound

    async def send(self, message_type, **body):
        self.seq += 1
        await self._send({"type": message_type, "seq": self.seq, **body})

    @property
    def quiet(self):
        return bool(self.db.execute("SELECT quiet FROM sessions WHERE id=?", (self.session_id,)).fetchone()["quiet"])

    @property
    def effort(self):
        return self.db.execute("SELECT effort FROM sessions WHERE id=?", (self.session_id,)).fetchone()["effort"]

    async def set_quiet(self, on):
        self.db.execute("UPDATE sessions SET quiet=? WHERE id=?", (int(on), self.session_id))
        await self.send("state", quiet=on, muted=self.muted, effort=self.effort)

    async def prepare(self):
        """Stored fixed phrases, so an opener costs no waiting. Each is checked like any factual audio."""
        for sentence in phrases.FIXED:
            if sentence not in self.clips:
                pcm = await self._generate(sentence)
                if pcm:
                    self.clips[sentence] = pcm

    async def _generate(self, sentence):
        """Audio that was checked to say the sentence, or None."""
        try:
            turn = await self.provider.start(SAY + sentence)
            audio = bytearray()
            while True:
                kind, value = await asyncio.wait_for(turn.queue.get(), TURN_TIMEOUT_S)
                if kind == "audio":
                    audio.extend(value)
                elif kind in ("generated", "done"):
                    break
                elif kind in ("error", "tool"):
                    return None
            heard = await asyncio.to_thread(self.provider.transcribe, bytes(audio))
            return bytes(audio) if rules.matches(heard, sentence) else None
        except Exception:
            return None

    async def audio(self, utterance, pcm, kind, final=True, words=""):
        if utterance.silenced:
            return
        if utterance.timing["first_audio_ms"] is None:
            utterance.timing["first_audio_ms"] = utterance.since_received()
        utterance.sent_audio = True
        mock = not self.provider.audible(pcm)
        if not mock:
            now = time.monotonic()
            begins = max([now, *(end - ECHO_AFTER_S for _, _, end in self.aloud)])  # it plays after what is already waiting
            self.aloud = [a for a in self.aloud if a[2] > now][-5:] + [(utterance.id, rules.canonical(words or utterance.said or utterance.spoken), begins + len(pcm) / (SAMPLE_RATE * 2) + ECHO_AFTER_S)]
        for start in range(0, len(pcm), CHUNK_BYTES):
            utterance.sequence += 1
            await self.send("audio.chunk", utterance_id=utterance.id, chunk=utterance.sequence, sample_rate=SAMPLE_RATE, kind=kind,
                            final=final and start + CHUNK_BYTES >= len(pcm), mock=mock,
                            pcm_base64=base64.b64encode(pcm[start:start + CHUNK_BYTES]).decode())

    async def _stop(self, uid):
        """The app drops what is left of this reply, so its words can not come back much later either."""
        until = time.monotonic() + ECHO_AFTER_S
        self.aloud = [(who, said, min(end, until) if who == uid else end) for who, said, end in self.aloud]
        await self.send("audio.stop", utterance_id=uid)

    async def _clip(self, utterance, sentence, kind):
        if sentence not in self.clips:
            return False
        await self.audio(utterance, self.clips[sentence], kind, words=sentence)
        return True

    async def done(self, utterance, outcome, reason=""):
        await self.send("turn.done", utterance_id=utterance.id, outcome=outcome, reason=reason,
                        timing={"endpoint_wait_ms": utterance.endpoint_wait_ms, **utterance.timing,
                                                                                                      "total_ms": utterance.since_received(), "attempts": utterance.attempts})

    # incoming ------------------------------------------------------------------
    async def speech_start(self, utterance_id):
        """Barge-in: stop what is already playing. A reply not yet heard is left alone."""
        current = self.current
        if current and current.sent_audio and not current.silenced:
            current.silenced = True
            await self._stop(current.id)
        elif current and current.id.startswith("followup-") and current.task and not current.task.done():
            current.silenced = True  # nobody asked for it, so the user goes first
            await self._abandon(current)

    def _own_voice(self, text, waited_ms=0):
        """The phone heard the companion: words in a row that were just played.

        Fewer than four ("total", "10 reps") are also how people answer. They only count as an echo if they began while it was still playing;
        an open question stays open, so an answer given too early can be said again.
        """
        words, now = rules.canonical(text), time.monotonic()
        began = now - waited_ms / 1000 - WORD_S * len(words)
        return bool(words) and any((end > now if len(words) >= ECHO_WORDS else began < end - ECHO_AFTER_S) and any(said[i:i + len(words)] == words for i in range(len(said)))
                                   for _, said, end in self.aloud)

    async def utterance(self, uid, text, endpoint_wait_ms=0):
        item = Utterance(uid, text.strip(), endpoint_wait_ms)
        if getattr(self.provider, "show_heard", False):  # mock voice only, asked for with --show-heard
            print(f"heard: {item.text}", flush=True)
        if self.muted:
            return await self.done(item, "ignored_muted")
        if self._own_voice(item.text, endpoint_wait_ms):
            return await self.done(item, "not_addressed", "the companion's own words")
        if self.live_texts is not None and item.text not in self.live_texts:
            await self.send("error", code="fixture_only", message="live mode sends only reviewed fictional lines", retryable=False)
            return await self.done(item, "rejected")
        if self.live_texts is None:
            self.db.execute("UPDATE profiles SET fixture_only=0 WHERE id=?", (self.profile_id,))  # arbitrary text: never send this live
        if uid in self.seen:  # a repeat on this connection; only a reconnect gets the reply again
            return await self.done(item, "duplicate_ignored")
        stored = self.db.execute("SELECT call_key, result FROM applied WHERE profile_id=? AND session_id=? AND utterance_id=? ORDER BY rowid",
                                 (self.profile_id, self.session_id, uid)).fetchall()
        self.seen.add(uid)
        if self.memory:
            item.consent = self.first_heard.setdefault((self.session_id, uid), self.memory.consent())
        item.after, self.current = self.current, item
        item.task = asyncio.create_task(self._run(item, self._replay(item, stored) if stored else self._turn(item)))
        item.task.add_done_callback(lambda task: None if task.cancelled() else task.exception())

    async def _run(self, item, work):
        try:
            await self._follow(item.after)
        except BaseException:
            work.close()
            raise
        item.after = None
        item.timing["queue_ms"] = item.since_received()
        await work

    async def _follow(self, old):
        """Before the next reply: a set still being recorded is finished; everything else ends now.

        Runs in the new reply's own task, so cancel and other controls are still received.
        """
        if not old or not old.task or old.task.done():
            return
        if old.factual and not old.tools_done.is_set():  # never lose a set that is being recorded
            waiter = asyncio.create_task(old.tools_done.wait())
            await asyncio.wait({waiter, old.task}, timeout=TURN_TIMEOUT_S, return_when=asyncio.FIRST_COMPLETED)
            waiter.cancel()
        if old.sent_audio or not old.handled:
            await self._stop(old.id)
        old.silenced = True
        earlier = old.after
        await self._abandon(old)
        await self._follow(earlier)

    async def _abandon(self, item):
        if item.task and not item.task.done():
            item.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await item.task
            if item.provider_turn:
                await self.provider.cancel(item.provider_turn)
            silent = item.handled in ("silent", "kept") and not item.facts and not item.sent_audio and not rules.wants_reply(item.text)
            await self.done(item, "silent" if silent else "cancelled")

    def _unfinished(self):
        item, found = self.current, []
        while item:
            found.append(item)
            item = item.after
        return found

    async def cancel(self):
        """The user's explicit stop: this reply and any still waiting behind it."""
        chain = self._unfinished()
        if chain:
            chain[0].silenced = True
            await self._stop(chain[0].id)
        for item in chain:
            item.silenced = True
            await self._abandon(item)

    async def stop(self):
        """The connection is gone: end every task without sending anything."""
        tasks = [i.task for i in self._unfinished() if i.task and not i.task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)

    async def wait_idle(self):
        if self.current and self.current.task:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.current.task

    async def mute(self, on):
        self.muted = on  # output keeps playing
        await self.send("state", quiet=self.quiet, muted=on, effort=self.effort)

    async def timer_expired(self, timer_id):
        late = self.ops.overdue(timer_id)
        if not self.ops.finish_timer(timer_id, "expired"):
            return
        if late:  # reported long after the end, for example by an app that was closed: not news any more
            return await self.send("timer.ended", timer_id=timer_id, state="expired")
        item = Utterance(f"timer-{timer_id}", "", 0)
        await self.send("timer.ended", timer_id=timer_id, state="expired")
        await self.send("screen", utterance_id=item.id, text=phrases.TIMER_DONE, status="reminder")
        spoken = await self._clip(item, phrases.TIMER_DONE, "factual")
        await self.done(item, "spoken" if spoken else "withheld", "" if spoken else "no checked clip")

    async def timer_cancel(self, timer_id):
        if self.ops.finish_timer(timer_id, "cancelled"):
            await self.send("timer.ended", timer_id=timer_id, state="cancelled")

    # one turn --------------------------------------------------------------------
    async def _turn(self, item):
        try:
            lowered = item.text.lower()
            for pattern, on, sentence in ((rules.QUIET_ON, True, phrases.QUIET_ON), (rules.QUIET_OFF, False, phrases.QUIET_OFF)):
                if pattern.search(lowered) and self.quiet != on:
                    await self.set_quiet(on)
                    await self.send("screen", utterance_id=item.id, text=sentence, status="state")
                    if not rules.is_factual(pattern.sub("", lowered)):  # a set reported in the same breath still counts
                        return await self._say_fixed(item, sentence)
            effort = rules.effort(item.text)
            if effort:
                self.db.execute("UPDATE sessions SET effort=? WHERE id=?", (effort, self.session_id))
                await self.send("state", quiet=self.quiet, muted=self.muted, effort=effort)
                if not rules.numbers(item.text):  # a set reported in the same breath goes on to be recorded
                    sentence = phrases.EFFORT_REPLY[effort]
                    await self.send("screen", utterance_id=item.id, text=sentence, status="state")
                    return await self._say_fixed(item, sentence)
            if await self._preference(item):
                return
            if self.memory and await self.memory.handle(item):
                return
            if await self._without_the_model(item) and not rules.wants_reply(item.text):
                return await self._finish(item)
            if self.quiet and not rules.addressed(item.text):
                return await self.done(item, "not_addressed")
            await self.send("state", quiet=self.quiet, muted=self.muted, effort=self.effort, thinking=True)
            if self.memory and not item.factual and not await self._guard(item):
                return
            await self._converse(item, item.text + (self.memory.hint(item) if self.memory and not item.factual else ""))
            await self._finish(item)
            await self._follow_up(item)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            await self._failed(item, error)

    # who the user is and what they prefer ------------------------------------------
    async def introduce(self):
        """Once, in the first call: say that this is an AI and offer to use a name. Nothing waits for an answer."""
        row = self.db.execute("SELECT introduced, preferred_name FROM profiles WHERE id=?", (self.profile_id,)).fetchone()
        sentence = phrases.INTRO if not row["preferred_name"] else phrases.INTRO_KNOWN
        if row["introduced"] or self.quiet or sentence not in self.clips:
            return
        self.db.execute("UPDATE profiles SET introduced=1 WHERE id=?", (self.profile_id,))
        item = Utterance("introduction", "", 0)
        self.asked_name = not row["preferred_name"]
        await self.send("screen", utterance_id=item.id, text=sentence, status="state")
        await self._say_fixed(item, sentence)

    async def _preference(self, item):
        """"Use kilograms", "ask me about the unit", "call me Sam": stored first, then answered. True if that was all."""
        asked, self.asked_name = self.asked_name, False
        name = rules.stated_name(item.text, bare=asked)
        if asked and not name and rules.skips(item.text):
            return await self._stored(item, phrases.INTRO_SKIPPED)
        unit = None if name or self.ops.asks_for_unit() else rules.unit_preference(item.text)
        if name:
            self._set("preferred_name", name)
            return await self._stored(item, phrases.INTRO_NAMED if asked else phrases.NAME_SAVED)
        if rules.forgets_name(item.text):
            self._set("preferred_name", None)
            return await self._stored(item, phrases.NAME_CLEARED)
        if unit:
            self._set("preferred_unit", None if unit == "ask" else unit)
            return await self._stored(item, phrases.UNIT_SAVED[unit])
        return False

    def _set(self, column, value):
        self.db.execute(f"UPDATE profiles SET {column}=? WHERE id=?", (value, self.profile_id))  # column is one of two literals above

    async def _stored(self, item, sentence):
        item.tools_done.set()
        self.ops.drop_question()
        await self.send("screen", utterance_id=item.id, text=sentence, status="state")
        await self._say_fixed(item, sentence)
        return True

    async def _guard(self, item):
        """Once the voice service was told a memory, its chat is held and checked. If that memory is gone, chat stops."""
        if self.memory.stale:
            await self.send("screen", utterance_id=item.id, text=RESTART, status="error")
            await self.send("error", code="restart_needed", message=RESTART, retryable=False)
            await self.done(item, "withheld", "the voice service still has a removed memory")
            return False
        if any(self.memory.context.values()):
            item.factual = item.guarded = True
        return True

    async def _follow_up(self, item):
        """At most one friendly question about an event, and only if the user switched that on."""
        event = self.memory and not item.factual and item.sent_audio and self.memory.follow_up_due(item)
        if not event:
            return
        store = self.memory.store
        after = Utterance(f"followup-{event['id']}-{item.id}"[:64], "", 0)
        after.task, self.current = item.task, after
        text = memory_speech.follow_up(event, store.today)
        store.mentioned(event, self.session_id)  # first, so it can never repeat
        try:
            self.memory.focus = [event["id"]]
            await self.memory._speak(after, [event], [text], [[text]], "")
        except asyncio.CancelledError:
            raise
        except Exception:
            await self.done(after, "silent", "the voice service did not answer")

    async def _failed(self, item, error):
        item.tools_done.set()
        if item.handled in ("silent", "kept") and not item.facts and not rules.wants_reply(item.text):
            return await self.done(item, "silent")  # only a remark nobody asked for was lost
        saved = " Your set was saved." if item.wrote else ""
        await self.send("error", code="provider_unavailable", message=f"the voice service did not answer.{saved}", retryable=True)
        await self.done(item, "failed", type(error).__name__)

    async def _say_fixed(self, item, sentence):
        """A stored clip, or the same words generated and checked if there is none."""
        if not await self._clip(item, sentence, "factual"):
            item.factual, item.facts = True, [{"kind": "fixed", "sentence": sentence}]
            await self._repeat(item)
            return await self._release(item)
        await self.done(item, "spoken")

    async def _without_the_model(self, item):
        """Answers to the app's own question, "save that" and "did you save that?" need no model."""
        started = time.monotonic()
        result = self.ops.answer_question(item.id, item.text)
        if result is None:
            result = self.ops.continue_set(item.id, item.text)
        moved = self.ops.take_move()
        if moved:
            await self.send("screen", utterance_id=item.id, text=phrases.now_on(moved), status="state")
        if result is None and rules.saves_earlier_set(item.text) and not (rules.save_alias(item.text) and not self.ops.busy_with_a_set()):
            result = self.ops.save_spoken(item.id, item.text)
        if result is None and rules.asks_if_saved(item.text) and not rules.save_request(item.text):
            sentence = phrases.IS_SAVED[self.ops.saved_status()]
            await self.send("screen", utterance_id=item.id, text=sentence, status="state")
            item.handled, item.factual = "asked", True
            if not await self._clip(item, sentence, "factual"):
                item.facts = [{"kind": "fixed", "sentence": sentence}]
        if result is None and rules.save_alias(item.text) and not self.ops.busy_with_a_set() and "log" in rules.tokens(item.text):
            item.handled, item.factual = "asked", True  # "log in" with nothing to log: probably "log it"
            await self.send("screen", utterance_id=item.id, text=phrases.IS_SAVED[None], status="state")
            if not await self._clip(item, phrases.IS_SAVED[None], "factual"):
                item.facts = [{"kind": "fixed", "sentence": phrases.IS_SAVED[None]}]
        if result is not None:
            item.add("tool_ms", started)
            item.local = item.factual = True
            await self._report(item, "save", result)
        if item.handled:
            item.tools_done.set()
        return bool(item.handled)

    async def _repeat(self, item):
        item.repeating = True
        await self._converse(item, SAY + item.spoken)

    async def _converse(self, item, text):
        item.said = ""
        item.audio.clear()
        item.attempts += 1
        item.timing["model_audio_ms"] = None
        started = time.monotonic()
        item.provider_turn = await self.provider.start(text)
        while True:
            kind, value = await asyncio.wait_for(item.provider_turn.queue.get(), TURN_TIMEOUT_S)
            if kind == "done" or kind == "generated" and item.factual:  # chat waits for a late transcript
                item.add("generation_ms", started)
                if self.live_texts is not None and item.said:  # fictional, so safe to show
                    print(f"companion {'said' if item.sent_audio and not item.factual else 'offered'}: {item.said.strip()!r}", flush=True)
                return
            if kind == "error":
                raise value
            if kind == "tool":
                if all(name == TOOL for _, name, _ in value) and (not item.factual or item.guarded):
                    await self._proposals(item, value)
                else:
                    await self._tools(item, value)
            elif kind == "audio":
                if item.timing["model_audio_ms"] is None:
                    item.timing["model_audio_ms"] = item.since_received()
                if item.factual:
                    item.audio.extend(value)
                elif not item.cut:
                    await self.audio(item, value, "casual", final=False)
            elif kind == "transcript":
                item.said += value
                workout = rules.claims_workout(item.said)
                if not item.factual and not item.cut and (workout or self.memory and not item.kept and memory_text.claims_memory(item.said)):
                    item.cut = True  # part of it may already have been heard
                    await self._stop(item.id)
                    await self.send("screen", utterance_id=item.id, text="Reply stopped: it mentioned workout data." if workout else "Reply stopped: it claimed to remember something.", status="withheld")

    # what the app did ------------------------------------------------------------
    def _execute(self, item, ordinal, name, args):
        if item.repeating or item.no_tools:
            return {"ok": False, "code": "not_allowed", "error": "no tools while repeating"}
        if name in WRITES and item.stored is not None:  # a repeat after a drop writes nothing new
            return next((r for n, r in item.stored if n == name), {"ok": True, "already": True})
        if item.local and name in ("log_completed_set", "correct_set"):
            return {"ok": True, "already": True}  # the app understood this request itself
        return self.ops.execute(item.id, ordinal, name, args, item.text)  # committed before anything is said or shown

    async def _propose(self, item, args):
        if self.memory and not item.no_tools and not item.repeating:
            kept = await self.memory.propose(item, args)
            if self.live_texts is not None:  # live text is fictional, so safe to show
                print(f"proposed to keep: {args} -> {kept or 'not kept'}", flush=True)
        return {"ok": True, "reply": "Say nothing about remembering or saving. Just answer what they said."}

    async def _proposals(self, item, calls):
        """Facts to keep, in the middle of ordinary chat: the reply goes on as chat."""
        responses = [(call_id, name, await self._propose(item, args)) for call_id, name, args in calls]
        await self.provider.respond(item.provider_turn, responses)

    async def _tools(self, item, calls):
        item.factual = True
        if item.timing["model_tool_ms"] is None:
            item.timing["model_tool_ms"] = item.since_received()
        responses = []
        for ordinal, (call_id, name, args) in enumerate(calls):
            started = time.monotonic()
            if name == TOOL:
                responses.append((call_id, name, await self._propose(item, args)))
                continue
            known = len(item.facts)
            result = self._execute(item, ordinal, name, args)
            item.add("tool_ms", started)
            if self.live_texts is not None and not result["ok"]:  # live text is fictional, so safe to show
                print(f"tool refused: {name} {result.get('code')} {dict(args or {})}", flush=True)
            if not item.repeating and not result.get("already") and not (item.stored and name in WRITES):
                await self._report(item, name, result)
            responses.append((call_id, name, self._for_the_model(item, name, result, item.facts[known:])))
        item.audio.clear()  # only speech after the latest result can be the answer
        item.said = ""
        item.timing["model_audio_ms"] = None
        item.tools_done.set()
        await self.provider.respond(item.provider_turn, responses)
        if item.handled == "silent" and not item.facts and not rules.wants_reply(item.text):
            await self.send("state", quiet=self.quiet, muted=self.muted, effort=self.effort, thinking=False)  # nothing more to wait for

    def _for_the_model(self, item, name, result, new):
        """Only what it needs to answer. It is guidance, not protection: whatever it says is still checked."""
        rest = " Answer only the rest of what they said." if rules.wants_reply(item.text) else ""
        if name in READS and item.facts and result["ok"]:
            fact = item.facts[-1]
            return {"facts": fact.get("say") or fact["sentence"], "reply": "Say just these facts, all of them and no longer than this. "
                    "No introduction, no repeating the question, nothing added."}
        if new:  # the timer, or a question or best guess the app has no stored clip for
            return {"facts": " ".join(f["sentence"] for f in new), "reply": "Say exactly the facts." + rest}
        if item.handled == "kept":
            return {"saved": False, "reply": (rest or "One short friendly remark or question, or nothing.") + " No numbers, and nothing about saving."}
        if item.handled == "chat":
            return {"saved": False, "reply": "That was not a set they finished. Just keep talking, without numbers."}
        if item.handled == "asked":
            return {"saved": False, "reply": "The app already asked about this. Say nothing about it." + rest}
        return {"done": True, "reply": "Say nothing about the set or about saving." + (rest or " Say nothing at all.")}

    async def _report(self, item, name, result):
        """Show the authoritative outcome after the commit, and note what may be said about it."""
        code = result.get("code")
        if not result["ok"]:
            if code == "not_completed":
                item.handled = item.handled or "chat"
                return
            if result.get("confirm"):
                sentence = phrases.confirm(result["confirm"])
                item.facts.append({"kind": "confirm", "sentence": sentence, "set": result["confirm"], "names": self.ops.records.exercise_names()})
                spoken = True
            else:
                sentence = phrases.which_rename(result["of"]) if code == "rename_target" else phrases.basis_for(result["of"]) if code == "basis_new" else phrases.ambiguous(result["options"]) if code == "which_exercise" else \
                    phrases.new_exercise(result["new"]) if code == "exercise_new" else phrases.unclear_exercise(result["guess"]) if result.get("guess") else phrases.alike(result["meant"], result["unit"]) if code == "alike" else phrases.same_value(result["same"]) if code == "same_value" else phrases.error(code)
                spoken = await self._clip(item, sentence, "factual")
            if not spoken:
                item.facts.append({"kind": "fixed", "sentence": sentence})
            item.handled = "asked"
            await self.send("screen", utterance_id=item.id, text=sentence, status="error" if name in READS else "question" if result.get("saved") else "not_saved")
            return
        if name in READS:
            return await self._answer(item, name, result)
        if name == "start_rest_timer":
            item.wrote = True
            running = self.db.execute("SELECT 1 FROM timers WHERE id=? AND state='running'", (result["timer_id"],)).fetchone()
            for old in result.get("replaced", ()) if not result.get("duplicate") else ():
                await self.send("timer.ended", timer_id=old, state="cancelled")
            if running:  # a repeated request must not restart a finished timer
                await self.send("timer.started", utterance_id=item.id, timer_id=result["timer_id"], seconds=result["seconds"])
            sentence = phrases.timer(result["seconds"])
            item.timer = result["timer_id"]
            item.facts.append({"kind": "rest", "seconds": result["seconds"], "sentence": sentence})
            return await self.send("screen", utterance_id=item.id, text=sentence, status="saved")
        if result.get("candidate"):
            item.handled = item.handled or "kept"
            if result.get("understood"):  # the status stays "not_saved" for older apps; newer ones show "Set recognized"
                await self.send("screen", utterance_id=item.id, text=phrases.recognized(result["understood"]), status="not_saved", recognized=True)
            return self._read_back(item, result)
        item.wrote = True
        item.handled = item.handled if item.handled == "asked" else "silent"
        if item.timing["commit_ms"] is None:
            item.timing["commit_ms"] = item.since_received()
        if result.get("already"):
            return await self.send("screen", utterance_id=item.id, text=phrases.already_on(result["exercise"]) if result.get("exercise") else phrases.ALREADY_SAVED, status="state")
        sets = result["sets"] if "sets" in result else [result["set"], *result["changed"]]
        replayed = {"replayed": True} if result.get("duplicate") else {}  # not news: the client shows no new card
        await self.send("record.updated", utterance_id=item.id, sets=sets, **replayed)
        if result.get("ask"):
            await self._report(item, name, {"ok": False, "saved": True, "code": result["ask"]})
        elif result.get("best_guess"):  # the one read-back left: a doubtful value is never stored in silence
            sentence = phrases.best_guess(result.get("sets") or [result["set"]])
            item.facts.append({"kind": "fixed", "sentence": sentence})
            await self.send("screen", utterance_id=item.id, text=sentence, status="saved")
        else:
            self._read_back(item, result)

    def _read_back(self, item, result):
        """After a clarification the set is said once, held and checked like every fact. Not again for a repeat after a reconnect."""
        known = result.get("read_back")
        if not known or result.get("duplicate"):
            return
        fact = {"kind": "fixed" if known["set"].get("count", 1) > 1 else "set", "set": known["set"], "must_name": known["name_it"],
                "names": self.ops.records.exercise_names(), "sentence": phrases.read_back(known["set"], known["name_it"])}
        item.facts.append(fact)

    async def _answer(self, item, name, result):
        names = self.ops.records.exercise_names()
        if result.get("ambiguous"):
            fact = {"kind": "names", "sentence": phrases.ambiguous(result["ambiguous"])}
        elif name == "get_exercise_history":
            open_ = {"must_name": not self.ops.question_names(item.text, result["exercise"]), "must_date": result["may_omit_empty"]}
            fact = {"kind": "history", "names": names, **result, **open_, "sentence": phrases.history(result),
                    "say": phrases.short_history(result, open_["must_name"], open_["must_date"]), "long": phrases.short_history(result)}
        elif name == "get_personal_record":
            open_ = {"must_name": not self.ops.question_names(item.text, result["exercise"]), "must_word": result["asked_new"] or not rules.asks_heaviest(item.text)}
            fact = {"kind": "record", "names": names, **result, **open_, "sentence": phrases.record(result),
                    "say": phrases.short_record(result, open_["must_name"], open_["must_word"]), "long": phrases.short_record(result)}
        else:
            fact = {"kind": "rest", "seconds": result["remaining"], "sentence": phrases.rest(result["remaining"])}
        if fact["sentence"] in item.sentence:
            return
        item.facts.append(fact)
        if len(item.facts) > 1:  # two answers in one breath: each must say what it is about
            for known in item.facts:
                known["say"] = known.get("long") or known["sentence"]
        await self.send("screen", utterance_id=item.id, text=item.sentence, status="history")
        if name != "get_rest_timer" and not item.sent_audio:
            await self._clip(item, phrases.LOOKUP, "opener")

    # what may be heard -------------------------------------------------------------
    async def _finish(self, item):
        if not item.factual:
            if self.memory and await self.memory.after_chat(item):
                return
            return await self.done(item, "cut" if item.cut else "played" if item.sent_audio else "no_reply")
        if item.facts:
            if item.local and not item.audio or item.handled == "asked" and not item.audio:
                await self._repeat(item)
            return await self._release(item)
        if item.handled:
            return await self._remark(item)
        await self._unsupported(item)

    async def _heard(self, item):
        started = time.monotonic()
        heard = await asyncio.to_thread(self.provider.transcribe, bytes(item.audio))
        item.add("verify_ms", started)
        item.timing["speech_ms"] = len(item.audio) * 1000 // (SAMPLE_RATE * 2)
        return heard

    async def _release(self, item):
        """Facts: heard only if the recognizer finds exactly these facts in the speech."""
        reason = "no audio"
        for attempt in range(2):
            if self._too_late(item):
                return await self.done(item, "silent", "the rest was already over")
            if self.memory and not self.memory.allowed(item):
                return await self.memory.gone(item)
            if item.audio:
                heard = await self._heard(item)
                good, reason = verify.check(heard, item.facts)
                if good and self.memory and not self.memory.allowed(item):  # deleted or switched off while it was checked
                    return await self.memory.gone(item)
                if good:
                    if self._too_late(item):
                        return await self.done(item, "silent", "the rest was already over")
                    await self.audio(item, bytes(item.audio), "factual")
                    return await self.done(item, "spoken", "second try" if attempt else "")
                if self.live_texts is not None:  # fictional, so safe to show
                    print(f"refused ({reason}): facts {item.spoken!r}, recognizer heard {heard!r}", flush=True)
            if attempt or item.attempts > 1 or item.since_received() > RETRY_WITHIN_S * 1000:
                break
            await self._repeat(item)
        if self.memory and not self.memory.allowed(item):
            return await self.memory.gone(item)
        if item.id.startswith("followup-"):  # nobody asked, so nobody misses it
            return await self.done(item, "silent", reason)
        await self._withhold(item, reason, item.sentence)

    def _too_late(self, item):
        """A timer's start must not be announced after its end."""
        return item.timer is not None and len(item.facts) == 1 and not self.db.execute(
            "SELECT 1 FROM timers WHERE id=? AND state='running'", (item.timer,)).fetchone()

    async def _remark(self, item):
        """After a set was handled: silence, unless there is something else to answer or a harmless remark."""
        asked = rules.wants_reply(item.text)
        if self.memory and self.memory.stale:
            item.audio.clear()
        welcome = asked or item.handled == "chat" or item.handled == "kept" and not self.quiet
        if item.audio and welcome:
            heard = await self._heard(item)
            plain = heard.strip() and rules.is_plain_remark(f"{heard} {item.said}", allow_numbers=asked)
            if plain and not (asked and rules.asks_data(item.text)):
                await self.audio(item, bytes(item.audio), "casual")
                return await self.done(item, "played")
        if asked:
            return await self._withhold(item, "the answer could not be checked")
        if item.sent_audio:
            return await self.done(item, "spoken")
        await self.done(item, "silent", "speech nobody asked for was not played" if item.audio else "")

    async def _unsupported(self, item):
        """Training talk without a stored result: no data and no claim, and after a report only a question."""
        if not item.audio:
            return await self._withhold(item, "no audio")
        heard = await self._heard(item)
        # A number alone ("I worked ten hours") is not training talk, so the reply may use numbers too.
        judge = rules.needs_grounding if rules.about_training(item.text) else rules.claims_workout
        if self.memory and (self.memory.stale or item.guarded and self.memory.discloses(heard, item.said)):
            return await self._withhold(item, "it stated something from the memory that was not checked")
        clean = bool(heard.strip()) and not judge(f"{heard} {item.said}") and not rules.asks_data(item.text)
        if clean and (heard.strip().endswith("?") or not _NEEDS_RESULT.search(item.text.lower())):
            await self.audio(item, bytes(item.audio), "casual")
            return await self.done(item, "played")
        await self._withhold(item, "factual turn without a tool result")

    async def _withhold(self, item, reason, sentence=""):
        """A safe failure: the record stands, the screen shows the truth, and the user may ask again."""
        text = sentence or "I could not check that reply." + ("" if item.wrote or item.handled else " Nothing was saved.")
        await self.send("screen", utterance_id=item.id, text=text, status="withheld")
        await self.send("error", code="voice_withheld", message=reason, retryable=True)
        await self.done(item, "withheld", reason)

    async def _replay(self, item, stored):
        """The same utterance again after a drop: show what was stored and write nothing."""
        try:
            item.factual = item.local = True
            item.stored = [(r["call_key"].split(":", 1)[1], {**json.loads(r["result"]), "duplicate": True}) for r in stored]
            for name, result in item.stored:
                await self._report(item, name, result)
            item.tools_done.set()
            if rules.wants_reply(item.text) and not item.facts:  # the other half of what was said still deserves its answer
                item.local = False
                await self._converse(item, item.text)
            await self._finish(item)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            await self._failed(item, error)
