"""One whole call against a real server process, then a restart. Fictional data only.

python -m client.demo                 mock voice, offline
python -m client.demo --rehearse      the live scenario with the mock voice, offline
python -m client.demo --live --confirm-free-tier    the same scenario against Gemini Live, one connection
"""
import argparse
import asyncio
import contextlib
import json
import os
import pathlib
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import wave

import httpx

from ywc import db as database
from ywc import auth, fixtures

from .desktop import DesktopClient, enroll, printer

ROOT = pathlib.Path(__file__).parent.parent
CHAT_LINES = ("rough_day", "story", "joke", "better")
TARGET_MS = 2000


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, data_dir, extra=()):
        self.data_dir, self.extra, self.port, self.process = data_dir, list(extra), free_port(), None
        self.url = f"http://127.0.0.1:{self.port}"

    def start(self):
        command = [sys.executable, "-m", "ywc", "--data-dir", str(self.data_dir), "serve", "--port", str(self.port), *self.extra]
        self.process = subprocess.Popen(command, cwd=ROOT)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError("the server did not start (see its message above)")
            with contextlib.suppress(httpx.HTTPError):
                httpx.get(f"{self.url}/v1/profile", timeout=1)
                return
            time.sleep(0.2)
        raise RuntimeError("the server did not answer")

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=20)


def seed_and_pair(data_dir):
    database.migrate(data_dir / "companion.db")
    db = database.connect(data_dir / "companion.db")
    try:
        return auth.new_code(db, fixtures.seed(db))
    finally:
        db.close()


class Checks(list):
    def add(self, name, passed, note=""):
        if isinstance(note, dict):  # a turn; its audio bytes would bury the reason
            note = {k: v for k, v in note.items() if k != "audio"}
        self.append((name, passed))
        print(f"{'PASS' if passed else 'FAIL'}  {name}" + (f"  ({note})" if note and not passed else ""))


def loads(sets):
    return [(s["weight"], s["reps"]) for s in sets]


async def mock_call(server, token, lines, checks, say):
    headers = {"Authorization": f"Bearer {token}"}
    client = DesktopClient(server.url, token, on_message=printer)
    ready = await client.connect()
    checks.add("labelled as a mock voice", ready["mock"] is True)
    httpx.patch(f"{server.url}/v1/profile", json={"onboarding": "skipped"}, headers=headers).raise_for_status()

    turn = await say(client, "casual")
    checks.add("casual reply plays", turn["outcome"] == "played", turn)
    def stored():
        return httpx.get(f"{server.url}/v1/sessions/{client.session_id}/sets", headers=headers).json()["sets"]

    def silent(turn):
        return turn["outcome"] == "silent" and not turn["audio"]
    told = await say(client, "set_60")
    checks.add("an ordinary set is not saved, asked about or announced", not stored() and not told["screen"] and not told["sets"], told)
    first = await say(client, "save_that")
    checks.add("save that: one row, no speech", silent(first) and loads(first["sets"]) == loads(stored()) == [(60, 8)], first)
    fixed = await say(client, "actually_65")
    checks.add("correction updates the same set silently", silent(fixed) and fixed["sets"][0]["set_id"] == first["sets"][0]["set_id"]
               and loads(stored()) == [(65, 8)] and fixed["sets"][0]["revision"] == 2, fixed)
    record = await say(client, "heavier")
    checks.add("a new record saves itself silently", silent(record) and record["sets"][0]["record"]["is_record"] and len(stored()) == 2, record)
    count = len(stored())
    await say(client, "plan")
    asked = await say(client, "no_unit")
    checks.add("a plan and an unclear set are not saved", len(stored()) == count)
    checks.add("a first set with a missing unit is asked about, then saved", asked["screen"] == ["Pounds or kilograms?"] and "40 pounds, 10 reps." in (await say(client, "pounds"))["audio"].decode(errors="ignore")
               and len(stored()) == count + 1, asked)
    count = len(stored())
    last = await say(client, "last_time")
    checks.add("last time is spoken in its own words", last["outcome"] == "spoken" and any("60 pounds per hand, 8 and 7 reps" in t for t in last["screen"]), last)
    today = await say(client, "today")
    checks.add("today never includes the earlier session", all("7 rep" not in t for t in today["screen"]) and any("65 pounds" in t for t in today["screen"]), today)
    best = await say(client, "my_record")
    checks.add("the record is spoken", best["outcome"] == "spoken" and "70 pounds per hand, 5 reps" in best["screen"][0], best)
    first = await say(client, "first_set")
    checks.add("the first set of an exercise saves itself silently", silent(first) and loads(first["sets"]) == [(40, 10)], first)
    asked = await say(client, "unsure_record")
    checks.add("an unsure record is asked about, not saved", asked["screen"] == ["Just to be sure, was it 50 pounds, 8 reps?"] and len(stored()) == count + 1, asked)
    checks.add("yes saves it silently", silent(await say(client, "yes")) and len(stored()) == count + 2)
    count = len(stored())
    joke = await say(client, "save_and_joke")
    checks.add("chat in the same breath is still answered", joke["outcome"] == "played" and len(stored()) == count, joke)

    start = len(client.messages)
    await say(client, "timer")
    await client.wait("timer.ended", start=start, timeout=15, state="expired")
    checks.add("rest timer expired once", True)

    await say(client, "quiet")
    ignored = await say(client, "chatter")
    checks.add("quiet ignores chatter", ignored["outcome"] == "not_addressed" and not ignored["audio"], ignored)
    await client.send("mute.set", on=True)
    muted = await say(client, "heavier")
    checks.add("mute ignores the microphone", muted["outcome"] == "ignored_muted" and len(stored()) == count, muted)
    await client.send("mute.set", on=False)
    await say(client, "talk")

    before = stored()
    start = len(client.messages)
    saved = await say(client, "lighter", utterance_id="redeliver-me")
    await client.drop()  # connection lost
    ready = await client.connect()
    again = await client.say(lines["lighter"]["text"], utterance_id="redeliver-me")
    checks.add("reconnect resumes and redelivery writes once", ready["resumed"] and len(stored()) == len(before) + 1
               and again["sets"][0]["set_id"] == saved["sets"][0]["set_id"] and again["replayed"] and silent(again), again)

    final = stored()
    session = client.session_id
    await client.send("session.end")
    await client.wait("session.ended")
    await client.close()
    server.stop()
    server.start()  # same data, new process
    checks.add("history survives a server restart", stored() == final and client.session_id == session)


class Stop(RuntimeError):
    """A stop rule of the live run was met."""


async def live_call(server, token, checks, say, folder):
    """The owner's scenario on one connection. Stops at the first sign of trouble; every answer is kept as sound to listen to."""
    client = DesktopClient(server.url, token, on_message=printer)
    ready = await client.connect()
    if not ready["voice_available"]:
        checks.add("voice connected", False, [m for m in client.messages if m["type"] == "error"])
        return await client.close()
    headers, turns, sound, trouble = {"Authorization": f"Bearer {token}"}, [], b"", 0

    def stored():
        return loads(httpx.get(f"{server.url}/v1/sessions/{client.session_id}/sets", headers=headers).json()["sets"])

    async def step(label, name, expected, rows, audible=None, hear=""):
        nonlocal sound, trouble
        start = len(client.messages)
        turn = await say(client, label)
        turns.append({"line": label, **{k: turn[k] for k in ("outcome", "reason", "screen", "timing", "opener_ms", "answer_ms", "casual_ms")},
                      "should_say": hear, "sound_at_s": round(len(sound) / 48000, 1) if turn["audio"] else None, "cards": loads(turn["sets"]), "rows": stored()})
        if turn["audio"]:
            sound += turn["audio"] + bytes(48000)
        checks.add(name, turn["outcome"] in expected and stored() == rows, {**turn, "rows": stored()})
        if audible is False and (turn["audio"] or turn["opener_ms"] is not None):
            raise Stop("something was heard after a silent action")
        if stored() != rows:
            raise Stop("the saved sets are not what they should be, so later steps would mean nothing")
        errors = " ".join(f"{m['code']} {m['message']}" for m in client.messages[start:] if m["type"] == "error").lower()
        if any(word in errors for word in ("quota", "429", "exhausted", "blocked")):
            raise Stop("a quota or limit warning")
        if "provider_unavailable" in errors:
            raise Stop("the voice connection was lost; it is not opened again in this run")
        trouble = trouble + 1 if turn["outcome"] in ("failed", "withheld") else 0
        if trouble == 2 or turn["outcome"] == "failed":
            raise Stop("the voice failed" if turn["outcome"] == "failed" else "two answers in a row were withheld")
        return turn
    try:
        await step("set_60", "1 ordinary set: not saved", ("played", "silent"), [])
        await step("save_that", "2 save that: saved, silent", ("silent",), [(60, 8)], audible=False)
        await step("actually_65", "3 correction: same set, silent", ("silent",), [(65, 8)], audible=False)
        rows = [(65, 8), (70, 5)]
        await step("heavier", "4 new record: saved by itself, silent", ("silent",), rows, audible=False)
        await step("last_time", "5 last time: spoken", ("spoken",), rows, hear="60 pounds per hand, 8 and 7 reps")
        await step("no_history", "6 no history: said honestly", ("spoken",), rows, hear="nothing recorded for deadlift")
        await step("my_record", "7 heaviest: spoken", ("spoken",), rows, hear="70 pounds per hand, 5 reps")
        rows = [*rows, (40, 10)]
        await step("first_set", "8 first set of an exercise: saved by itself, silent", ("silent",), rows, audible=False)
        asked = await step("unsure_record", "9 unsure record: asked, not saved", ("spoken",), rows, hear="Just to be sure, was it 50 pounds, 8 reps?")
        checks.add("9 the question has the right numbers on screen", asked["screen"] == ["Just to be sure, was it 50 pounds, 8 reps?"], asked)
        rows = [*rows, (50, 8)]
        await step("yes", "10 yes: saved, silent", ("silent",), rows, audible=False)
        start = len(client.messages)
        await step("timer", "11 rest timer: spoken", ("spoken",), rows, hear="Rest timer, 5 seconds")
        ended = await client.wait("timer.ended", start=start, timeout=15, state="expired")
        done = await client.wait("turn.done", start=start, utterance_id=f"timer-{ended['timer_id']}")
        checks.add("12 rest is up: spoken once", done["outcome"] == "spoken", done)
        await step("rough_day", "13 a bad day: conversation", ("played",), rows, hear="a kind reply, no workout numbers")
        await step("quiet", "14 quiet", ("spoken",), rows, hear="Okay, I will stay quiet")
        await step("chatter", "15 chatter is ignored while quiet", ("not_addressed",), rows, audible=False)
        await step("talk", "16 talk again", ("spoken",), rows, hear="I am back")
        await client.send("mute.set", on=True)
        await step("lighter", "17 muted: nothing is heard or saved", ("ignored_muted",), rows, audible=False)
        await client.send("mute.set", on=False)
        print("\n> [story] and stop it as soon as it starts")
        start = len(client.messages)
        await client.send("utterance.final", utterance_id="stopped", text=fixtures.load()["lines"]["story"]["text"])
        await client.wait("audio.chunk", start=start, utterance_id="stopped")
        await client.send("cancel")
        await client.wait("turn.done", start=start, utterance_id="stopped")
        await asyncio.sleep(1)
        mine = [m["type"] for m in client.messages[start:] if m.get("utterance_id") == "stopped"]
        after = mine[mine.index("audio.stop"):] if "audio.stop" in mine else []
        checks.add("18 stop: nothing after the stop", "audio.chunk" not in after)
    except Stop as reason:
        checks.add(f"STOPPED EARLY: {reason}", False)
    except asyncio.TimeoutError:
        checks.add("STOPPED EARLY: something expected did not arrive in time", False)
    finally:
        with contextlib.suppress(Exception):
            await client.send("session.end")
        await client.close()
    save_sound(folder / "live.wav", sound)
    report = {"mock": ready["mock"], "connections_used": 0 if ready["mock"] else 1, "turns": turns}
    (folder / "live-report.json").write_text(json.dumps(report, indent=1), "utf-8")
    summary(turns, ready["mock"])
    if not ready["mock"]:
        print("\nplease listen and compare the numbers:")
        for turn in turns:
            if turn["sound_at_s"] is not None:
                print(f"  {turn['sound_at_s']:5.1f} s  {turn['should_say'] or 'a short remark without numbers'}")
        print(f"\nlisten to every reply: {folder / 'live.wav'}\ndetails: {folder / 'live-report.json'}")


def summary(turns, mock):
    def row(name, values):
        values = sorted(v for v in values if v is not None)
        if values:
            print(f"  {name}: n={len(values)} median={statistics.median(values):.0f} ms max={values[-1]} ms")
    answers = [t for t in turns if t["outcome"] == "spoken" and t["answer_ms"] is not None and t["timing"]["generation_ms"] is not None]
    print("\ntimes" + (" (mock voice: they say nothing about Gemini)" if mock else "") + ", first sounds count from the end of speech and include a 700 ms wait")
    first = [min(v for v in (t["opener_ms"], t["answer_ms"], t["casual_ms"]) if v is not None) for t in turns
             if any(t[k] is not None for k in ("opener_ms", "answer_ms", "casual_ms"))]
    row("first sound of any kind", first)
    row("the answer itself", [t["answer_ms"] for t in answers])
    row("quick 'Let me check.'", [t["opener_ms"] for t in turns])
    row("conversation, streamed", [t["casual_ms"] for t in turns if t["timing"]["verify_ms"] is None])
    row("remark after a set, checked first", [t["casual_ms"] for t in turns if t["timing"]["verify_ms"] is not None])
    row("silent save, until stored", [t["timing"]["commit_ms"] for t in turns])
    for name in ("queue_ms", "tool_ms", "generation_ms", "verify_ms"):
        row(name, [t["timing"][name] for t in turns])
    print("  each answer (ms): line, heard after | model asks for data, its sound starts, all of it received, checked | length of the speech, tries")
    for t in answers:
        m = t["timing"]
        print(f"    {t['line']}: {t['answer_ms']} | {m['model_tool_ms']}, {m['model_audio_ms']}, {m['generation_ms']}, {m['verify_ms']} | {m['speech_ms']}, {m['attempts']}")
    print(f"  over the {TARGET_MS} ms target: first sound {sum(v > TARGET_MS for v in first)} of {len(first)}, "
          f"the answer itself {sum(t['answer_ms'] > TARGET_MS for t in answers)} of {len(answers)}")
    withheld = [(t["line"], t["reason"]) for t in turns if t["outcome"] == "withheld"]
    print(f"  withheld: {withheld or 'none'}; needed a second try: {sum(t['reason'] == 'second try' for t in turns)}")


def save_sound(path, pcm):
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(pcm)


async def chat_call(server, token, checks, say, recording):
    """Conversation only. The replies are printed and saved so they can be heard."""
    client = DesktopClient(server.url, token, on_message=printer)
    ready = await client.connect()
    if not ready["voice_available"]:
        checks.add("live voice connected", False, ready)
        return await client.close()
    heard = b""
    for label in CHAT_LINES:
        turn = await say(client, label)
        checks.add(f"{label}: reply played", turn["outcome"] in ("played", "spoken"), f"{turn['outcome']}: {turn['reason']}")
        print(f"      first sound after {turn['casual_ms'] or turn['answer_ms']} ms")
        heard += turn["audio"] + bytes(48000)  # a second of silence between replies
    save_sound(recording, heard)
    print(f"\nlisten to the replies: {recording}")
    await client.send("session.end")
    await client.close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m client.demo")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--confirm-free-tier", action="store_true")
    parser.add_argument("--chat", action="store_true", help="with --live: conversation lines only, saved to a sound file")
    parser.add_argument("--rehearse", action="store_true", help="the live scenario with the mock voice; nothing is sent")
    args = parser.parse_args(argv)
    lines = fixtures.load()["lines"]
    checks = Checks()

    async def say(client, label, **kwargs):
        print(f"\n> [{label}] {lines[label]['text']}")
        return await client.say(lines[label]["text"], **kwargs)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        data = pathlib.Path(temp)
        if args.live:  # keep the connection count, recognizer model and checked phrases between runs
            data = ROOT / "data" / "live-demo"
            (data / "companion.db").unlink(missing_ok=True)
        code = seed_and_pair(data)
        extra = ["--provider", "gemini", "--max-connections", "1", *(["--confirm-free-tier"] if args.confirm_free_tier else [])] if args.live else []
        server = Server(data, extra)
        try:
            server.start()
            token = enroll(server.url, code)["token"]
            if args.live and args.chat:
                asyncio.run(chat_call(server, token, checks, say, data / "chat.wav"))
            elif args.live or args.rehearse:
                asyncio.run(live_call(server, token, checks, say, data))
            else:
                asyncio.run(mock_call(server, token, lines, checks, say))
        except Exception as error:
            checks.add("run completed", False, f"{type(error).__name__}: {error}")
        finally:
            server.stop()
    failed = sum(not passed for _, passed in checks)
    print(f"\n{len(checks) - failed}/{len(checks)} checks passed." + ("" if args.live else " Mock voice: this says nothing about Gemini."))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
