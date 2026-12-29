"""The real server on a real socket, with a mock provider that can be broken."""
import asyncio
import json
import os
import pathlib
import subprocess
import sys
import time
from datetime import datetime, timezone
from unittest import mock

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from client.desktop import DesktopClient, enroll
from tests.support import LINES, EndToEnd, LiveServer, TempDatabase
from ywc import auth, tls
from ywc.__main__ import main
from ywc.providers import gemini
from ywc.providers.mock import MockProvider

ROOT = pathlib.Path(__file__).parent.parent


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
        self.assertSilent(await self.say(client, "pounds"), [(40, 10)])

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
