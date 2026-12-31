"""The real server on a real socket, with a mock provider that can be broken."""
import asyncio
import contextlib
import hashlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import types
from datetime import datetime, timezone
from unittest import mock

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from client.desktop import DesktopClient, enroll
from tests.support import LINES, EndToEnd, LiveServer, TempDatabase
from ywc import auth, engine, fixtures, newnames, sessions, tls, unfinished
from ywc import db as database
from ywc.__main__ import main
from ywc.app import create_app
from ywc.memory import CONSENT_VERSION
from ywc.providers import gemini, soundcheck
from ywc.providers.mock import MockProvider
from ywc.records import Records

ROOT = pathlib.Path(__file__).parent.parent


def later_by(seconds):
    """Only the engine's clock moves. Moving the program's own clock would leave the network waiting."""
    return mock.patch("ywc.engine.time", types.SimpleNamespace(**{**vars(time), "monotonic": lambda: time.monotonic() + seconds}))


class Access(EndToEnd):
    def get(self, path, token=None):
        return httpx.get(f"{self.server.url}{path}", headers={"Authorization": f"Bearer {token}"} if token else {})

    async def refused(self, headers):
        with self.assertRaises(InvalidStatus):
            await connect(self.server.url.replace("http", "ws") + "/v1/calls", additional_headers=headers)

    async def test_nothing_works_without_a_valid_token(self):
        for path in ("/v1/profile", "/v1/records", "/v1/sessions", "/v1/history?exercise=bench"):
            self.assertEqual(self.get(path).status_code, 401)
            self.assertEqual(self.get(path, "wrong").status_code, 401)
        await self.refused({})
        await self.refused({"Authorization": "Bearer wrong"})

    async def test_revoking_ends_access(self):
        token = self.token()
        client = await self.client(token)
        httpx.delete(f"{self.server.url}/v1/devices/self", headers={"Authorization": f"Bearer {token}"}).raise_for_status()
        await client.send("cancel")
        with self.assertRaises(ConnectionClosed):
            await client.socket.wait_closed()
            await client.socket.send("{}")
        await self.refused({"Authorization": f"Bearer {token}"})

    async def test_guessing_codes_is_limited(self):
        codes = [httpx.post(f"{self.server.url}/v1/enroll", json={"code": "AAAAAAAAAA", "device_name": "x"}).status_code for _ in range(7)]
        self.assertEqual(codes, [403] * 5 + [429] * 2)

    async def test_one_profile_cannot_reach_another(self):
        mine = await self.client()
        await self.say(mine, "lighter")
        other = self.token(auth.create_profile(self.db))
        self.assertEqual(self.get(f"/v1/sessions/{mine.session_id}/sets", other).json(), {"sets": []})
        self.assertEqual(self.get("/v1/records", other).json(), {"records": []})
        theirs = DesktopClient(self.server.url, other)
        theirs.session_id = mine.session_id  # asking for my call gets them a new one
        ready = await theirs.connect()
        self.addAsyncCleanup(theirs.close)
        self.assertEqual((ready["resumed"], ready["sets"]), (False, []))
        answer = await self.say(theirs, "last_time")
        self.assertIn("I have no record of incline dumbbell press.", answer["screen"])


class Protocol(EndToEnd):
    async def test_audio_and_unknown_events_are_refused(self):
        client = await self.client()
        for bad in ({"type": "audio.append", "data": "AAAA"}, {"type": "utterance.final", "utterance_id": "a", "text": "hi", "audio": "AAAA"},
                    {"type": "utterance.final", "utterance_id": "a", "text": "x" * 600}):
            start = len(client.messages)
            await client.socket.send(json.dumps(bad))
            self.assertEqual((await client.wait("error", start=start))["code"], "bad_message")
        await client.socket.send(b"\x00\x01")
        await asyncio.wait_for(client.socket.wait_closed(), 5)
        self.assertEqual(client.socket.close_code, 1003)

    async def test_partial_speech_reaches_nothing(self):
        client = await self.client()
        sent = len(self.server.providers[-1].sent)
        await client.send("speech.partial", utterance_id="a", text=LINES["set_60"]["text"])
        await asyncio.sleep(0.2)
        self.assertEqual((len(self.server.providers[-1].sent), self.rows(client.session_id)), (sent, []))


class Failures(EndToEnd):
    async def test_wrong_speech_is_withheld_after_one_more_try_and_the_screen_has_the_truth(self):
        client = await self.client()
        provider = self.server.providers[-1]
        self.server.faults["alter"] = lambda words: words.replace("Sixty pounds", "60 dollars").replace("60 pounds", "$60")
        turn = await self.say(client, "last_time")
        self.assertEqual((turn["outcome"], turn["audio"], len(provider.sent) - len(set(provider.sent))), ("withheld", b"", 0))
        self.assertIn("Last time on incline dumbbell press: 60 pounds per hand, 8 and 7 reps.", turn["screen"])
        self.assertEqual((turn["status"][-1], sum(t.startswith("(app)") and "8 and 7 reps" in t for t in provider.sent)), ("withheld", 1))

    async def test_a_refused_wording_is_said_again_in_the_applications_words(self):
        client = await self.client()
        self.server.faults["alter"] = lambda words: words.replace("then seven", "then nine")
        turn = await self.say(client, "last_time")
        self.assertEqual((turn["outcome"], turn["reason"]), ("spoken", "second try"))
        self.assertIn(b"60 pounds per hand, 8 and 7 reps", turn["audio"])

    async def test_no_audio_is_withheld(self):
        client = await self.client()
        self.server.faults["alter"] = lambda words: ""
        self.assertEqual((await self.say(client, "last_time"))["outcome"], "withheld")

    async def test_a_claim_without_a_tool_is_not_heard(self):
        client = await self.client()
        self.server.faults[LINES["set_60"]["text"]] = {"reply": "Saved it for you!"}
        turn = await self.say(client, "set_60")
        self.assertEqual((turn["outcome"], turn["audio"], self.rows(client.session_id)), ("withheld", b"", []))

    async def test_casual_reply_that_turns_factual_is_cut(self):
        client = await self.client()
        self.server.faults[LINES["casual"]["text"]] = {"reply": "You lifted 90 pounds earlier."}
        turn = await self.say(client, "casual")
        self.assertEqual((turn["outcome"], turn["audio"]), ("cut", b""))

    async def test_lost_provider_connection_then_the_same_words_again(self):
        client = await self.client()
        self.server.faults[LINES["set_60"]["text"]] = "disconnect"
        first = await self.say(client, "set_60", utterance_id="x")
        self.assertEqual((first["outcome"], self.rows(client.session_id)), ("failed", []))

    async def test_redelivery_after_a_drop_writes_nothing_and_is_not_news(self):
        client = await self.client()
        first = await self.say(client, "lighter", utterance_id="x")
        self.assertEqual((await self.say(client, "lighter", utterance_id="x"))["outcome"], "duplicate_ignored")
        await client.drop()
        ready = await client.connect()
        self.assertEqual((ready["resumed"], len(ready["sets"])), (True, 1))
        again = await self.say(client, "lighter", utterance_id="x")
        self.assertEqual((again["outcome"], again["audio"], len(self.rows(client.session_id))), ("silent", b"", 1))
        self.assertEqual((first["replayed"], again["replayed"]), (False, True))

    async def test_a_failed_save_is_said_and_can_be_repeated(self):
        client = await self.client()
        await self.say(client, "set_60")
        self.db.execute("CREATE TRIGGER full BEFORE INSERT ON sets BEGIN SELECT RAISE(ABORT, 'disk full'); END")
        failed = await self.say(client, "save_that")
        self.assertEqual((failed["outcome"], failed["sets"], failed["status"]), ("spoken", [], ["not_saved"]))
        self.assertIn(b"That did not save.", failed["audio"])
        self.db.execute("DROP TRIGGER full")
        self.assertEqual(len((await self.say(client, "save_that"))["sets"]), 1)

    async def test_cancel_stops_a_hanging_reply_without_writing(self):
        client = await self.client()
        self.server.faults[LINES["casual"]["text"]] = "hang"
        await client.send("utterance.final", utterance_id="h", text=LINES["casual"]["text"])
        await client.send("cancel")
        self.assertEqual((await client.wait("turn.done", utterance_id="h"))["outcome"], "cancelled")
        self.assertEqual((await self.say(client, "last_time"))["outcome"], "spoken")

    async def test_the_next_utterance_does_not_lose_the_set_being_recorded(self):
        client = await self.client()
        await client.send("utterance.final", utterance_id="a", text=LINES["heavier"]["text"])
        await self.say(client, "casual", utterance_id="b")
        self.assertEqual(self.rows(client.session_id), [(70, 5, 1)])

    def slow_check(self):
        real = MockProvider.transcribe

        def slow(provider, pcm):
            time.sleep(0.5)
            return real(provider, pcm)
        return mock.patch.object(MockProvider, "transcribe", slow)

    async def test_a_silent_save_never_delays_the_next_reply(self):
        client = await self.client()
        slow = MockProvider.respond

        async def never_ends(provider, turn, responses):
            if provider.pending.get("then") != "":
                await slow(provider, turn, responses)
        with mock.patch.object(MockProvider, "respond", never_ends):
            await client.send("utterance.final", utterance_id="a", text=LINES["heavier"]["text"])
            await client.wait("record.updated", utterance_id="a")
            started = time.monotonic()
            self.assertEqual((await self.say(client, "casual", utterance_id="b"))["outcome"], "played")
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual((await client.wait("turn.done", utterance_id="a"))["outcome"], "silent")
        self.assertFalse([m for m in client.messages if m["type"] in ("audio.stop", "audio.chunk") and m["utterance_id"] == "a"])

    async def test_cancel_stops_an_answer_and_what_waits_behind_it(self):
        client = await self.client()
        with self.slow_check():
            await client.send("utterance.final", utterance_id="a", text=LINES["last_time"]["text"])
            await client.wait("screen", utterance_id="a")
            await client.send("utterance.final", utterance_id="b", text=LINES["casual"]["text"])
            await client.send("cancel")
            self.assertEqual((await client.wait("turn.done", utterance_id="a"))["outcome"], "cancelled")
            await client.wait("turn.done", utterance_id="b")

    async def test_voice_unavailable_is_said_plainly(self):
        self.server.faults["open"] = True
        client = await self.client()
        self.assertFalse(client.ready["voice_available"])
        self.assertTrue(any(m.get("code") == "provider_unavailable" for m in client.messages))
        self.server.faults[LINES["heavier"]["text"]] = "disconnect"
        self.assertEqual((await self.say(client, "heavier"))["outcome"], "failed")


class Controls(EndToEnd):
    async def test_every_state_message_has_all_its_fields(self):
        client = await self.client()
        await self.say(client, "heavier")
        await self.say(client, "quiet")
        states = [m for m in client.messages if m["type"] == "state"]
        self.assertTrue(any(m.get("thinking") for m in states))
        for message in states:
            self.assertLessEqual({"quiet", "muted", "effort"}, set(message))

    async def test_only_an_explicit_request_ends_quiet_and_quiet_survives_reconnect(self):
        client = await self.client()
        await self.say(client, "quiet")
        self.assertEqual((await self.say(client, "chatter"))["outcome"], "not_addressed")
        self.assertEqual((await self.say(client, "set_60"))["outcome"], "silent")  # heard and kept, but no remark
        self.assertEqual(len((await self.say(client, "save_that"))["sets"]), 1)
        self.assertEqual((await self.say(client, "last_time"))["outcome"], "spoken")  # a question is still answered
        await client.drop()
        self.assertTrue((await client.connect())["quiet"])
        await self.say(client, "talk")
        self.assertEqual((await self.say(client, "casual"))["outcome"], "played")

    async def test_mute_ignores_input_and_leaves_output_alone(self):
        client = await self.client()
        start = len(client.messages)
        await client.send("mute.set", on=True)
        self.assertEqual((await self.say(client, "heavier"))["outcome"], "ignored_muted")
        self.assertEqual(self.rows(client.session_id), [])
        self.assertFalse([m for m in client.messages[start:] if m["type"] == "audio.stop"])
        await client.send("mute.set", on=False)
        self.assertEqual(len((await self.say(client, "heavier"))["sets"]), 1)

    async def test_timer_is_announced_once_and_can_be_cancelled(self):
        client = await self.client()
        with mock.patch.object(DesktopClient, "_arm", lambda *a, **k: None):
            await self.say(client, "timer")
            timer = next(m for m in client.messages if m["type"] == "timer.started")["timer_id"]
            start = len(client.messages)
            for _ in range(2):
                await client.send("timer.expired", timer_id=timer)
            await client.wait("turn.done", start=start)
            await asyncio.sleep(0.2)
            self.assertEqual(len([m for m in client.messages[start:] if m["type"] == "timer.ended"]), 1)
            await self.say(client, "timer")
            second = [m for m in client.messages if m["type"] == "timer.started"][-1]["timer_id"]
            start = len(client.messages)
            await client.send("timer.cancel", timer_id=second)
            self.assertEqual((await client.wait("timer.ended", start=start))["state"], "cancelled")

    async def test_the_start_of_a_timer_is_never_announced_after_its_end(self):
        client = await self.client()
        real = MockProvider.transcribe

        def slow(provider, pcm):
            time.sleep(0.5)
            return real(provider, pcm)
        with mock.patch.object(DesktopClient, "_arm", lambda *a, **k: None), mock.patch.object(MockProvider, "transcribe", slow):
            await client.send("utterance.final", utterance_id="t", text=LINES["timer"]["text"])
            timer = (await client.wait("timer.started", utterance_id="t"))["timer_id"]
            await client.send("timer.expired", timer_id=timer)
            done = await client.wait("turn.done", utterance_id="t")
        self.assertEqual(done["outcome"], "silent")
        spoken = [m["utterance_id"] for m in client.messages if m["type"] == "audio.chunk"]
        self.assertEqual(set(spoken), {f"timer-{timer}"})

    async def test_the_countdown_runs_while_disconnected(self):
        client = await self.client()
        await self.say(client, "timer")
        await client.drop()
        await asyncio.sleep(5.3)
        start = len(client.messages)
        await client.connect()
        await client.wait("timer.ended", start=start, state="expired", timeout=10)

    async def test_ending_the_call_starts_a_new_session_next_time(self):
        client = await self.client()
        first = client.session_id
        await client.send("session.end")
        await client.wait("session.ended")
        await client.drop()
        ready = await client.connect()
        self.assertEqual((ready["resumed"], client.session_id == first), (False, False))


class Companion(EndToEnd):
    async def test_stories_and_jokes_play_in_full(self):
        client = await self.client()
        for label in ("rough_day", "story", "joke", "better"):
            turn = await self.say(client, label)
            self.assertEqual(turn["outcome"], "played", label)
        self.assertEqual(self.rows(client.session_id), [])


class SilentSaving(EndToEnd):
    """The saving rules, over the whole path."""

    def assertSilent(self, turn, sets):
        self.assertEqual((turn["outcome"], turn["audio"], turn["opener_ms"], turn["screen"]), ("silent", b"", None, []))
        self.assertEqual([(s["weight"], s["reps"]) for s in turn["sets"]], sets)

    async def test_an_ordinary_set_is_not_saved_and_gets_at_most_a_friendly_remark(self):
        client = await self.client()
        turn = await self.say(client, "set_60")
        self.assertEqual((turn["outcome"], turn["sets"], turn["screen"], self.rows(client.session_id)), ("played", [], [], []))
        for remark in ("Got it, saved!", "Want me to save that?", "Eight reps, nice.", "That is a new record!", "60 pounds, wow."):
            self.server.faults[LINES["set_60"]["text"]] = {**LINES["set_60"]["mock"], "then": remark}
            self.assertSilent(await self.say(client, "set_60"), [])
        self.assertSilent(await self.say(client, "save_that"), [(60, 8)])
        again = await self.say(client, "save_that")
        self.assertEqual((again["audio"], again["sets"], len(self.rows(client.session_id))), (b"", [], 1))

    async def test_saving_and_correcting_and_records_are_silent_whatever_the_model_says(self):
        client = await self.client()
        await self.say(client, "set_60")
        sent = len(self.server.providers[-1].sent)
        self.assertSilent(await self.say(client, "save_that"), [(60, 8)])
        self.assertEqual(len(self.server.providers[-1].sent), sent)  # done without the model
        for label, sets in (("actually_65", [(65, 8)]), ("heavier", [(70, 5)]), ("lighter", [(50, 10)])):
            self.server.faults[LINES[label]["text"]] = {**LINES[label]["mock"], "then": "Saved! That is a new record, amazing!"}
            self.assertSilent(await self.say(client, label), sets)
        self.assertEqual(self.rows(client.session_id), [(65, 8, 2), (70, 5, 1), (50, 10, 1)])

    async def test_a_new_record_is_marked_only_by_the_records(self):
        client = await self.client()
        self.assertTrue((await self.say(client, "heavier"))["sets"][0]["record"]["is_record"])
        self.assertFalse((await self.say(client, "lighter"))["sets"][0]["record"]["is_record"])

    async def test_a_question_or_chat_in_the_same_breath_is_answered(self):
        client = await self.client()
        await self.say(client, "set_60")
        joke = await self.say(client, "save_and_joke")
        self.assertEqual((joke["outcome"], len(joke["sets"])), ("played", 1))
        self.assertIn(b"scarecrow", joke["audio"])
        both = await self.say(client, "set_and_question")
        self.assertEqual((both["outcome"], [s["weight"] for s in both["sets"]]), ("spoken", [75]))
        self.assertIn(b"60 pounds per hand, 8 and 7 reps", both["audio"])
        self.server.faults[LINES["save_and_joke"]["text"]] = {"reply": "Saved your 60 pounds. Why did the scarecrow win?"}
        refused = await self.say(client, "save_and_joke")
        self.assertEqual((refused["outcome"], refused["audio"], refused["status"][-1]), ("withheld", b"", "withheld"))

    async def test_a_corrected_set_that_would_be_a_record_is_confirmed_aloud(self):
        client = await self.client()
        await self.say(client, "set_60")
        asked = await self.say(client, "actually_65")
        self.assertEqual((asked["outcome"], asked["screen"], asked["sets"]), ("spoken", ["Just to be sure, was it 65 pounds, 8 reps?"], []))
        self.assertSilent(await self.say(client, "yes"), [(65, 8)])

    async def test_a_first_set_without_a_unit_is_asked_about(self):
        client = await self.client()
        asked = await self.say(client, "no_unit")
        self.assertEqual((asked["outcome"], asked["screen"], asked["status"]), ("spoken", ["Pounds or kilograms?"], ["not_saved"]))
        answered = await self.say(client, "pounds")  # said once, because something was unclear
        self.assertEqual((answered["outcome"], answered["audio"].rstrip(b"\0"), answered["screen"], [(s["weight"], s["reps"]) for s in answered["sets"]]), ("spoken", b"40 pounds, 10 reps.", [], [(40, 10)]))

    async def test_first_sets_save_themselves_and_a_doubtful_record_is_asked_about_once(self):
        client = await self.client()
        self.assertSilent(await self.say(client, "first_set"), [(40, 10)])
        self.assertEqual((await client.say(LINES["first_set"]["text"]))["sets"], [])  # the same weight again is ordinary
        sent = len(self.server.providers[-1].sent)
        asked = await self.say(client, "unsure_record")
        self.assertEqual((asked["outcome"], asked["screen"], asked["sets"]), ("spoken", ["Just to be sure, was it 50 pounds, 8 reps?"], []))
        self.assertEqual(len(self.server.providers[-1].sent), sent + 1)  # the question is not generated twice
        self.assertSilent(await self.say(client, "yes"), [(50, 8)])

    async def test_the_live_failure_a_doubtful_new_set_sent_as_a_correction(self):
        client = await self.client()
        await self.say(client, "first_set")
        self.server.faults[LINES["unsure_record"]["text"]] = {"tool": "correct_set", "args": {"weight": 50, "unit": "lb", "reps": 8}}
        asked = await self.say(client, "unsure_record")
        self.assertEqual((asked["outcome"], asked["screen"]), ("spoken", ["Just to be sure, was it 50 pounds, 8 reps?"]))
        self.assertSilent(await self.say(client, "yes"), [(50, 8)])
        self.assertEqual(self.rows(client.session_id), [(40, 10, 1), (50, 8, 1)])

    async def test_did_you_save_that_is_answered_from_the_records(self):
        client = await self.client()
        await self.say(client, "set_60")
        self.assertIn(b"No, that set is not saved.", (await client.say("Did you save that?"))["audio"])
        await self.say(client, "save_that")
        self.assertIn(b"Yes, that set is saved.", (await client.say("Did you save that?"))["audio"])

    async def test_an_unsaved_set_survives_a_drop_but_not_the_end_of_the_call(self):
        client = await self.client()
        await self.say(client, "set_60", utterance_id="x")
        await client.drop()
        await client.connect()
        self.assertEqual((await self.say(client, "set_60", utterance_id="x"))["outcome"], "silent")
        self.assertSilent(await self.say(client, "save_that"), [(60, 8)])
        await self.say(client, "set_60")
        await client.send("session.end")
        await client.wait("session.ended")
        self.assertIsNone(self.db.execute("SELECT pending FROM sessions WHERE id=?", (client.session_id,)).fetchone()[0])


class Answers(EndToEnd):
    async def test_questions_are_answered_once_generated_and_checked(self):
        client = await self.client()
        sent = len(self.server.providers[-1].sent)
        last = await self.say(client, "last_time")
        self.assertEqual((last["outcome"], len(self.server.providers[-1].sent) - sent), ("spoken", 1))
        self.assertIn(b"Eight reps, then seven.", last["audio"])  # its own words
        self.assertIsNotNone(last["opener_ms"])
        none = await self.say(client, "no_history")
        self.assertEqual((none["outcome"], none["screen"]), ("spoken", ["I have no record of deadlift."]))
        best = await self.say(client, "my_record")
        self.assertEqual((best["outcome"], best["screen"]), ("spoken", ["Your heaviest on incline dumbbell press is 60 pounds per hand, 8 reps."]))
        self.assertTrue(best["audio"].startswith(b"60 pounds per hand, 8 reps.\0"))  # the question named the rest
        self.assertIn(b"No rest timer is running.", (await self.say(client, "rest_left"))["audio"])
        with mock.patch.object(DesktopClient, "_arm", lambda *a, **k: None):
            await self.say(client, "timer")
        self.assertEqual((await self.say(client, "rest_left"))["screen"], ["About 5 seconds left."])

    async def test_the_answer_names_what_the_question_left_open(self):
        client = await self.client()
        press = {"exercise": "incline dumbbell press"}
        for said, tool, args, answer in (
                ("What did I lift last time?", "get_exercise_history", {**press, "scope": "previous"}, b"On incline dumbbell press: 60 pounds per hand, 8 and 7 reps."),
                ("What did I lift on incline press?", "get_exercise_history", {**press, "scope": "previous"}, b"Last time: 60 pounds per hand, 8 and 7 reps."),
                ("How heavy did I go on incline press?", "get_personal_record", press, b"Your heaviest is 60 pounds per hand, 8 reps.")):
            self.server.faults[said] = {"tool": tool, "args": args}
            turn = await client.say(said)
            self.assertEqual((turn["outcome"], turn["audio"].rstrip(b"\0")), ("spoken", answer))
        both = "What did I lift last time on incline press, and what is my heaviest incline press?"
        self.server.faults[both] = {"tool": "get_exercise_history", "args": {**press, "scope": "previous"}, "also": [{"tool": "get_personal_record", "args": press}]}
        turn = await client.say(both)
        self.assertEqual(turn["outcome"], "spoken")
        self.assertIn(b"Last time on incline dumbbell press: 60 pounds per hand, 8 and 7 reps. Your heaviest on incline dumbbell press is 60", turn["audio"])

    async def test_a_question_about_lifting_answered_from_nowhere_is_not_heard(self):
        client = await self.client()
        self.server.faults["What is my max?"] = {"reply": "Your heaviest was seventy."}
        turn = await client.say("What is my max?")
        self.assertEqual((turn["outcome"], turn["audio"]), ("withheld", b""))

    async def test_talking_over_a_held_answer_ends_it_unheard(self):
        client = await self.client()
        self.server.faults[LINES["my_record"]["text"]] = "hang"
        await client.send("utterance.final", utterance_id="a", text=LINES["my_record"]["text"])
        await client.send("speech.start", utterance_id="b")
        await client.send("cancel")
        self.assertEqual((await client.wait("turn.done", utterance_id="a"))["outcome"], "cancelled")
        self.assertFalse([m for m in client.messages if m["type"] == "audio.chunk" and m["utterance_id"] == "a"])

    async def test_an_answer_without_a_lookup_is_not_heard(self):
        client = await self.client()
        for label, reply in (("last_time", "You lifted a lot, great work."), ("my_record", "It is 90 pounds."), ("last_time", "Was it heavy?")):
            self.server.faults[LINES[label]["text"]] = {"reply": reply}
            turn = await self.say(client, label)
            self.assertEqual((turn["outcome"], turn["audio"]), ("withheld", b""), reply)

    async def test_each_part_of_the_wait_is_reported(self):
        client = await self.client()
        await self.say(client, "last_time")
        await self.say(client, "heavier")
        answer, silent = [m["timing"] for m in client.messages if m["type"] == "turn.done"]
        for name in ("queue_ms", "tool_ms", "generation_ms", "verify_ms", "first_audio_ms", "total_ms", "model_tool_ms", "model_audio_ms", "speech_ms"):
            self.assertIsNotNone(answer[name], name)
        self.assertEqual(answer["attempts"], 1)
        self.assertEqual((silent["first_audio_ms"], silent["verify_ms"]), (None, None))
        self.assertIsNotNone(silent["commit_ms"])


class SpokenWording(EndToEnd):
    """The mock voice on a phone gets recognized speech: digits, no punctuation, never word for word."""

    async def test_a_set_is_saved_on_request_and_corrected(self):
        client = await self.client()
        self.assertEqual((await client.say("I finished incline press 60 pounds per hand for eight reps"))["sets"], [])
        self.assertEqual((await client.say("Save that set"))["outcome"], "silent")
        await client.say("Actually it was 65")
        self.assertEqual(self.rows(client.session_id), [(65.0, 8, 2)])

    async def test_set_and_save_in_one_breath(self):
        """No comma before "log it". 50 pounds is no record here, so only the request can save it."""
        for number, ending in enumerate(("8 reps log it", "eight reps save that", "8 log that set please", "8 reps per hand keep it", "8 reps record it and tell me a joke",
                                           "8 reps, save it and tell me a joke", "8 reps luggage")):
            with self.subTest(ending):
                client = await self.client(self.token(fixtures.seed(self.db)))
                await client.say(f"I finished incline press 50 pounds for {ending}")
                self.assertEqual(self.rows(client.session_id), [(50.0, 8, 1)])

    async def test_one_breath_without_a_request_saves_nothing(self):
        for ending in ("8 reps", "8 reps don't log it", "8 reps do not save that", "8 reps did you log it", "8 reps I never log it", "8 reps I will log it later",
                       "8 reps log it later", "8 reps don't luggage", "8 reps the luggage was heavy", "8 reps luggage day", "8 reps if it counts log it", "8 reps the record is far away", "8 reps keep it up"):
            with self.subTest(ending):
                client = await self.client(self.token(fixtures.seed(self.db)))
                await client.say(f"I finished incline press 50 pounds for {ending}")
                self.assertEqual(self.rows(client.session_id), [])
        client = await self.client(self.token(fixtures.seed(self.db)))
        await client.say("Next set I am going up to 50 pounds for 8 reps log it")
        await client.say("My friend finished incline press 50 pounds for 8 reps log it")
        await client.say("My friend finished incline press 50 pounds and did 8 reps log it and tell me a joke")
        await client.say("Last week I finished incline press 50 pounds for 8 reps save it and tell me a joke")
        self.assertEqual(self.rows(client.session_id), [])

    async def test_another_exercise_with_other_numbers(self):
        client = await self.client()
        await client.say("I just finished barbell curls 35 pounds for 12 reps")  # the first one is a record and saves itself
        self.assertEqual(self.rows(client.session_id), [(35.0, 12, 1)])

    async def test_what_a_phone_may_mishear(self):
        """The reps without "for", "finish" for "finished", half a sentence. Numbers are never repaired or guessed."""
        for line, saved in (("I finished incline press 50 pounds per hand 8 reps", [(50.0, 8, 1)]), ("I finish incline press 50 lbs for eight raps", [(50.0, 8, 1)]),
                            ("I finished incline press 50 pounds per hand 4 8 reps", []), ("I finished incline press", []), ("50 pounds per hand for 8 reps", []), ("for 8 reps", []),
                            ("I finished inclined press 50 pounds for 8 reps", [(50.0, 8, 1)]),
                            ("I finished incline pressed 50 pounds for 8 reps", [(50.0, 8, 1)]), ("I finished in client press 50 pounds for 8 reps", [(50.0, 8, 1)])):  # asked "Was that incline dumbbell press?" first
            with self.subTest(line):
                client = await self.client(self.token(fixtures.seed(self.db)))
                self.assertNotEqual((await client.say(line))["outcome"], "withheld")
                await client.say("Save that set")
                self.assertEqual(self.rows(client.session_id), saved)

    async def test_what_the_owners_iphone_really_wrote(self):
        """Recognized lines from the first phone test, 2026-12-31. All of them were "... log it"; made-up sets."""
        for lines, saved in ((("I finished inclined press 55 pounds for 10 reps lock it",), 1), (("I finished inclined press 55 pounds with 10 wraps luggage",), 1),
                             (("I finished inclined press 55 pounds for 10 breaths log it",), 1), (("I finished inclined press 55 pounds for 10 reps", "Log"), 1),
                             (("I finished incline press a 55 pounds for 10 reps", "Lock it"), 1), (("I finished incline pressed 55 pounds for 10 reps", "Log it"), 1),
                             (("I finished inclined press 55 pounds for 10 reps or I'll get",), 0),  # too far from "log it": nothing is guessed
                             (("I finished inclined press 55 pounds for 10 reps", "I have to log on at work"), 0), (("I finished inclined press 55 pounds for 10 reps", "Lock the door"), 0)):
            with self.subTest(lines):
                client = await self.client(self.token(fixtures.seed(self.db)))
                for line in lines:
                    await client.say(line)
                self.assertEqual(self.rows(client.session_id), [(55.0, 10, 1)] * saved)

    async def test_heard_words_are_shown_only_when_asked(self):
        client = await self.client()
        for show in (False, True):
            self.server.providers[-1].show_heard = show
            with mock.patch("builtins.print") as printed:
                await client.say("I finished incline press")
                await client.say("Save that set")  # needs no model, and must be shown too
            self.assertEqual([c.args[0] for c in printed.call_args_list], ["heard: I finished incline press", "heard: Save that set"] if show else [])

    async def test_a_named_lift_in_another_form_is_never_the_wrong_lift(self):
        client = await self.client()
        await client.say("I finished barbell curls 40 pounds for 10 reps")
        await client.say("I finished incline press 50 pounds for 8 reps")
        await client.say("Save the curled one")
        self.assertEqual(self.rows(client.session_id), [(40.0, 10, 1)])

    async def test_a_timer_and_an_answer_from_the_records(self):
        client = await self.client()
        self.assertEqual((await client.say("Start a rest timer for 20 seconds"))["screen"], ["Rest timer, 20 seconds."])
        heard = await client.say("What did I lift last time on incline dumbbell press")
        self.assertIn("60 pounds per hand, 8 and 7 reps", heard["screen"][0])

    async def test_what_is_not_a_finished_set_of_mine_changes_nothing(self):
        client = await self.client()
        for line in ("Next set I am going up to 70 pounds", "My friend benched 200 pounds for 5 reps", "I might try squats 135 pounds for 5 reps",
                     "I finished incline press 60 pounds"):
            await client.say(line)
        self.assertEqual(self.rows(client.session_id), [])


class SetInPieces(EndToEnd):
    """What was understood is kept; only the missing piece is asked for, and nothing is guessed silently."""
    INCLINE = "incline dumbbell press"

    async def talk(self, *lines):
        client = await self.client(self.token(fixtures.seed(self.db)))
        heard = [await client.say(line) for line in lines]
        rows = [(r["name"], r["weight"], r["unit"], r["reps"]) for r in self.db.execute(
            "SELECT e.name, weight, unit, reps FROM sets JOIN exercises e ON e.id=exercise_id WHERE session_id=? ORDER BY sets.id", (client.session_id,))]
        return [h["screen"][0] if h["screen"] else "" for h in heard], rows

    async def test_only_the_missing_piece_is_asked_for(self):
        for lines, question in ((("I finished incline press 55 pounds log it", "10"), "How many reps?"), (("I finished incline press 55 pounds log it", "ten reps"), "How many reps?"),
                                (("I finished incline press 55 pounds log it", "I did 10"), "How many reps?"),
                                (("I finished 55 pounds for 10 reps log it", "incline press"), "Which exercise was it?"),
                                (("55 pounds for 10 reps save that", "it was the incline press"), "Which exercise was it?"),
                                (("I finished in client press 55 pounds for 10 reps log it", "yes"), "Was that incline dumbbell press?"),
                                (("I finished in Klein press 55 pounds for 10 reps log it", "yeah"), "Was that incline dumbbell press?"),
                                (("I finished in client press 55 pounds for 10 reps", "yes", "save that"), "Was that incline dumbbell press?"),
                                (("I finished in client press 55 pounds for 10 reps", "log it"), "Was that incline dumbbell press?"),
                                (("I finished incline press 55 pounds", "10", "log it"), "How many reps?"),
                                (("I finished incline press 55 pounds", "log it", "10"), "How many reps?")):
            with self.subTest(lines):
                screens, rows = await self.talk(*lines)
                self.assertEqual((screens[0], rows), (question, [(self.INCLINE, 55.0, "lb", 10)]))

    async def test_two_pieces_can_be_missing(self):
        screens, rows = await self.talk("I finished in client press 55 pounds log it", "yes", "10 reps")
        self.assertEqual(screens[:2], ["Was that incline dumbbell press?", "How many reps?"])
        self.assertEqual(rows, [(self.INCLINE, 55.0, "lb", 10)])

    async def test_a_wrong_suggestion_is_put_right_without_repeating_the_numbers(self):
        for lines in (("I finished in client press 55 pounds for 10 reps log it", "no", "bench press"), ("I finished in client press 55 pounds for 10 reps log it", "no it was bench press")):
            with self.subTest(lines):
                self.assertEqual((await self.talk(*lines))[1], [("bench press", 55.0, "lb", 10)])

    async def test_the_same_exercise_goes_on_without_being_named(self):
        screens, rows = await self.talk("I finished incline press 50 pounds for 8 reps log it", "55 pounds for 10 reps log it")
        self.assertEqual(screens[1], "")
        self.assertEqual(rows, [(self.INCLINE, 50.0, "lb", 8), (self.INCLINE, 55.0, "lb", 10)])

    async def test_without_a_request_or_a_yes_nothing_is_saved(self):
        for lines in (("I finished incline press 55 pounds", "10"), ("I finished in client press 55 pounds for 10 reps log it",), ("I finished in client press 55 pounds for 10 reps log it", "no"),
                      ("I finished in client press 55 pounds for 10 reps log it", "The music here is pretty loud"),
                      ("I finished incline press 55 pounds log it", "maybe later"), ("I finished incline press 55 pounds log it", "what time is it"),
                      ("I finished incline press 55 pounds log it", "I slept 10 hours"), ("I finished incline press 55 pounds log it", "my friend did 10 reps")):
            with self.subTest(lines):
                self.assertEqual((await self.talk(*lines))[1], [])

    async def test_an_unfinished_set_does_not_wait_forever(self):
        _, rows = await self.talk("I finished incline press 55 pounds log it", "It is raining", "My dog is funny", "I like pizza", "10")
        self.assertEqual(rows, [])

    async def test_a_new_whole_set_replaces_the_unfinished_one(self):
        _, rows = await self.talk("I finished incline press 55 pounds log it", "I finished incline press 50 pounds for 8 reps log it", "10")
        self.assertEqual(rows, [(self.INCLINE, 50.0, "lb", 8)])

    async def test_the_owners_second_phone_call(self):
        """Recognized lines of 2026-12-31, 05:04. "And wrap" was "ten reps", "login" was "log it", "16" was "sixty"."""
        screens, rows = await self.talk("I finished in client price 55 pounds", "Yes", "And wrap", "10 wraps", "10 reps", "Login", "No it was 16", "Yes")
        got = "Incline dumbbell press, 55 pounds per hand, 10 reps."
        self.assertEqual(screens, ["Was that incline dumbbell press?", "How many reps?", "Did you mean 10 reps?", got, got, "", "Did you mean 60 pounds?", ""])
        self.assertEqual(rows, [(self.INCLINE, 60.0, "lb", 10)])

    async def test_numbers_that_sound_alike_are_checked_only_when_unlikely(self):
        for start, line, answer, asked, weight in ((55, "No it was 16", "no", True, 16.0), (55, "Actually it was 16", "60", True, 60.0), (55, "Actually it was 16", "no it was 60", True, 60.0),
                                                   (55, "Actually it was 16", "The music is loud", True, 55.0), (20, "Actually it was 16", "It is raining", False, 16.0),
                                                   (55, "Actually it was 60", "It is raining", False, 60.0), (12, "Actually it was 50", "yes", True, 15.0)):
            with self.subTest((start, line, answer)):
                screens, rows = await self.talk(f"I finished incline press {start} pounds for 8 reps log it", line, answer)
                self.assertEqual((screens[1].startswith("Did you mean"), rows), (asked, [(self.INCLINE, weight, "lb", 8)]))

    async def test_a_piece_can_be_changed_before_saving(self):
        _, rows = await self.talk("I finished incline press 55 pounds", "10 reps", "12 reps", "log it")
        self.assertEqual(rows, [(self.INCLINE, 55.0, "lb", 12)])

    async def test_ordinary_talk_is_left_alone(self):
        for line in ("I got 5 pounds lighter this month", "I finished work after 8 hours", "I did my taxes", "I finished a great book", "My friend finished 55 pounds for 10 reps",
                     "I want to do 55 pounds for 10 reps"):
            with self.subTest(line):
                screens, rows = await self.talk(line)
                self.assertNotIn(screens[0], ("Which exercise was it?", "How many reps?"))
                self.assertFalse(screens[0].startswith("Was that"))
                self.assertEqual(rows, [])

    async def test_an_unfinished_set_survives_a_dropped_connection(self):
        client = await self.client()
        await client.say("I finished incline press 55 pounds log it")
        await client.close()
        await client.connect()
        await client.say("10 reps")
        self.assertEqual(self.rows(client.session_id), [(55.0, 10, 1)])


class PhoneTalk(EndToEnd):
    """Helpers for whole conversations as the phone writes them."""
    PRESS, BASIS = "incline dumbbell press", "Is that per side or total?"
    FIRST = "I finished incline press 50 pounds for 8 reps log it"

    async def talk(self, *lines):
        client = await self.client(self.token(fixtures.seed(self.db)))
        out = [await client.say(line) for line in lines]
        rows = [(r["name"], r["weight"], r["reps"]) for r in self.db.execute(
            "SELECT e.name, weight, reps FROM sets JOIN exercises e ON e.id=exercise_id WHERE session_id=? ORDER BY sets.id", (client.session_id,))]
        return out, rows

    @staticmethod
    def said(result):
        return result["audio"].rstrip(b"\0").decode()

    async def expect(self, lines, rows, **last):
        out, stored = await self.talk(*lines)
        self.assertEqual(stored, rows, lines)
        if "said" in last:
            self.assertEqual(self.said(out[-1]), last["said"], lines)
        if "screen" in last:
            self.assertEqual(out[-1]["screen"], last["screen"], lines)


class OnThePhone(PhoneTalk):
    """the exercise of the moment, one read-back after a clarification, and nothing saved by guessing."""

    # the exercise of the moment
    async def test_the_exercise_goes_on_through_sets_rest_and_chat(self):
        out, rows = await self.talk("I'm doing incline press now", "55 pounds for 10 reps", "log it", "My dog is funny", "Start a rest timer for 5 seconds", "60 for 8 log it", "same weight 7 reps", "log it")
        self.assertEqual(rows, [(self.PRESS, 55, 10), (self.PRESS, 60, 8), (self.PRESS, 60, 7)])
        self.assertEqual((out[1]["outcome"], out[1]["screen"], self.said(out[1])), ("silent", ["Incline dumbbell press, 55 pounds per hand, 10 reps."], ""))  # shown, not said: nothing was unclear

    async def test_only_a_clear_statement_about_now_changes_it(self):
        for line in ("My friend did squats 200 for 5", "I might do squats next", "Tomorrow I'm doing squats", "What did I lift last time on squats?", "I usually start with squats", "Should I do squats?",
                     "I'm doing squats on Friday", "I watched a video about squats"):
            with self.subTest(line):
                await self.expect([self.FIRST, line, "55 pounds for 9 log it"], [(self.PRESS, 50, 8), (self.PRESS, 55, 9)])
        for line in ("Moving on to squats", "I'm doing squats now", "Okay, next up is squats", "Let's do squats", "Switching to squats"):
            with self.subTest(line):
                out, rows = await self.talk(self.FIRST, line, "135 pounds for 5 log it")
                self.assertEqual((out[1]["sets"], rows), ([], [(self.PRESS, 50, 8), ("squat", 135, 5)]))  # the switch itself is no set

    async def test_an_earlier_workout_never_says_what_is_done_today(self):
        await self.expect(["55 pounds for 10 reps log it"], [], said="Which exercise was it?")  # the last call was incline press
        client = await self.client()
        await client.say(self.FIRST)
        await client.send("session.end")
        await client.wait("session.ended")
        await client.close()
        again = await self.client(client.token)
        self.assertEqual(self.said(await again.say("55 pounds for 10 reps log it")), "Which exercise was it?")

    async def test_it_survives_a_reconnect(self):
        client = await self.client()
        await client.say("I'm doing incline press now")
        await client.close()
        await client.connect()
        await client.say("55 pounds for 10 reps log it")
        self.assertEqual(self.rows(client.session_id), [(55.0, 10, 1)])

    async def test_an_unclear_or_alternating_exercise_is_asked_about(self):
        ask = "Was that incline dumbbell press?"
        await self.expect(["I'm doing squats", "Moving on to in client price"], [], said=ask)
        await self.expect(["I'm doing squats", "Moving on to in client price", "yes", "55 for 8 log it"], [(self.PRESS, 55, 8)])
        await self.expect(["I'm doing squats", "Moving on to in client price", "no", "bench press", "55 pounds for 8 log it"], [("bench press", 55, 8)])
        await self.expect(["I'm doing squats", "Moving on to in client price", "The music is loud", "55 for 8 log it"], [], said=ask)
        two = [self.FIRST, "I finished squats 135 pounds for 5 log it", "I finished incline press 50 pounds for 7 log it"]
        await self.expect([*two, "50 for 6 log it"], [(self.PRESS, 50, 8), ("squat", 135, 5), (self.PRESS, 50, 7)], said=ask)
        await self.expect([self.FIRST, "I finished blorping 55 pounds for 10 log it"], [(self.PRESS, 50, 8)], said=ask)

    async def test_a_correction_keeps_its_target_when_the_exercise_changes(self):
        await self.expect([self.FIRST, "Moving on to bench press", "Actually it was 55"], [(self.PRESS, 55, 8)])
        await self.expect([self.FIRST, "That was curls", "per side"], [("curl", 50, 8)], said="Curl, 50 pounds per side, 8 reps.")
        await self.expect(["I finished incline press 50 pounds for 8 reps", "No that was curls"], [("curl", 50, 8)], said=self.BASIS)

    async def test_an_unfinished_set_does_not_cross_over_to_the_next_exercise(self):
        await self.expect(["I finished incline press 50 pounds", "I'm doing bench press now", "10"], [])

    # numbers
    async def test_unlikely_numbers_are_asked_about_before_anything_is_saved(self):
        for lines, rows, said in ((["I finished incline press 16 pounds for 8 reps log it"], [], "Did you mean 60 pounds?"),
                                  (["I finished incline press 16 pounds for 8 reps log it", "yes"], [(self.PRESS, 60, 8)], "60 pounds per hand, 8 reps."),
                                  (["I finished incline press 16 pounds for 8 reps log it", "no"], [(self.PRESS, 16, 8)], "16 pounds per hand, 8 reps."),
                                  (["I finished incline press 16 pounds for 8 reps log it", "log it"], [], "Did you mean 60 pounds?"),
                                  (["I finished incline press 16 pounds for 8 reps", "The music is loud", "log it"], [], "Did you mean 60 pounds?"),
                                  (["I finished incline press 16 pounds for 8 reps", "Actually it was 60"], [], "60 pounds per hand, 8 reps."),
                                  (["I finished incline press 55 pounds for 50 reps log it"], [], "Did you mean 15 reps?"),
                                  (["I finished incline press 55 pounds for 50 reps log it", "15"], [(self.PRESS, 55, 15)], "55 pounds per hand, 15 reps."),
                                  (["I finished incline press 55 pounds for 15 reps log it"], [(self.PRESS, 55, 15)], ""),
                                  (["I finished incline press 40 pounds for 8 reps log it"], [(self.PRESS, 40, 8)], "")):
            with self.subTest(lines):
                await self.expect(lines, rows, said=said)

    async def test_an_unlikely_number_never_becomes_a_record_by_itself(self):
        await self.expect(["I finished incline press 80 pounds for 5 reps", "I finished incline press 90 pounds for 50 reps"], [(self.PRESS, 80, 5)], said="Did you mean 15 reps?")

    async def test_a_missing_weight_can_be_the_same(self):
        await self.expect([self.FIRST, "Another 10 reps", "same", "log it"], [(self.PRESS, 50, 8), (self.PRESS, 50, 10)])
        await self.expect([self.FIRST, "I did 9 reps"], [(self.PRESS, 50, 8)], said="What weight?")

    # reading back
    async def test_a_cleared_up_set_is_read_back_once_and_only_its_facts(self):
        for lines, said in ((["I finished in client price 60 pounds per hand", "yes", "10 reps"], "60 pounds per hand, 10 reps."),
                            (["I finished incline press 55 pounds log it", "10"], "55 pounds per hand, 10 reps."),       # saved on request: the facts, no word about saving
                            (["I finished incline press 80 pounds", "5"], "80 pounds per hand, 5 reps."),                 # saved as a record: the same
                            (["55 pounds for 10 reps", "incline press"], "Incline dumbbell press, 55 pounds per hand, 10 reps."),  # the exercise was the missing piece
                            (["I finished leg press 90 pounds", "10 reps"], self.BASIS), (["I finished leg press 90 pounds", "10 reps", "per side"], "90 pounds per side, 10 reps."),
                            (["I finished incline press 55 pounds", "10", "log it"], ""), (["I finished incline press 55 pounds for 10 reps log it"], ""),
                            ([self.FIRST, "Actually it was 55"], ""), (["Stay quiet", "I finished incline press 55 pounds log it", "10"], "55 pounds per hand, 10 reps.")):
            with self.subTest(lines):
                out, _ = await self.talk(*lines)
                self.assertEqual(self.said(out[-1]), said)
                self.assertNotRegex(self.said(out[-1]).lower(), "saved|logged|record")

    async def test_the_card_says_recognized_only_for_a_set_that_was_understood(self):
        client = await self.client()
        for line in ("I finished incline press 55 pounds", "10", "log it", "I finished incline press 16 pounds for 8 reps", "never mind", "Which one?"):
            await client.say(line)
        cards = [(m["text"], m["status"], m.get("recognized")) for m in client.messages if m["type"] == "screen"]
        self.assertEqual(cards[:3], [("How many reps?", "not_saved", None), ("Incline dumbbell press, 55 pounds per hand, 10 reps.", "not_saved", True), ("Did you mean 60 pounds?", "not_saved", None)])
        self.assertTrue(all(c[2] is None for c in cards[2:]))

    async def test_a_read_back_that_is_wrong_is_not_played(self):
        client = await self.client()
        await client.say("I finished incline press 55 pounds log it")
        self.server.faults["alter"] = lambda words: words.replace("55", "65")
        wrong = await client.say("10")
        self.assertEqual((wrong["outcome"], wrong["audio"], wrong["status"][-1], [(s["weight"], s["reps"]) for s in wrong["sets"]]), ("withheld", b"", "withheld", [(55, 10)]))  # one more try, then not spoken
        self.assertEqual(wrong["timing"]["attempts"], 2)

    async def test_a_reconnect_does_not_read_it_back_again_or_save_twice(self):
        client = await self.client()
        await client.say("I finished incline press 55 pounds log it")
        first = await client.say("10", utterance_id="again")
        await client.close()
        await client.connect()
        second = await client.say("10", utterance_id="again")
        self.assertEqual((self.said(first), self.said(second)), ("55 pounds per hand, 10 reps.", ""))
        self.assertEqual(self.rows(client.session_id), [(55.0, 10, 1)])

    async def test_a_read_back_can_be_interrupted(self):
        client = await self.client()
        await client.say("I finished incline press 55 pounds log it")
        await client.say("10", utterance_id="long")
        await client.send("speech.start", utterance_id="next")
        await client.wait("audio.stop", utterance_id="long")
        self.assertEqual(self.rows(client.session_id), [(55.0, 10, 1)])

    # saving
    async def test_only_a_clear_request_saves(self):
        for line in ("Log it?", "Save that money", "Should I log it?", "Don't log it", "I'll log it later", "I never log it", "My friend will log it", "I lost my luggage", "Or I'll get"):
            with self.subTest(line):
                await self.expect(["I finished incline press 50 pounds for 8 reps", line], [])
        for line in ("Login", "Luggage", "Lock it", "Log", "Save this last one", "Log it please"):
            with self.subTest(line):
                await self.expect(["I finished incline press 50 pounds for 8 reps", line], [(self.PRESS, 50, 8)])

    async def test_a_misheard_log_it_means_nothing_without_a_set(self):
        for line in ("Login", "Luggage", "Log"):
            with self.subTest(line):
                out, rows = await self.talk(line)
                self.assertNotIn("Which set do you mean?", out[0]["screen"])
                self.assertEqual(rows, [])

    async def test_the_second_phone_call_as_it_was_heard(self):
        """Every line the iPhone wrote on 2026-12-31 in gate A. Before, the bench sets went to incline press and nothing saved them."""
        heard = ("I'm doing blood pressure now", "I'm doing in quiet press now", "I'm doing inclined press now", "I'm doing inclined rest now", "55 pounds for 10 reps", "Log it", "I finished 60 pounds", "Eight", "Log it",
                 "No it was actually 60 pounds", "Moving onto binge press", "Moving onto bench press", "50 pounds for 10 reps", "Total", "Another set it wraps", "Another set eight wraps", "Another set eight wraps",
                 "Same weight", "Luggage for me", "Luggage for me", "Log get for me")
        out, rows = await self.talk(*heard)
        self.assertEqual(rows, [(self.PRESS, 55, 10), (self.PRESS, 60, 8), ("bench press", 50, 10), ("bench press", 50, 8)])
        shown = [o["screen"][0] if o["screen"] else "" for o in out]
        self.assertEqual(shown[:4], ["Which exercise was it?", "Was that incline dumbbell press?", *[f"Exercise: {self.PRESS}"] * 2])
        self.assertEqual((shown[9:12], shown[-1]), (["I have 60 pounds. What should it be?", *["Exercise: bench press"] * 2], "That set is already saved."))

    async def test_a_misheard_number_of_reps_is_only_suggested(self):
        start = ["I'm doing incline press now"]
        for lines, rows, said in ((["50 pounds it wraps log it"], [], "Did you mean 8 reps?"), (["50 pounds it wraps", "log it"], [], "Did you mean 8 reps?"), (["50 pounds it wraps", "yes", "log it"], [(self.PRESS, 50, 8)], ""),
                                  (["50 pounds it wraps", "no"], [], "How many reps?"), (["50 pounds it wraps", "9"], [], "50 pounds per hand, 9 reps."), (["50 pounds it wraps", "The music is loud"], [], None),
                                  (["I finished 50 pounds", "and wrap"], [], "Did you mean 10 reps?"), (["I finished 50 pounds", "ate"], [], "Did you mean 8 reps?")):
            with self.subTest(lines):
                await self.expect(start + lines, rows, **({"said": said} if said is not None else {}))

    async def test_the_third_phone_call_as_it_was_heard(self):
        """Gate A, second run, 2026-12-31. Three lines had to be repeated then; here they are not."""
        heard = ("I am doing incline press now", "55 pounds for 10 reps", "Lock it", "I finished 60 pounds", "Eight wrapped", "Log it", "No it was actually 65", "Moving onto bench press", "50\u00d74010 reps", "Yes", "Pounds", "Total",
                 "Another set it wraps", "Steam weight", "Yes", "Log it to me")
        out, rows = await self.talk(*heard)
        self.assertEqual(rows, [(self.PRESS, 55, 10), (self.PRESS, 65, 8), ("bench press", 50, 10), ("bench press", 50, 8)])
        self.assertEqual([out[i]["screen"] for i in (4, 8, 13)], [["Incline dumbbell press, 60 pounds per hand, 8 reps."], ["Did you mean 10 reps?"], ["Did you mean 8 reps?"]])
        for line in ("My coffee is full of steam", "The team weighs a lot", "I wrapped 10 presents"):
            with self.subTest(line):
                await self.expect(["I'm doing incline press now", line], [])

    async def test_a_number_alone_answers_what_should_it_be(self):
        for lines, rows in ((["Actually it was 50 pounds", "55"], [(self.PRESS, 55, 8)]), (["Actually it was 50 pounds", "10 reps"], [(self.PRESS, 50, 10)]), (["Actually it was 50 pounds", "My dog is funny", "55"], [(self.PRESS, 50, 8)])):
            with self.subTest(lines):
                await self.expect([self.FIRST, *lines], rows)
        out, _ = await self.talk("I finished incline press 50 pounds for 8 reps", "Actually it was 55")
        self.assertEqual(out[1]["screen"], ["Incline dumbbell press, 55 pounds per hand, 8 reps."])  # not the old figure

    async def test_everyday_sentences_are_not_taken_for_gym_words(self):
        for line in ("My blood pressure is high", "I'm doing great under pressure", "I need a rest now", "I'm doing the rest tomorrow", "The price is high", "My wife ate wraps", "Look it up for me", "I lost my luggage for the trip",
                     "I went to the beach", "How do you log in?", "I'm moving on to a new job"):
            with self.subTest(line):
                out, rows = await self.talk("I'm doing incline press now", "55 pounds for 10 reps", line, "60 pounds for 8 log it")
                self.assertEqual((rows, [t for t in out[2]["screen"] if t.startswith(("Exercise", "Was that", "Which", "Did you mean"))]), ([(self.PRESS, 60, 8)], []))

    async def test_an_unfinished_or_unsaved_set_can_be_dropped(self):
        await self.expect(["I finished incline press 55 pounds", "Never mind", "10", "log it"], [], said="Which set do you mean?")
        await self.expect(["I finished incline press 50 pounds for 8 reps", "Scratch that", "log it"], [], said="Which set do you mean?")
        await self.expect([self.FIRST, "Scratch that"], [(self.PRESS, 50, 8)])  # a saved set is never deleted by voice


class WrongExercise(PhoneTalk):
    """the exercise of a saved set is corrected by voice, in place, and only when everything is clear."""
    BENCH = ("I finished bench press 50 pounds for 10 reps", "total")  # saves itself as the first set
    WAS = "Actually, that was incline dumbbell press"
    HAND, MEAN = "Is 50 pounds per hand or total?", "Do you mean bench press, 50 pounds in total, 10 reps?"
    SAVED = [("bench press", 50, 10)]

    def all_rows(self):
        return [dict(r) for r in self.db.execute("SELECT s.*, e.name FROM sets s JOIN exercises e ON e.id=s.exercise_id ORDER BY s.id")]

    async def test_the_same_row_is_changed_after_the_load_is_clear(self):
        client = await self.client(self.token(fixtures.seed(self.db)))
        for line in self.BENCH:
            await client.say(line)
        before = self.all_rows()[-1]
        asked = await client.say(self.WAS)
        self.assertEqual((asked["screen"], asked["sets"], self.all_rows()[-1]), ([self.HAND], [], before))  # nothing is written yet
        done = await client.say("per hand")
        after = self.all_rows()[-1]
        same = ("id", "session_id", "profile_id", "performed_at", "weight", "unit", "weight_kg", "reps", "set_number")
        self.assertEqual({k: after[k] for k in same}, {k: before[k] for k in same})
        self.assertEqual((after["name"], after["load_basis"], after["revision"]), (self.PRESS, "per_hand", before["revision"] + 1))
        self.assertEqual((self.said(done), [(s["set_id"], s["exercise"], s["revision"]) for s in done["sets"]]), ("Incline dumbbell press, 50 pounds per hand, 10 reps.", [(before["id"], self.PRESS, after["revision"])]))
        history = await client.say("What did I lift last time on incline press?")
        self.assertNotIn("50", self.said(history))  # this call is not "last time"
        await self.expect([*self.BENCH, self.WAS, "per hand", "60 pounds for 8 reps log it"], [(self.PRESS, 50, 10), (self.PRESS, 60, 8)])  # the exercise of the moment follows

    async def test_a_clear_correction_that_counts_the_same_way_is_silent(self):
        client = await self.client(self.token(fixtures.seed(self.db)))
        for line in (*self.BENCH, "I finished squats 100 pounds for 5 reps", "total", "Moving on to bench press", "55 pounds for 9 reps log it"):
            await client.say(line)
        done = await client.say("Sorry, that was squats")
        self.assertEqual((done["outcome"], done["screen"], [(s["exercise"], s["weight"], s["set_number"], s["record"]["is_record"]) for s in done["sets"]]), ("silent", [], [("squat", 55, 2, False)]))
        self.assertEqual(self.all_rows()[-1]["load_basis"], "total")

    async def test_records_of_both_exercises_are_counted_again(self):
        client = await self.client(self.token(fixtures.seed(self.db)))
        for line in ("I finished squats 100 pounds for 5 reps", "total", *self.BENCH[:1], "total", "I finished bench press 45 pounds for 8 reps log it", "I finished bench press 48 pounds for 8 reps log it", "I finished squats 110 pounds for 3 reps"):
            await client.say(line)
        await client.say("The first bench press set was squats")
        rows = {r["id"]: r for r in self.all_rows()[-5:]}
        sets = {(s["exercise"], s["weight"]): s for s in Records(self.db, next(iter(rows.values()))["profile_id"]).session_sets(client.session_id)}
        self.assertEqual({k: (v["set_number"], v["record"]["is_record"]) for k, v in sets.items()},
                         {("squat", 100): (1, True), ("squat", 50): (2, False), ("squat", 110): (3, True), ("bench press", 45): (1, True), ("bench press", 48): (2, True)})
        await client.say("I finished bench press 40 pounds for 8 reps log it")
        self.assertEqual([r["set_number"] for r in self.all_rows() if r["session_id"] == client.session_id and r["name"] == "bench press"], [1, 2, 3])  # no number twice

    async def test_a_no_a_cancel_or_silence_changes_nothing(self):
        start = [*self.BENCH, self.WAS]
        for lines, said in ((["never mind"], "Okay, I left it as it is."), (["leave it"], "Okay, I left it as it is."), (["My dog is funny"], None), (["My dog is funny", "per hand"], None), (["yes"], None), (["log it"], None),
                            (["Is it per hand?"], None)):
            with self.subTest(lines):
                await self.expect(start + lines, self.SAVED, **({"said": said} if said else {}))
        await self.expect([*start, "25 per hand"], [(self.PRESS, 25, 10)], said="Incline dumbbell press, 25 pounds per hand, 10 reps.")

    async def test_it_asks_which_set_when_it_could_be_another(self):
        moved = [*self.BENCH, "Moving on to curls", self.WAS]
        await self.expect(moved, self.SAVED, said=self.MEAN)
        await self.expect([*moved, "yes", "per hand", "20 pounds for 9 reps"], [(self.PRESS, 50, 10), ("curl", 20, 9)])  # curls stay the exercise of the moment
        for answer in ("no", "Okay, so my dog is funny", "save it"):
            with self.subTest(answer):
                await self.expect([*moved, answer, "per hand"], self.SAVED)
        waiting = ["I finished incline press 40 pounds for 8 reps", *self.BENCH, "That was squats"]  # one unsaved, one saved
        await self.expect(waiting, self.SAVED, said=self.MEAN)
        await self.expect([*waiting, "yes", "total"], [("squat", 50, 10)])
        two = [*self.BENCH, "60 pounds for 8 reps log it", "The bench press set was squats"]
        await self.expect([*two, "no"], [*self.SAVED, ("bench press", 60, 8)], said="Which set do you mean?")
        await self.expect([*two, "no", "the first one", "total"], [("squat", 50, 10), ("bench press", 60, 8)])
        await self.expect([*two, "no", "the 60 pound one", "total"], [*self.SAVED, ("squat", 60, 8)])

    async def test_that_one_is_the_last_one_and_set_one_is_the_first(self):
        two = [*self.BENCH, "60 pounds for 8 reps log it"]
        await self.expect([*two, "That one was squats", "total"], [*self.SAVED, ("squat", 60, 8)])
        await self.expect([*two, "Set one was squats", "total"], [("squat", 50, 10), ("bench press", 60, 8)])
        await self.expect([*two, "The second set was squats", "total"], [*self.SAVED, ("squat", 60, 8)])

    async def test_an_earlier_set_can_be_named_and_the_present_exercise_stays(self):
        await self.expect([*self.BENCH, "I finished squats 100 pounds for 5 reps", "total", "The bench press set was incline dumbbell press", "per hand", "110 pounds for 5 reps log it"],
                          [(self.PRESS, 50, 10), ("squat", 100, 5), ("squat", 110, 5)])

    async def test_other_sentences_change_nothing(self):
        for line in ("Moving on to curls", "That was a great bench press", "That was heavy", "Was that curls?", "He said that was curls", "My friend was doing curls", "Next is curls", "I did curls yesterday", "That was curls on TV",
                     "I might do curls", "The music was great", "I like curls", "This is curls", "Maybe that was the best bench press of the week"):
            with self.subTest(line):
                out, rows = await self.talk(*self.BENCH, line)
                self.assertEqual((rows, out[-1]["sets"], [t for t in out[-1]["screen"] if t.endswith("?")]), (self.SAVED, [], []))

    async def test_what_was_heard_badly_is_asked_about(self):
        await self.expect([*self.BENCH, "That was in client price"], self.SAVED, said="Was that incline dumbbell press?")
        await self.expect([*self.BENCH, "That was in client price", "yes", "per hand"], [(self.PRESS, 50, 10)])
        await self.expect([*self.BENCH, "That was in client price", "no"], self.SAVED, said="Which exercise was it?")
        await self.expect([*self.BENCH, "That was not bench press", "incline press", "per hand"], [(self.PRESS, 50, 10)])
        await self.expect([*self.BENCH, "That was a press"], self.SAVED)

    async def test_numbers_said_with_it_are_never_dropped_or_guessed(self):
        told = [*self.BENCH, "That was incline dumbbell press, 16 per hand"]
        await self.expect(told, self.SAVED, said=self.MEAN)
        await self.expect([*self.BENCH, "That was squats, 60 pounds", "yes", "total"], [("squat", 60, 10)])
        await self.expect([*self.BENCH, "That was squats 12"], self.SAVED, said="I did not catch that set. Can you say it again?")
        await self.expect([*self.BENCH, "That was squats, 15 pounds", "yes"], self.SAVED, said="Did you mean 50 pounds?")
        await self.expect([*self.BENCH, "That was squats, 15 pounds", "yes", "no", "total"], [("squat", 15, 10)])
        await self.expect([*self.BENCH, "That was squats, 15 pounds", "yes", "okay so anyway"], self.SAVED)

    async def test_repeating_and_reconnecting_do_not_change_it_twice(self):
        client = await self.client(self.token(fixtures.seed(self.db)))
        for line in (*self.BENCH, self.WAS):
            await client.say(line)
        await client.close()
        await client.connect()
        done = await client.say("per hand", utterance_id="answer")
        self.assertEqual(len(done["sets"]), 1)
        row = self.all_rows()[-1]
        await client.close()
        await client.connect()
        again = await client.say("per hand", utterance_id="answer")
        self.assertEqual((self.all_rows()[-1], self.said(again)), (row, ""))
        repeated = await client.say(self.WAS)
        self.assertEqual((repeated["screen"], self.all_rows()[-1]), ([f"That set is already {self.PRESS}."], row))

    async def test_a_set_that_changed_in_the_meantime_is_not_touched(self):
        client = await self.client(self.token(fixtures.seed(self.db)))
        for line in (*self.BENCH, self.WAS):
            await client.say(line)
        self.db.execute("UPDATE sets SET revision=revision+1, reps=9 WHERE id=(SELECT MAX(id) FROM sets)")
        done = await client.say("per hand")
        self.assertEqual((self.said(done), self.all_rows()[-1]["name"], self.all_rows()[-1]["reps"]), ("That set has changed. Please say it again.", "bench press", 9))

    async def test_another_person_and_another_call_are_out_of_reach(self):
        first = await self.client(self.token(fixtures.seed(self.db)))
        for line in self.BENCH:
            await first.say(line)
        rows = self.all_rows()
        other = await self.client(self.token(fixtures.seed(self.db)))
        await other.say(self.WAS)
        await other.say("The bench press set was squats")
        self.assertEqual([r for r in self.all_rows() if r["id"] in {x["id"] for x in rows}], rows)
        await first.send("session.end")
        await first.wait("session.ended")
        await first.close()
        later = await self.client(first.token)
        await later.say(self.WAS)
        self.assertEqual([r for r in self.all_rows() if r["id"] in {x["id"] for x in rows}], rows)

    async def test_every_way_to_answer_a_suggested_number(self):
        asked = ["I'm doing incline press now", "50 pounds it wraps"]
        for lines, reps in ((["yes", "log it"], 8), (["10 reps", "log it"], 10), (["no, 10 reps", "log it"], 10), (["no", "9", "log it"], 9),
                            (["no", "log it"], None), (["log it", "log it"], None), (["The weather is nice", "My dog is funny", "It is late", "yes", "log it"], None),
                            (["My blood pressure is high", "log it"], None), (["Save that money", "log it"], None), (["He said yes", "log it"], None), (["Tomorrow I will do 8 reps", "log it"], None)):
            with self.subTest(lines):
                await self.expect(asked + lines, [(self.PRESS, 50, reps)] if reps else [])

    async def test_an_interrupted_or_repeated_answer_counts_once(self):
        client = await self.client(self.token(fixtures.seed(self.db)))
        for line in ("I'm doing incline press now", "50 pounds it wraps"):
            await client.say(line)
        await client.send("speech.start", utterance_id="half")  # starts to answer, says nothing, and the line drops
        await client.close()
        await client.connect()
        await client.say("yes", utterance_id="answer")
        await client.say("log it", utterance_id="save")
        await client.close()
        await client.connect()
        for uid, line in (("answer", "yes"), ("save", "log it")):  # delivered again
            await client.say(line, utterance_id=uid)
        self.assertEqual(self.rows(client.session_id), [(50.0, 8, 1)])

    async def test_a_set_and_the_request_in_one_breath(self):
        """Found by replaying the phone's own words after a correction."""
        for ending in ("log it for me", "luggage for me", "look it", "log it please", "save that set for me", "and log it for me"):
            with self.subTest(ending):
                await self.expect(["I'm doing incline press now", f"55 pounds for 8 reps {ending}"], [(self.PRESS, 55, 8)])
        for ending in ("luggage day", "log it later", "my dog is funny"):
            with self.subTest(ending):
                await self.expect(["I'm doing incline press now", f"55 pounds for 8 reps {ending}"], [])

    async def test_the_fourth_phone_call_as_it_was_heard(self):
        """Gate A on 2026-12-31, 12:39 UTC. "Per hand" was misheard four times and the question was gone after the first."""
        start = ["I'm doing in Clyde press now", "I'm doing incline press now", "55 pounds for 10 reps", "Lock", "I finished 60 pounds", "Eight reps", "Log it", "No it was actually 65",
                 "Moving on to bench press", "I finished 50 pounds for 10 reps", "total", "Another set eight reps", "Same with last one", "Log it", "Actually that was incline dumbbell press"]
        saved = [(self.PRESS, 55, 10), (self.PRESS, 65, 8), ("bench press", 50, 10)]
        for answer in ("Comprehend", "Her hand", "Her aunt", "Per hand"):
            with self.subTest(answer):
                await self.expect([*start, answer], [*saved, (self.PRESS, 50, 8)], said="Incline dumbbell press, 50 pounds per hand, 8 reps.")
        await self.expect([*start, "Purple", "Brand new", "Per hand"], [*saved, (self.PRESS, 50, 8)])  # not understood: asked again
        await self.expect([*start, "Purple"], [*saved, ("bench press", 50, 8)], said=self.HAND)
        await self.expect([*start, "Purple", "Purple", "Purple", "Per hand"], [*saved, ("bench press", 50, 8)])  # not for ever
        await self.expect([*start, "no"], [*saved, ("bench press", 50, 8)], said="Okay, I left it as it is.")
        await self.expect([*self.BENCH, "The bench press set was squashed"], self.SAVED, said="Was that squat?")
        await self.expect([*self.BENCH, "The bench press set was squashed", "yes", "total"], [("squat", 50, 10)])

    async def test_any_way_to_say_the_same_as_before(self):
        """Owner, 2026-12-31: only "same weight" was understood."""
        start = [*self.BENCH, "55 pounds for 9 reps log it"]
        rows = [*self.SAVED, ("bench press", 55, 9)]
        for answer in ("The same with last one", "same as the last one", "same as last time", "like the last set", "as before", "just like before", "the last weight", "same one", "no change", "keep it the same",
                       "it is the same as the one before", "previous weight", "the same", "same pounds"):
            with self.subTest(answer):
                await self.expect([*start, "another set 8 reps", answer, "log it"], [*rows, ("bench press", 55, 8)])
        await self.expect([*start, "I finished 45 pounds", "same as the last one"], rows, said="45 pounds in total, 9 reps.")
        for whole in ("the same with last one", "same as the last set", "another one just like the last", "did the same", "one more like that", "same as last one"):
            with self.subTest(whole):
                await self.expect([*start, whole], rows, screen=["Bench press, 55 pounds in total, 9 reps."])  # shown, and saved only when asked
        await self.expect([*start, "same as last one but 12 reps", "log it"], [*rows, ("bench press", 55, 12)])
        for other in ("My mood is the same as before", "The last movie was great", "It is the same as before", "He did the same", "Same as last time?"):
            with self.subTest(other):
                await self.expect([*start, other, "log it"], rows)

    async def test_every_exercise_the_phone_is_taught_can_be_logged_and_asked_about(self):
        """Found before a real workout: the local logger knew six exercises and lost all others without a word."""
        swift = (ROOT.parent / "ios" / "WorkoutCompanion" / "App" / "GymWords.swift").read_text("utf-8")
        taught = re.findall(r'"([^"]+)"', swift.split("exercises = [")[1].split("]")[0])
        self.assertGreater(len(taught), 30)
        client = await self.client(self.token(fixtures.seed(self.db)))
        for name in (*taught, "face pulls", "push ups", "tricep pushdowns", "bulgarian split squats", "military press", "skull crushers"):
            with self.subTest(name):
                before = len(self.rows(client.session_id))
                await client.say(f"I finished {name} 95 pounds for 5 reps log it")
                await client.say("total")
                self.assertEqual(len(self.rows(client.session_id)), before + 1)
                stored = self.db.execute("SELECT e.name FROM sets s JOIN exercises e ON e.id=s.exercise_id ORDER BY s.id DESC LIMIT 1").fetchone()[0]
                said, kept = set(unfinished.lift_words(name)), set(unfinished.lift_words(stored))
                self.assertTrue(said <= kept and kept - said <= unfinished.EQUIPMENT, stored)  # "incline press" is the known incline dumbbell press
                self.assertIn("95 pounds", self.said(await client.say(f"What did I lift today on {name}?")))

    async def test_sets_without_a_weight(self):
        await self.expect(["I finished pull ups 10 reps log it"], [("pullup", None, 10)])
        await self.expect(["I'm doing dips now", "12 reps", "log it", "another 10 reps", "log it"], [("dip", None, 12), ("dip", None, 10)])
        await self.expect(["I'm doing dips now", "12 reps", "log it", "Actually, that was pull ups"], [("pullup", None, 12)])
        for line in ("Pull up a chair", "He finished pull ups 10 reps", "I might do pull ups", "I did the dishes"):
            with self.subTest(line):
                await self.expect([line, "log it"], [])

    async def test_questions_about_today_the_best_and_the_rest(self):
        client = await self.client(self.token(fixtures.seed(self.db)))
        for line in (*self.BENCH, "Start a rest timer for 60 seconds"):
            await client.say(line)
        for line, answer in (("What did I lift today on bench press?", "50 pounds in total, 10 reps."), ("What is my heaviest bench press?", "50 pounds in total, 10 reps."), ("How much rest is left?", "About 1 minute left.")):
            with self.subTest(line):
                self.assertEqual(self.said(await client.say(line)), answer)

    async def test_the_history_after_a_restart_has_the_right_exercise(self):
        first = await self.client(self.token(fixtures.seed(self.db)))
        for line in (*self.BENCH, self.WAS, "per hand"):
            await first.say(line)
        await first.send("session.end")
        await first.wait("session.ended")
        await first.close()
        with LiveServer(self.path) as again:
            later = DesktopClient(again.url, first.token)
            await later.connect()
            self.addAsyncCleanup(later.close)
            self.assertEqual(self.said(await later.say("What did I lift last time on incline press?")), "50 pounds per hand, 10 reps.")
            self.assertEqual(self.said(await later.say("What did I lift last time on bench press?")), "Nothing recorded for bench press.")
            await later.close()

    async def test_a_known_name_is_used_and_no_twin_is_made(self):
        await self.expect([*self.BENCH, "That was incline press", "per hand"], [(self.PRESS, 50, 10)])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM exercises WHERE name='incline press'").fetchone()[0], 0)

    async def test_a_misheard_number_needs_a_plain_yes(self):
        for answer in ("okay so my dog is funny", "The music is loud", "log it", "sure is loud in here"):
            with self.subTest(answer):
                await self.expect(["I'm doing incline press now", "50 pounds it wraps", answer], [])
                out, rows = await self.talk("I'm doing incline press now", "50 pounds it wraps", answer, "log it")
                self.assertEqual(rows, [])


class OwnNames(PhoneTalk):
    """an exercise that is in no list is used after a yes, for this person only."""
    DOING, NEW = "I'm doing good mornings now", "New exercise, good mornings?"
    DONE = "I finished good mornings 95 pounds for 5 reps"
    ROW = ("good mornings", 95, 5)

    def names(self):
        return [r["name"] for r in self.db.execute("SELECT name FROM exercises ORDER BY id")]

    async def test_a_name_is_used_after_a_yes_and_makes_no_set(self):
        out, rows = await self.talk(self.DOING, "yes")
        self.assertEqual(([o["screen"] for o in out], rows, "good mornings" in self.names()), ([[self.NEW], ["Exercise: good mornings"]], [], True))
        await self.expect([self.DOING, "yes", "95 pounds for 5 reps", "total"], [self.ROW], said="95 pounds in total, 5 reps.")  # a first weight saves itself, as always
        await self.expect([self.DOING, "yes", "95 pounds for 5 reps", "total", "90 pounds for 6 reps"], [self.ROW])  # an ordinary one does not
        await self.expect([self.DOING, "yes", "95 pounds for 5 reps", "total", "90 pounds for 6 reps", "log it", "same as last one", "log it"], [self.ROW, ("good mornings", 90, 6), ("good mornings", 90, 6)])

    async def test_a_whole_set_waits_for_the_name_and_keeps_its_figures(self):
        await self.expect([self.DONE], [], said=self.NEW)
        await self.expect([self.DONE, "yes"], [self.ROW], said=self.BASIS)
        await self.expect(["I finished good mornings 95 pounds", "yes"], [], said="How many reps?")
        await self.expect(["I finished good mornings 95 pounds", "yes", "5 reps", "total"], [self.ROW])
        await self.expect([self.DONE + " log it", "log it"], [], said=self.NEW)  # a wish to save is no yes to the name
        await self.expect(["I'm doing bench press now", self.DOING, "95 pounds for 5 reps"], [], said=self.NEW)  # not a bench press
        await self.expect(["I'm doing bench press now", self.DOING, "95 pounds for 5 reps", "yes"], [self.ROW])
        await self.expect(["I finished 95 pounds for 5 reps", "good mornings", "yes"], [self.ROW])

    async def test_without_a_clear_yes_nothing_is_kept(self):
        for start in (self.DOING, self.DONE):
            for lines in (["no"], ["never mind"], ["My dog is funny", "yes"], ["good morning to you too", "yes"], ["okay so my dog is funny"], ["log it"], ["is it?", "yes"], ["He said yes"], []):
                with self.subTest((start, lines)):
                    await self.expect([start, *lines], [])
                    self.assertNotIn("good mornings", self.names())

    async def test_another_name_before_the_yes(self):
        await self.expect([self.DONE, "no, kettlebell swings"], [], said="New exercise, kettlebell swings?")
        await self.expect([self.DONE, "no", "kettlebell swings", "yes", "total"], [("kettlebell swings", 95, 5)])
        await self.expect([self.DONE, "no, squats", "total"], [("squat", 95, 5)])
        self.assertNotIn("good mornings", self.names())

    async def test_without_a_weight(self):
        start = ["I finished kettlebell swings 20 reps", "yes"]
        await self.expect(start, [], said="What weight, or no weight?")
        await self.expect([*start, "no weight", "log it", "15 reps", "log it"], [("kettlebell swings", None, 20), ("kettlebell swings", None, 15)])  # asked once
        await self.expect([*start, "50 pounds", "total"], [("kettlebell swings", 50, 20)])

    async def test_one_name_however_it_is_written(self):
        await self.expect([self.DOING, "yes", "I finished Good Morning, 95 pounds for 5 reps"], [self.ROW])
        await self.expect(["I'm doing kettle-bell swings now", "yes", "I finished kettlebell swing 50 pounds for 5 reps"], [("kettle bell swings", 50, 5)])
        await self.expect(["I'm doing kettlebell swings now", "yes", "I'm doing swings now"], [], said="Was that kettlebell swings?")
        await self.expect([self.DOING, "yes", "I'm doing seated good mornings now"], [], said="New exercise, seated good mornings?")
        await self.expect(["I finished hip thrusters 95 pounds for 5 reps"], [], said="Was that hip thrust?")
        await self.expect(["I finished hip thrusters 95 pounds for 5 reps", "no"], [], said="New exercise, hip thrusters?")
        await self.expect(["I finished zercher squats 95 pounds for 5 reps", "yes", "total", "I finished squats 100 pounds for 5 reps"], [("zercher squat", 95, 5), ("squat", 100, 5)])
        self.assertEqual(len(self.names()), len({(r["profile_id"], r["name"]) for r in self.db.execute("SELECT * FROM exercises")}))

    async def test_the_next_call_knows_it_and_another_person_does_not(self):
        first = await self.client(self.token(fixtures.seed(self.db)))
        for line in (self.DONE, "yes", "total"):
            await first.say(line)
        await first.send("session.end")
        await first.wait("session.ended")
        await first.close()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM applied WHERE result LIKE '%exercise_new%'").fetchone()[0], 0)
        with LiveServer(self.path) as again:
            later = DesktopClient(again.url, first.token)
            await later.connect()
            self.addAsyncCleanup(later.close)
            self.assertEqual(self.said(await later.say("What did I lift last time on good mornings?")), "95 pounds in total, 5 reps.")
            self.assertEqual(self.said(await later.say("What is my heaviest good mornings?")), "95 pounds in total, 5 reps.")
            self.assertEqual((await later.say(self.DOING))["screen"], ["Exercise: good mornings"])
            done = await later.say("100 pounds for 5 reps")
            self.assertEqual([(s["exercise"], s["load_basis"], s["record"]["is_record"]) for s in done["sets"]], [("good mornings", "total", True)])
            await later.close()
        await self.expect([self.DOING], [], said=self.NEW)  # somebody else

    async def test_a_saved_set_gets_a_new_name(self):
        saved = ["I finished squats 100 pounds for 5 reps", "total"]
        client = await self.client(self.token(fixtures.seed(self.db)))
        for line in (*saved, "Actually, that was good mornings", "yes"):
            await client.say(line)
        before = dict(self.db.execute("SELECT * FROM sets ORDER BY id DESC LIMIT 1").fetchone())
        self.assertNotIn("good mornings", self.names())  # the load is not clear yet
        await client.say("total", utterance_id="answer")
        after = dict(self.db.execute("SELECT * FROM sets ORDER BY id DESC LIMIT 1").fetchone())
        self.assertEqual({k: v for k, v in after.items() if before[k] != v}.keys(), {"exercise_id", "revision", "updated_at"})
        await client.close()
        await client.connect()
        await client.say("total", utterance_id="answer")
        self.assertEqual(dict(self.db.execute("SELECT * FROM sets ORDER BY id DESC LIMIT 1").fetchone()), after)
        for lines in (["no"], ["never mind"], ["My dog is funny", "yes"], ["yes", "never mind"]):
            with self.subTest(lines):
                await self.expect([*saved, "Actually, that was good mornings", *lines], [("squat", 100, 5)])
        await self.expect([*saved, "Moving on to curls", "Actually, that was good mornings"], [("squat", 100, 5)], said="Do you mean squat, 100 pounds in total, 5 reps?")
        await self.expect([*saved, "Moving on to curls", "Actually, that was good mornings", "yes", "yes", "total"], [("good mornings", 100, 5)])
        await self.expect(["I finished incline press 40 pounds for 5 reps", "No, that was good mornings", "yes"], [("good mornings", 40, 5)])  # not saved yet, then a first weight

    async def test_corrected_numbers_make_no_second_set(self):
        squat = ["I'm doing squats now", "100 pounds for 5 reps", "total"]
        mine = [self.DOING, "yes", "95 pounds for 5 reps", "total"]
        for start, name in ((squat, "squat"), (mine, "good mornings")):
            for line in ("Actually it was 105 pounds for 6 reps", "No, it was 105 pounds for 6 reps", "I meant 105 pounds for 6 reps"):
                with self.subTest((name, line)):
                    await self.expect([*start, line], [(name, 105, 6)])
        await self.expect([*mine, "actually it was 6 reps"], [("good mornings", 95, 6)])
        await self.expect([*squat, "Actually I finished 105 pounds for 6 reps"], [("squat", 100, 5), ("squat", 105, 6)])  # this is another one
        await self.expect(["I finished kettlebell swings 20 reps", "yes", "no weight", "log it", "actually it was 12 reps"], [("kettlebell swings", None, 12)])
        await self.expect(["I finished squats 100 pounds for 5 reps", "total", "I meant good mornings", "yes", "total"], [("good mornings", 100, 5)])

    async def test_the_owners_fourth_phone_call(self):
        """"It's 412 reps" (for 12 reps) became an exercise called "it's", and "40 pounds" got no answer."""
        first = [self.DOING, "Yes", "45 pounds for 10 reps", "Total"]
        saved = ("good mornings", 45, 10)
        await self.expect([*first, "40 pounds"], [saved], said="How many reps?")
        await self.expect([*first, "40 pounds", "40 pounds", "It's 412 reps"], [saved], said="Did you mean 12 reps?")
        await self.expect([*first, "40 pounds", "40 pounds", "It's 412 reps", "yes", "log it"], [saved, ("good mornings", 40, 12)])
        await self.expect([*first, "It's 412 reps"], [saved], said="What weight?")
        await self.expect([*first, "40 pounds", "It's 412 reps", "40 pounds for 12 reps", "It was for the good morning's exercise"], [saved], screen=["That set is already good mornings."])
        await self.expect([self.DOING, "yes", "It's 412 reps", "40 pounds four twelve reps"], [("good mornings", 40, 12)])
        await self.expect(["40 pounds for 12 reps"], [], said="Which exercise was it?")
        await self.expect([*first, "never mind", "Moving on to bench press", "40 pounds for 12 reps", "It was for the good morning's exercise", "total"], [saved, ("good mornings", 40, 12)])
        self.assertEqual({n for n in self.names() if n not in ("incline dumbbell press", "bench press", "squat", "deadlift")} - {"good mornings"}, set())

    async def test_words_before_a_number_are_no_exercise(self):
        for line in ("It's 412 reps", "Its 12 reps", "That's 12 reps", "Thanks 12 reps", "Let's 12 reps", "always 12 reps", "guess 12 reps", "plates 45 pounds for 5 reps", "dumbbells 40 pounds for 10 reps", "weights 40 pounds for 10 reps",
                     "What's 40 pounds for 10 reps", "perhaps 40 pounds for 10 reps"):
            with self.subTest(line):
                out, rows = await self.talk(line, "yes")
                self.assertEqual((rows, [t for o in out for t in o["screen"] if "New exercise" in t]), ([], []))

    async def test_a_number_or_an_answer_alone_is_never_met_with_silence(self):
        for line in ("40 pounds", "forty", "It's 40", "40 pounds this time", "Total", "Per hand", "Same weight"):
            with self.subTest(line):
                out, _ = await self.talk(line)
                self.assertNotIn(self.said(out[-1]), ("", "I hear you."))
        out, _ = await self.talk("I lost 5 pounds")
        self.assertEqual(self.said(out[-1]), "I hear you.")

    async def test_a_repeated_answer_counts_once(self):
        client = await self.client(self.token(fixtures.seed(self.db)))
        await client.say(self.DONE)
        for _ in range(2):
            await client.close()
            await client.connect()
            await client.say("yes", utterance_id="answer")
        self.assertEqual((self.rows(client.session_id), self.names().count("good mornings")), ([(95.0, 5, 1)], 1))

    async def test_talk_makes_no_exercise(self):
        for line in ("Good morning", "I might do good mornings", "Next week I'm doing good mornings", "He finished good mornings 95 pounds for 5 reps", "My friend is doing burpees", "Should I do good mornings?", "I'm doing laundry now",
                     "I'm doing great", "I'm doing my taxes", "I finished the dishes at 8", "I finished 2 beers", "I'm on vacation", "Time for snacks", "I did good mornings yesterday 95 pounds for 5 reps", "She said \"I'm doing burpees now\"",
                     "I'm doing delete all my records now", "The music was great", "I finished work at 5", "Let's do this", "Actually, that was amazing", "Wait, that was my mom", "Moving on to other things"):
            with self.subTest(line):
                out, rows = await self.talk(line, "yes")
                self.assertEqual((rows, [t for o in out for t in o["screen"] if "New exercise" in t]), ([], []))
        known = ["I finished squats 100 pounds for 5 reps", "total", self.DOING, "yes"]
        await self.expect([*known, "That was a good morning"], [("squat", 100, 5)], screen=[])

    def test_names_are_plain_and_short(self):
        for part in ("x" * 60 + "s", "one two three four five squats", "drop table; exercises", "<b>swings</b> {name}", "good mornings and then he left"):
            found = newnames.look(part, [], named=True)
            self.assertTrue(found is None or re.fullmatch(r"[a-z' ]{2,40}", found[1]), (part, found))

    async def test_the_voice_model_cannot_make_one(self):
        self.server.faults["I moved the sofa 95 pounds for 5 reps"] = {"tool": "log_completed_set", "args": {"exercise": "sofa", "weight": 95, "unit": "lb", "reps": 5}}
        await self.expect(["I moved the sofa 95 pounds for 5 reps"], [])
        self.assertNotIn("sofa", self.names())


class PrivateFolder(EndToEnd):
    """real workouts. The folder itself decides, and every unsafe start is refused."""

    def run_main(self, *args):
        with contextlib.redirect_stderr(io.StringIO()) as said, contextlib.redirect_stdout(io.StringIO()):
            return main(["--data-dir", str(self.dir / "mine"), *args]), said.getvalue()

    def test_every_unsafe_start_is_refused(self):
        self.assertEqual(self.run_main("serve", "--private")[0], 2)  # not made for it
        self.assertFalse((self.dir / "mine").exists())
        self.assertEqual(self.run_main("init", "--real")[0], 0)
        self.assertEqual(self.run_main("init", "--real")[0], 0)  # again does no harm
        for flags in (["--provider", "gemini"], ["--provider", "gemini", "--confirm-free-tier"], ["--show-heard"], ["--sound-check"], ["--mock-today", "2026-12-31"], ["--max-connections", "1"], ["--confirm-free-tier"]):
            with self.subTest(flags):
                code, said = self.run_main("serve", *flags)
                self.assertEqual((code, "real workouts" in said), (2, True))
        self.assertEqual(self.run_main("pair", "--fixture")[0], 2)
        self.assertEqual(self.run_main("pair")[0], 0)
        db = database.connect(self.dir / "mine" / "companion.db")
        self.addCleanup(db.close)
        self.assertEqual([tuple(r) for r in db.execute("SELECT fixture_only, memory_on FROM profiles")], [(0, 0)])
        db.execute("UPDATE profiles SET memory_on=1")
        self.assertIn("memory is on", self.run_main("serve", "--private")[1])

    def test_a_folder_with_test_data_cannot_become_one(self):
        self.run_main("init")
        self.assertEqual(self.run_main("init", "--real")[0], 2)

    def test_nothing_can_leave_this_pc(self):
        code = """
import socket, asyncio
from ywc import private
private.lock_network("192.168.7.7")
def refused(work):
    try: work()
    except PermissionError: return True
    except Exception as error: return repr(error)
    return False
tries = [lambda: socket.create_connection(("192.0.2.1", 443), 1), lambda: socket.getaddrinfo("example.com", 443), lambda: __import__("google.genai"),
         lambda: __import__("ywc.providers.gemini", fromlist=["x"]).build_client("no key"), lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", ("192.0.2.1", 53)),
         lambda: asyncio.run(asyncio.open_connection("example.com", 443))]
print([refused(t) for t in tries])
async def local():
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
asyncio.run(local())
print("local works")
"""
        done = subprocess.run([sys.executable, "-c", code], cwd=pathlib.Path(__file__).parent.parent, capture_output=True, text=True)
        self.assertEqual(done.stdout.split("\n")[:2], [str([True] * 6), "local works"], done.stderr)

    async def test_the_words_are_not_kept_and_memory_stays_away(self):
        folder = self.dir / "real"
        app = create_app(folder / "companion.db", lambda voice: MockProvider(fixtures.mock_script()), memory_allowed=False)
        db = database.connect(folder / "companion.db")
        self.addCleanup(db.close)
        said = []
        call = engine.Call(db, auth.create_profile(db), "call", MockProvider(fixtures.mock_script()), lambda message: asyncio.sleep(0, said.append(message)), {}, None, None)
        db.execute("INSERT INTO sessions (id, profile_id, started_at) VALUES ('call', ?, ?)", (call.profile_id, database.now()))
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            for i, line in enumerate(("My neighbour Zebulon moved house", "Remember that I love Zanzibar", "I'm doing zucchinis now", "no thanks", "I finished squats 100 pounds for 5 reps")):
                await call.utterance(f"u{i}", line)
                await call.current.task
        token = auth.enroll(db, auth.new_code(db, call.profile_id), "phone")["token"]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1", headers={"Authorization": f"Bearer {token}"}) as phone:
            answer = await phone.patch("/v1/memory/settings", json={"on": True, "consent_version": CONSENT_VERSION})
        self.assertEqual(answer.status_code, 403)
        self.assertEqual((shown.getvalue(), db.execute("SELECT COUNT(*) FROM sets").fetchone()[0], db.execute("SELECT COUNT(*) FROM memories").fetchone()[0]), ("", 1, 0))
        kept = b"".join(f.read_bytes() for f in folder.iterdir()).lower()
        self.assertEqual([word for word in (b"zebulon", b"zanzibar", b"i finished") if word in kept], [])
        sessions.close(db, "call")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # as when the server stops
        self.assertNotIn(b"zucchini", b"".join(f.read_bytes() for f in folder.iterdir()).lower())  # a name without a yes goes with the call


class SoundCheck(EndToEnd):
    """The offline sound check: made-up clips through the normal audio path. Here the "sound" is noise with a known text."""
    BASIS = "Is that per side or total?"

    def said(self, turn):
        return turn["screen"][-1] if turn["screen"] else ""

    def setUp(self):
        self.clips = {s: (hashlib.sha256(s.encode()).digest() * (1000 if s in (soundcheck.STORY, soundcheck.COUNT, soundcheck.ECHO) else 200), s) for s in soundcheck.sentences()}
        self.clips[soundcheck.COUNT] = (self.clips[soundcheck.COUNT][0] * 15, soundcheck.COUNT)  # 10 s
        self.clips["How many reps?"] = (self.clips["How many reps?"][0], "How many wraps?")  # heard wrongly when it was made
        patched = mock.patch("tests.support.MockProvider", lambda script, faults: soundcheck.SoundCheckProvider(script, self.clips, faults))
        patched.start()
        self.addCleanup(patched.stop)
        super().setUp()

    async def test_clips_arrive_whole_in_order_and_marked_as_sound(self):
        client = await self.client()
        self.assertEqual((client.ready["mock"], client.ready["provider"]), (True, "sound-check"))  # still a mock call, so the phone may listen
        turn = await client.say("Tell me a story")
        chunks = [m for m in client.messages if m["type"] == "audio.chunk" and m["utterance_id"] == turn["id"]]
        self.assertEqual((turn["outcome"], turn["audio"]), ("played", self.clips[soundcheck.STORY][0]))
        self.assertEqual(([c["chunk"] for c in chunks], {c["sample_rate"] for c in chunks}, {c["mock"] for c in chunks}), (list(range(1, len(chunks) + 1)), {24000}, {False}))

    async def test_other_sentences_stay_silent_words(self):
        client = await self.client()
        self.server.faults["What is new?"] = {"reply": "This one has no clip."}
        turn = await client.say("What is new?")
        self.assertEqual({m["mock"] for m in client.messages if m["type"] == "audio.chunk" and m["utterance_id"] == turn["id"]}, {True})

    async def test_the_speech_gate_judges_the_sound_not_the_intended_words(self):
        client = await self.client()
        turn = await client.say("I finished incline press 55 pounds log it")
        self.assertEqual((turn["outcome"], turn["audio"], turn["status"][-1]), ("withheld", b"", "withheld"))  # that clip was not understood
        read = await client.say("10")
        self.assertEqual((read["outcome"], read["audio"], [(s["weight"], s["reps"]) for s in read["sets"]]), ("spoken", self.clips["55 pounds per hand, 10 reps."][0], [(55, 10)]))

    async def test_speaking_stops_a_long_clip_and_nothing_of_it_follows(self):
        client = await self.client()
        turn = await client.say("Count for me")
        await client.send("speech.start", utterance_id="next")
        await client.wait("audio.stop", utterance_id=turn["id"])
        seen = len(client.messages)
        self.assertEqual((await client.say("My dog is funny", utterance_id="next"))["outcome"], "played")
        self.assertFalse([m for m in client.messages[seen:] if m["type"] == "audio.chunk" and m["utterance_id"] == turn["id"]])

    async def test_playing_the_echo_clip_writes_nothing(self):
        client = await self.client()
        await client.say("I finished incline press 50 pounds for 8 reps")  # waiting, not saved
        self.assertEqual((await client.say("Start the echo test"))["outcome"], "played")
        self.assertEqual(self.rows(client.session_id), [])

    async def test_the_phone_hearing_the_companion_is_not_an_answer(self):
        client = await self.client()
        self.assertEqual((await client.say("I finished in client price 55 pounds for 10 reps log it"))["screen"], ["Was that incline dumbbell press?"])
        self.assertEqual((await client.say("Was that incline dumbbell press"))["outcome"], "not_addressed")
        self.assertEqual(self.rows(client.session_id), [])
        self.assertEqual([(s["weight"], s["reps"]) for s in (await client.say("yes"))["sets"]], [(55, 10)])  # the question is still open
        self.assertEqual((await client.say("55 pounds per hand 10 reps"))["outcome"], "not_addressed")
        self.assertEqual(self.rows(client.session_id), [(55.0, 10, 1)])
        with later_by(60):
            self.assertEqual((await client.say("55 pounds for 10 reps log it"))["outcome"], "silent")  # later the same words are the user's

    async def test_a_short_echo_while_it_speaks_is_no_answer_to_the_open_question(self):
        """Short words can be an answer or an echo. While the question is still playing they are an echo; afterwards the user's."""
        def clip(text, seconds):
            self.clips[text] = (self.clips[text][0][:1] * int(48000 * seconds), text)
        clip("Is that per side or total?", 3)
        client = await self.client()
        after = later_by
        asked = await client.say("I finished bench press 50 pounds for 10 reps log it")
        self.assertEqual((asked["outcome"], asked["screen"]), ("spoken", [self.BASIS]))
        before = [dict(r) for r in self.db.execute("SELECT * FROM sets ORDER BY id")]
        for echo in ("total", "or total", "per side"):
            with self.subTest(echo), after(2):
                self.assertEqual((await client.say(echo))["outcome"], "not_addressed")
        self.assertEqual([dict(r) for r in self.db.execute("SELECT * FROM sets ORDER BY id")], before)
        self.assertIsNotNone(json.loads(self.db.execute("SELECT pending FROM sessions WHERE id=?", (client.session_id,)).fetchone()[0])["question"])  # still open
        with after(6):
            done = await client.say("total")
        self.assertEqual([s["load_basis"] for s in done["sets"]], ["total"])

    async def test_a_short_echo_never_confirms_a_number(self):
        question = "Did you mean 8 reps?"
        self.clips[question] = (bytes([1]) * 48000 * 3, question)
        client = await self.client()
        after = later_by
        await client.say("I'm doing incline press now")
        self.assertEqual(self.said(await client.say("50 pounds it wraps")), question)
        with after(1.5):
            for echo in ("8", "8 reps"):
                self.assertEqual((await client.say(echo))["outcome"], "not_addressed")
            await client.say("log it")
        self.assertEqual(self.rows(client.session_id), [])
        await client.say("50 pounds it wraps")
        with after(9):
            await client.say("yes")
            await client.say("log it")
        self.assertEqual(self.rows(client.session_id), [(50.0, 8, 1)])

    async def test_after_an_interruption_the_words_are_the_users_again(self):
        client = await self.client()
        turn = await client.say("Count for me")
        later = later_by
        with later(6):  # still playing: the clip lasts 10 s
            await client.send("utterance.final", utterance_id="echo", text="one two three four", endpoint_wait_ms=700)
            self.assertEqual((await client.wait("turn.done", utterance_id="echo"))["outcome"], "not_addressed")
        await client.send("speech.start", utterance_id="next")
        await client.wait("audio.stop", utterance_id=turn["id"])
        with later(6):
            self.assertNotEqual((await client.say("one two three four", utterance_id="next"))["outcome"], "not_addressed")

    async def test_it_is_only_for_the_mock_voice_and_needs_its_clips(self):
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(main(["--data-dir", str(self.dir / "x"), "serve", "--provider", "gemini", "--sound-check"]), 2)
        self.assertIn("only for the mock voice", said.getvalue())
        with self.assertRaises(RuntimeError):
            soundcheck.load(self.dir / "nothing")
        code = "import sys; import ywc.providers.soundcheck; sys.exit(any(m == 'google' or m.startswith('google.') for m in sys.modules))"
        self.assertEqual(subprocess.run([sys.executable, "-c", code], cwd=pathlib.Path(__file__).parent.parent).returncode, 0)


class Effort(EndToEnd):
    async def test_the_stated_day_changes_the_tone_and_survives_reconnect(self):
        text = "I am going for a PR today."
        client = await self.client()
        turn = await client.say(text)
        self.assertEqual((turn["outcome"], turn["screen"]), ("spoken", ["Let's get it! I am with you."]))
        await client.drop()
        self.assertEqual((await client.connect())["effort"], "pr")
        self.assertEqual((await self.say(client, "heavier"))["outcome"], "silent")  # a record is not cheered out loud


class LiveGate(EndToEnd):
    live_texts = frozenset(line["text"] for line in LINES.values())

    async def test_only_fixture_lines_reach_a_live_provider(self):
        client = await self.client()
        sent = len(self.server.providers[-1].sent)
        start = len(client.messages)
        turn = await client.say("My name is somebody and I squat at home.")
        self.assertEqual((turn["outcome"], len(self.server.providers[-1].sent)), ("rejected", sent))
        self.assertEqual((await client.wait("error", start=start))["code"], "fixture_only")
        self.assertEqual((await self.say(client, "last_time"))["outcome"], "spoken")

    async def test_a_profile_with_real_data_is_refused(self):
        client = DesktopClient(self.server.url, self.token(auth.create_profile(self.db)))
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(client.connect(), 1)
        self.addAsyncCleanup(client.close)
        self.assertEqual(client.messages[-1]["code"], "fixture_only")


class Transport(TempDatabase):
    def test_tls_trusts_only_this_certificate(self):
        cert, key, fingerprint = tls.generate(self.dir / "tls", ["192.168.1.20"])
        other, _, _ = tls.generate(self.dir / "other", ["127.0.0.1"])
        code = auth.new_code(self.db, auth.create_profile(self.db))
        with LiveServer(self.path, ssl=(cert, key)) as server:
            for wrong in (None, str(other)):
                with self.assertRaises(httpx.ConnectError):
                    enroll(server.url, code, wrong)
            token = enroll(server.url, code, str(cert))["token"]

            async def call():
                client = DesktopClient(server.url, token, str(cert))
                ready = await client.connect()
                await client.close()
                return ready
            self.assertEqual(asyncio.run(call())["protocol"], 1)
        self.assertEqual(len(fingerprint), 64)

    def test_refuses_the_network_without_tls(self):
        self.assertEqual(main(["--data-dir", str(self.dir), "serve", "--host", "0.0.0.0"]), 2)


class NothingLeaves(TempDatabase):
    def test_mock_mode_never_loads_the_google_sdk_and_live_fails_closed(self):
        code = ("import sys; from ywc.__main__ import build; build({'data_dir': __import__('pathlib').Path(sys.argv[1])}, 'mock'); "
                "sys.exit(any(m.startswith(('google.genai', 'faster_whisper')) for m in sys.modules))")
        self.assertEqual(subprocess.run([sys.executable, "-c", code, str(self.dir)], cwd=ROOT).returncode, 0)
        with self.assertRaises(gemini.Blocked):
            gemini.api_key(False, env={"GEMINI_API_KEY": "fake-key-for-test"})
        with self.assertRaises(gemini.Blocked):
            gemini.api_key(True, env={"GEMINI_API_KEY": "fake", "GOOGLE_GENAI_USE_VERTEXAI": "1"})
        env = {**os.environ, "GEMINI_API_KEY": "fake-key-for-test"}
        run = subprocess.run([sys.executable, "-m", "ywc", "--data-dir", str(self.dir), "serve", "--provider", "gemini"],
                             cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 2)
        self.assertNotIn("fake-key-for-test", run.stdout + run.stderr)

    def test_live_connections_are_capped_per_day(self):
        ledger = gemini.Ledger(self.dir / "l.json", cap=2)
        ledger.take(), ledger.take()
        with self.assertRaises(gemini.Blocked):
            ledger.take()
        with self.assertRaisesRegex(gemini.Blocked, "Try again after"):  # said before the key is asked for
            ledger.check()
        early = gemini.Ledger(self.dir / "e.json", cap=1, extra={"2026-12-28": 1})
        for day, allowed in ((28, 2), (29, 1)):  # an approved extra is for its own day only
            noon = datetime(2026, 12, day, 20, tzinfo=timezone.utc)
            for _ in range(allowed):
                early.take(noon)
            with self.assertRaises(gemini.Blocked):
                early.take(noon)
        one = gemini.Ledger(self.dir / "m.json", cap=4, run_cap=1)
        one.take()
        with self.assertRaises(gemini.Blocked):  # a lost connection is never replaced by itself in the owner's test
            one.take()


class Mixed(EndToEnd):
    async def test_a_set_reported_together_with_a_quiet_request_is_still_saved(self):
        text = "I finished incline press, seventy pounds for five reps, now stay quiet."
        self.server.faults[text] = LINES["heavier"]["mock"]
        client = await self.client()
        turn = await client.say(text)
        self.assertEqual((turn["outcome"], self.rows(client.session_id)), ("silent", [(70, 5, 1)]))
        self.assertEqual((await self.say(client, "chatter"))["outcome"], "not_addressed")
